import json
import os
import subprocess
import time
import uuid
from urllib.error import HTTPError, URLError

from compose_smoke import login, request, run_goal


def compose(*args, input_text=None, capture_output=False):
    environment = os.environ.copy()
    environment["MSYS_NO_PATHCONV"] = "1"
    result = subprocess.run(
        ["docker", "compose", *args],
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture_output,
        env=environment,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"Docker Compose command failed: {' '.join(args)}\n{result.stdout}\n{result.stderr}")
    return result


def backup_command(*args):
    result = compose(
        "run",
        "--rm",
        "--entrypoint",
        "python",
        "backup",
        "-m",
        "app.mysql_backup",
        *args,
        capture_output=True,
    )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Backup command did not return JSON: {result.stdout}\n{result.stderr}") from exc


def backup_python(script, *args):
    return compose("run", "--rm", "--entrypoint", "python", "backup", "-", *args, input_text=script, capture_output=True)


def wait_for_api():
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if request("/health")["status"] == "ok":
                return
        except (HTTPError, URLError, ConnectionError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.5)
    raise AssertionError("API did not recover after the restore drill.")


def main():
    compose("--profile", "tools", "build", "backup")
    token = login()
    task = run_goal(token, "查询订单 SO-1002，执行售后并生成周报", "completed")
    artifact = task["artifacts"][0]
    expected_content = artifact["content"]
    backup_directory = f"/backups/recovery-{uuid.uuid4().hex}"

    compose("stop", "api", "worker")
    rollback_directory = None
    try:
        manifest = backup_command("create", "--directory", backup_directory, "--quiesced")
        assert any(record["id"] == artifact["id"] for record in manifest["artifacts"])
        backup_command("verify", "--directory", backup_directory)
        mutation = backup_python(
            """
import sqlite3
import sys
from app.db import SessionLocal
from app.models import Artifact, Task
from app.services.artifacts import delete_artifact_object
with SessionLocal() as db:
    task = db.get(Task, sys.argv[1])
    artifact = db.get(Artifact, sys.argv[2])
    delete_artifact_object(artifact)
    db.delete(artifact)
    task.status = "failed"
    task.error = "post-backup mutation"
    db.commit()
with sqlite3.connect("/data/checkpoints.db") as connection:
    original = connection.execute("PRAGMA user_version").fetchone()[0]
    connection.execute("PRAGMA user_version = 12345")
print(original)
""",
            task["id"],
            artifact["id"],
        )
        original_user_version = int(mutation.stdout.strip().splitlines()[-1])

        restored = backup_command("restore", "--directory", backup_directory, "--yes", "--quiesced")
        rollback_directory = restored["rollback_directory"]
        assert restored["artifacts_restored"] == len(manifest["artifacts"])
    finally:
        compose("start", "api", "worker")
    wait_for_api()

    token = login()
    restored_task = request(f"/v1/tasks/{task['id']}", token=token)
    assert restored_task["status"] == "completed", restored_task
    restored_artifact = next(item for item in restored_task["artifacts"] if item["id"] == artifact["id"])
    assert restored_artifact["content"] == expected_content
    checkpoint = backup_python(
        """
import sqlite3
with sqlite3.connect("/data/checkpoints.db") as connection:
    print(connection.execute("PRAGMA user_version").fetchone()[0])
"""
    )
    assert int(checkpoint.stdout.strip().splitlines()[-1]) == original_user_version

    retained = os.environ.get("AGENT_RECOVERY_KEEP_BACKUP") == "1"
    if not retained:
        backup_python(
            """
import shutil
import sys
from pathlib import Path
for value in sys.argv[1:]:
    path = Path(value).resolve()
    assert path.parent == Path("/backups")
    assert path.name.startswith("recovery-") or path.name.startswith(".recovery-")
    shutil.rmtree(path)
""",
            backup_directory,
            rollback_directory,
        )
    print(
        json.dumps(
            {
                "task_id": task["id"],
                "artifact_id": artifact["id"],
                "mysql_restored": True,
                "artifact_restored": True,
                "checkpoint_restored": True,
                "backup_retained": retained,
                "status": "passed",
            }
        )
    )


if __name__ == "__main__":
    main()
