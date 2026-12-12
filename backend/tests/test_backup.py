import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import app.backup as backup_module
from app.backup import BackupError, create_backup, read_database_artifacts, restore_backup, verify_backup
from app.config import settings
from app.services.artifacts import (
    ArtifactStorageError,
    get_artifact_storage,
    read_artifact_object,
    write_artifact_object,
)


def make_database(path: Path, table: str, value: str) -> None:
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.execute(f"CREATE TABLE {table} (value TEXT)")
            connection.execute(f"INSERT INTO {table} VALUES (?)", (value,))
    finally:
        connection.close()


def read_value(path: Path, table: str) -> str:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"SELECT value FROM {table}").fetchone()[0]
    finally:
        connection.close()


def database_urls(agent: Path, checkpoints: Path) -> tuple[str, str]:
    return f"sqlite:///{agent.as_posix()}", f"sqlite:///{checkpoints.as_posix()}"


def update_value(path: Path, table: str, value: str) -> None:
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.execute(f"UPDATE {table} SET value = ?", (value,))
    finally:
        connection.close()


def test_backup_cli_restores_snapshot_and_keeps_rollback(tmp_path):
    agent = tmp_path / "source-agent.db"
    checkpoints = tmp_path / "source-checkpoints.db"
    backup = tmp_path / "backup"
    make_database(agent, "tasks", "before-backup")
    make_database(checkpoints, "checkpoints", "checkpoint-before")
    agent_url, checkpoint_url = database_urls(agent, checkpoints)
    env = {
        **os.environ,
        "AGENT_DATABASE_URL": agent_url,
        "AGENT_CHECKPOINT_DATABASE_URL": checkpoint_url,
    }

    def run(*args: str) -> dict:
        result = subprocess.run(
            [sys.executable, "-m", "app.backup", *args],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise AssertionError(f"CLI 执行失败：{result.stdout}\n{result.stderr}")
        return json.loads(result.stdout)

    manifest = run("create", "--directory", str(backup))
    assert set(manifest["databases"]) == {"agent", "checkpoints"}
    run("verify", "--directory", str(backup))
    update_value(agent, "tasks", "after-backup")
    update_value(checkpoints, "checkpoints", "checkpoint-after")

    restored = run("restore", "--directory", str(backup), "--yes")
    assert read_value(agent, "tasks") == "before-backup"
    assert read_value(checkpoints, "checkpoints") == "checkpoint-before"
    rollback_agent = next(path for path in restored["rollback_files"] if "source-agent.db.pre-restore" in path)
    assert read_value(Path(rollback_agent), "tasks") == "after-backup"


def test_restore_requires_explicit_confirmation(tmp_path):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    make_database(agent, "tasks", "current")
    make_database(checkpoints, "checkpoints", "current")
    urls = database_urls(agent, checkpoints)
    create_backup(tmp_path / "backup", *urls)

    with pytest.raises(BackupError, match="--yes"):
        restore_backup(tmp_path / "backup", *urls)
    assert read_value(agent, "tasks") == "current"


def test_tampered_backup_cannot_replace_current_databases(tmp_path):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    make_database(agent, "tasks", "before-backup")
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    backup = tmp_path / "backup"
    create_backup(backup, *urls)
    update_value(agent, "tasks", "current")
    with (backup / "agent.db").open("ab") as file:
        file.write(b"tampered")

    with pytest.raises(BackupError, match="大小"):
        restore_backup(backup, *urls, confirmed=True)
    assert read_value(agent, "tasks") == "current"


def test_backup_rejects_memory_database_and_existing_directory(tmp_path):
    with pytest.raises(BackupError, match="文件型 SQLite"):
        create_backup(tmp_path / "memory", "sqlite://", "sqlite://")

    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(BackupError, match="已存在"):
        create_backup(existing, "sqlite://", "sqlite://")
    with pytest.raises(BackupError, match="清单"):
        verify_backup(tmp_path / "missing")


def test_second_database_failure_rolls_back_first_database(tmp_path, monkeypatch):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    make_database(agent, "tasks", "before-backup")
    make_database(checkpoints, "checkpoints", "checkpoint-before")
    urls = database_urls(agent, checkpoints)
    backup = tmp_path / "backup"
    create_backup(backup, *urls)
    update_value(agent, "tasks", "current")
    update_value(checkpoints, "checkpoints", "checkpoint-current")

    real_replace = backup_module.os.replace

    def fail_second_restore(source, destination):
        if Path(source).name.startswith(".checkpoints.db.restore-"):
            raise PermissionError("injected checkpoint replacement failure")
        real_replace(source, destination)

    monkeypatch.setattr(backup_module.os, "replace", fail_second_restore)
    with pytest.raises(BackupError, match="已尝试回滚"):
        restore_backup(backup, *urls, confirmed=True)

    assert read_value(agent, "tasks") == "current"
    assert read_value(checkpoints, "checkpoints") == "checkpoint-current"
    assert not list(tmp_path.glob("*.pre-restore-*"))
    assert not list(tmp_path.glob(".*.restore-*.tmp"))


def make_artifact_database(path: Path, provider: str, storage_key: str | None) -> None:
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.execute("CREATE TABLE tasks (value TEXT)")
            connection.execute("INSERT INTO tasks VALUES ('before-backup')")
            connection.execute(
                """
                CREATE TABLE artifacts (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT,
                    storage_provider TEXT NOT NULL,
                    storage_key TEXT,
                    content_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    checksum_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            content = "before-backup" if provider == "database" else None
            payload = b"before-backup"
            connection.execute(
                "INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "artifact-1",
                    "task-1",
                    "report",
                    "report",
                    content,
                    provider,
                    storage_key,
                    "text/markdown; charset=utf-8",
                    len(payload),
                    hashlib.sha256(payload).hexdigest(),
                    "2026-01-01 00:00:00",
                ),
            )
    finally:
        connection.close()


@pytest.fixture
def filesystem_backup_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "artifact_storage_provider", "filesystem")
    monkeypatch.setattr(settings, "artifact_filesystem_root", str(tmp_path / "current-objects"))
    get_artifact_storage.cache_clear()
    yield
    get_artifact_storage.cache_clear()


def test_filesystem_artifact_restore_and_rollback_copy(filesystem_backup_storage, tmp_path):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    key = "agent-artifacts/tenant/task/report.md"
    make_artifact_database(agent, "filesystem", key)
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    artifact = read_database_artifacts(agent)[0]
    write_artifact_object(artifact, b"before-backup")
    backup = tmp_path / "backup"
    manifest = create_backup(backup, *urls)
    assert manifest["format_version"] == 2
    assert len(manifest["artifacts"]) == 1
    verify_backup(backup)

    write_artifact_object(artifact, b"after-backup")
    result = restore_backup(backup, *urls, confirmed=True)
    assert result["artifacts_restored"] == 1
    assert read_artifact_object(artifact) == b"before-backup"
    rollback_objects = [Path(path) for path in result["rollback_files"] if path.endswith(".md")]
    assert len(rollback_objects) == 1
    assert rollback_objects[0].read_bytes() == b"after-backup"


def test_tampered_artifact_backup_cannot_replace_current_object(filesystem_backup_storage, tmp_path):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    key = "agent-artifacts/tenant/task/report.md"
    make_artifact_database(agent, "filesystem", key)
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    artifact = read_database_artifacts(agent)[0]
    write_artifact_object(artifact, b"before-backup")
    backup = tmp_path / "backup"
    manifest = create_backup(backup, *urls)
    write_artifact_object(artifact, b"after-backup")
    (backup / manifest["artifacts"][0]["file"]).write_bytes(b"tampered")

    with pytest.raises(BackupError, match="Artifact 文件大小"):
        restore_backup(backup, *urls, confirmed=True)
    assert read_artifact_object(artifact) == b"after-backup"


def test_artifact_failure_rolls_back_database_and_object(
    filesystem_backup_storage, tmp_path, monkeypatch
):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    key = "agent-artifacts/tenant/task/report.md"
    make_artifact_database(agent, "filesystem", key)
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    artifact = read_database_artifacts(agent)[0]
    write_artifact_object(artifact, b"before-backup")
    backup = tmp_path / "backup"
    create_backup(backup, *urls)
    update_value(agent, "tasks", "current")
    write_artifact_object(artifact, b"after-backup")
    real_write = backup_module.write_artifact_object

    def fail_restoring_write(target, payload):
        if payload == b"before-backup":
            raise ArtifactStorageError("injected restore failure")
        real_write(target, payload)

    monkeypatch.setattr(backup_module, "write_artifact_object", fail_restoring_write)
    with pytest.raises(BackupError, match="已尝试回滚"):
        restore_backup(backup, *urls, confirmed=True)
    assert read_value(agent, "tasks") == "current"
    assert read_artifact_object(artifact) == b"after-backup"
    assert not list(tmp_path.glob("backup.pre-restore-*"))


class BackupS3Body:
    def __init__(self, payload: bytes):
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def close(self) -> None:
        return None


class BackupS3Client:
    def __init__(self):
        self.objects = {}

    def head_bucket(self, Bucket: str):
        return {}

    def put_object(self, Bucket: str, Key: str, Body: bytes, **kwargs):
        self.objects[(Bucket, Key)] = Body
        return {}

    def get_object(self, Bucket: str, Key: str):
        from botocore.exceptions import ClientError

        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": BackupS3Body(self.objects[(Bucket, Key)])}

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        return {}


def test_s3_artifact_can_restore_when_current_object_is_missing(monkeypatch, tmp_path):
    client = BackupS3Client()
    monkeypatch.setattr(settings, "artifact_storage_provider", "s3")
    monkeypatch.setattr(settings, "artifact_s3_bucket", "agent-test")
    monkeypatch.setattr("app.services.artifacts.boto3.client", lambda *args, **kwargs: client)
    get_artifact_storage.cache_clear()
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    key = "agent-artifacts/tenant/task/report.md"
    make_artifact_database(agent, "s3", key)
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    artifact = read_database_artifacts(agent)[0]
    write_artifact_object(artifact, b"before-backup")
    backup = tmp_path / "backup"
    create_backup(backup, *urls)

    client.objects.clear()
    result = restore_backup(backup, *urls, confirmed=True)
    assert result["artifacts_restored"] == 1
    assert client.objects[("agent-test", key)] == b"before-backup"
    get_artifact_storage.cache_clear()


def test_version_one_database_only_backup_remains_restorable(tmp_path):
    agent = tmp_path / "agent.db"
    checkpoints = tmp_path / "checkpoints.db"
    make_artifact_database(agent, "database", None)
    make_database(checkpoints, "checkpoints", "checkpoint")
    urls = database_urls(agent, checkpoints)
    backup = tmp_path / "backup"
    create_backup(backup, *urls)
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["format_version"] = 1
    manifest.pop("artifacts")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    update_value(agent, "tasks", "current")

    result = restore_backup(backup, *urls, confirmed=True)
    assert result["artifacts_restored"] == 0
    assert read_value(agent, "tasks") == "before-backup"
