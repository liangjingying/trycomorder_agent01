import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.backup import (
    MANIFEST_NAME,
    BackupError,
    artifact_backup_record,
    artifact_from_record,
    sha256,
    sqlite_path,
    verify_database,
)
from app.config import settings
from app.db import SessionLocal
from app.migration import assert_database_current
from app.models import Artifact
from app.services.artifacts import (
    ArtifactObjectNotFound,
    delete_artifact_object,
    read_artifact,
    read_artifact_object,
    write_artifact_object,
)


FORMAT_VERSION = 1
BACKUP_KIND = "mysql-checkpoint-artifacts"
DUMP_TIMEOUT_SECONDS = 300


class MySQLBackupError(BackupError):
    pass


def mysql_target(database_url: str) -> dict:
    parsed = make_url(database_url)
    if parsed.get_backend_name() != "mysql" or not parsed.database or not parsed.username:
        raise MySQLBackupError("MySQL 备份要求有效的 MySQL 数据库 URL。")
    return {
        "host": parsed.host or "127.0.0.1",
        "port": parsed.port or 3306,
        "username": parsed.username,
        "password": parsed.password or "",
        "database": parsed.database,
    }


def run_mysql_client(program: str, target: dict, *, input_path: Path | None = None) -> bytes:
    if shutil.which(program) is None:
        raise MySQLBackupError(f"缺少 {program} 客户端，请使用包含 MySQL 客户端的备份镜像。")
    command = [
        program,
        "--protocol=TCP",
        f"--host={target['host']}",
        f"--port={target['port']}",
        f"--user={target['username']}",
        "--default-character-set=utf8mb4",
    ]
    if program == "mysqldump":
        command.extend(["--single-transaction", "--quick", "--routines", "--events", "--triggers"])
    command.append(target["database"])
    try:
        if input_path is None:
            result = subprocess.run(
                command,
                env={**os.environ, "MYSQL_PWD": target["password"]},
                capture_output=True,
                timeout=DUMP_TIMEOUT_SECONDS,
                check=False,
            )
            stdout = result.stdout
        else:
            with input_path.open("rb") as source:
                result = subprocess.run(
                    command,
                    env={**os.environ, "MYSQL_PWD": target["password"]},
                    stdin=source,
                    capture_output=True,
                    timeout=DUMP_TIMEOUT_SECONDS,
                    check=False,
                )
            stdout = result.stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MySQLBackupError(f"{program} 执行失败或超时。") from exc
    if result.returncode:
        message = result.stderr.decode("utf-8", errors="replace")[-2000:]
        raise MySQLBackupError(f"{program} 执行失败：{message}")
    return stdout


def dump_mysql(target: dict, destination: Path) -> None:
    payload = run_mysql_client("mysqldump", target)
    if b"CREATE TABLE" not in payload or b"`tasks`" not in payload:
        raise MySQLBackupError("MySQL dump 缺少业务表，已停止创建备份。")
    destination.write_bytes(payload)


def restore_mysql(target: dict, source: Path) -> None:
    run_mysql_client("mysql", target, input_path=source)


def load_artifacts() -> list[Artifact]:
    with SessionLocal() as db:
        return list(db.scalars(select(Artifact).order_by(Artifact.id)).all())


def snapshot_sqlite(source: Path, destination: Path, required_table: str) -> None:
    if not source.is_file():
        raise MySQLBackupError(f"检查点数据库不存在：{source}。")
    try:
        with closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as source_db:
            with closing(sqlite3.connect(destination)) as destination_db:
                with destination_db:
                    source_db.backup(destination_db)
        verify_database(destination, required_table)
    except (sqlite3.Error, BackupError) as exc:
        raise MySQLBackupError(f"检查点快照失败：{exc}") from exc


def file_record(path: Path, kind: str) -> dict:
    return {"file": path.name, "kind": kind, "bytes": path.stat().st_size, "sha256": sha256(path)}


def write_artifact_files(directory: Path, artifacts: list[Artifact]) -> list[dict]:
    records = []
    for artifact in artifacts:
        try:
            payload = read_artifact(artifact).encode("utf-8")
        except Exception as exc:
            raise MySQLBackupError(f"读取 Artifact 失败：{artifact.id}。") from exc
        record = artifact_backup_record(artifact)
        destination = directory / record["file"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
        records.append(record)
    return records


def write_manifest(directory: Path, artifacts: list[dict], destination: Path | None = None) -> dict:
    manifest = {
        "format_version": FORMAT_VERSION,
        "kind": BACKUP_KIND,
        "backup_directory": str(destination or directory),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "quiesced": True,
        "databases": {
            "agent": file_record(directory / "agent.sql", "mysql-dump"),
            "checkpoints": file_record(directory / "checkpoints.db", "sqlite"),
        },
        "artifacts": artifacts,
    }
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def verify_artifact_files(directory: Path, records: list[dict]) -> None:
    ids = set()
    for record in records:
        if not isinstance(record, dict) or not record.get("id") or record["id"] in ids:
            raise MySQLBackupError("Artifact 清单记录无效或重复。")
        ids.add(record["id"])
        artifact = artifact_from_record(record)
        expected = artifact_backup_record(artifact)
        if any(record.get(key) != value for key, value in expected.items()):
            raise MySQLBackupError(f"Artifact 元数据或文件路径无效：{record['id']}。")
        path = directory / expected["file"]
        if not path.is_file() or path.stat().st_size != artifact.size_bytes:
            raise MySQLBackupError(f"Artifact 文件大小与清单不一致：{artifact.id}。")
        if sha256(path) != artifact.checksum_sha256:
            raise MySQLBackupError(f"Artifact 文件 SHA-256 与清单不一致：{artifact.id}。")


def create_mysql_backup(
    directory: Path,
    database_url: str,
    checkpoint_database_url: str,
    *,
    quiesced: bool = False,
) -> dict:
    if not quiesced:
        raise MySQLBackupError("一致备份必须先停止 API 和 Worker，并使用 --quiesced 明确确认。")
    if directory.exists():
        raise MySQLBackupError("备份目录已存在，请使用新的空目录。")
    target = mysql_target(database_url)
    checkpoint = sqlite_path(checkpoint_database_url)
    directory.parent.mkdir(parents=True, exist_ok=True)
    partial = directory.with_name(f".{directory.name}.partial-{uuid.uuid4().hex}")
    partial.mkdir()
    try:
        dump_mysql(target, partial / "agent.sql")
        snapshot_sqlite(checkpoint, partial / "checkpoints.db", "checkpoints")
        artifacts = write_artifact_files(partial, load_artifacts())
        manifest = write_manifest(partial, artifacts, directory)
        verify_mysql_backup(partial)
        partial.replace(directory)
        return manifest
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise


def verify_mysql_backup(directory: Path) -> dict:
    try:
        manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MySQLBackupError("MySQL 备份清单不存在或不是有效 JSON。") from exc
    if manifest.get("format_version") != FORMAT_VERSION or manifest.get("kind") != BACKUP_KIND:
        raise MySQLBackupError("备份类型或版本不受支持。")
    if manifest.get("quiesced") is not True:
        raise MySQLBackupError("备份清单未声明停写一致性边界。")
    records = manifest.get("databases")
    if not isinstance(records, dict) or set(records) != {"agent", "checkpoints"}:
        raise MySQLBackupError("备份必须同时包含 MySQL dump 与检查点快照。")
    for key, filename, kind in (("agent", "agent.sql", "mysql-dump"), ("checkpoints", "checkpoints.db", "sqlite")):
        record = records[key]
        if not isinstance(record, dict) or record.get("file") != filename or record.get("kind") != kind:
            raise MySQLBackupError(f"数据库文件记录无效：{key}。")
        path = directory / filename
        if not path.is_file() or record.get("bytes") != path.stat().st_size:
            raise MySQLBackupError(f"数据库文件大小与清单不一致：{filename}。")
        if record.get("sha256") != sha256(path):
            raise MySQLBackupError(f"数据库文件 SHA-256 与清单不一致：{filename}。")
    try:
        dump = (directory / "agent.sql").read_bytes()
        if b"CREATE TABLE" not in dump or b"`tasks`" not in dump:
            raise MySQLBackupError("MySQL dump 缺少业务表。")
        verify_database(directory / "checkpoints.db", "checkpoints")
    except (sqlite3.Error, BackupError) as exc:
        raise MySQLBackupError(f"备份数据库校验失败：{exc}") from exc
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list):
        raise MySQLBackupError("备份清单缺少 Artifact 列表。")
    verify_artifact_files(directory, artifacts)
    return manifest


def restore_mysql_backup(
    directory: Path,
    database_url: str,
    checkpoint_database_url: str,
    *,
    confirmed: bool = False,
    quiesced: bool = False,
) -> dict:
    if not confirmed or not quiesced:
        raise MySQLBackupError("恢复必须先停止 API 和 Worker，并同时使用 --yes 与 --quiesced。")
    manifest = verify_mysql_backup(directory)
    target = mysql_target(database_url)
    checkpoint = sqlite_path(checkpoint_database_url)
    records = manifest["artifacts"]
    external_records = [record for record in records if record["storage_provider"] != "database"]
    providers = {record["storage_provider"] for record in external_records}
    if providers and providers != {settings.artifact_storage_provider}:
        raise MySQLBackupError("请配置与备份相同的 Artifact provider、目录或 Bucket。")

    transaction_id = uuid.uuid4().hex
    rollback = directory.parent / f".{directory.name}.rollback-{transaction_id}"
    rollback.mkdir()
    staged_checkpoint = checkpoint.with_name(f".{checkpoint.name}.restore-{transaction_id}")
    artifact_rollbacks: dict[tuple[str, str], tuple[Artifact, bytes | None]] = {}
    mysql_started = False
    checkpoint_started = False
    try:
        dump_mysql(target, rollback / "agent.sql")
        snapshot_sqlite(checkpoint, rollback / "checkpoints.db", "checkpoints")
        for artifact in load_artifacts():
            if artifact.storage_provider == "database" or not artifact.storage_key:
                continue
            try:
                previous = read_artifact_object(artifact)
            except ArtifactObjectNotFound:
                previous = None
            key = (artifact.storage_provider, artifact.storage_key)
            artifact_rollbacks[key] = (artifact, previous)
            if previous is not None:
                record = artifact_backup_record(artifact)
                path = rollback / record["file"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(previous)
        for record in external_records:
            artifact = artifact_from_record(record)
            key = (artifact.storage_provider, artifact.storage_key)
            if key not in artifact_rollbacks:
                artifact_rollbacks[key] = (artifact, None)

        mysql_started = True
        restore_mysql(target, directory / "agent.sql")
        checkpoint_started = True
        shutil.copyfile(directory / "checkpoints.db", staged_checkpoint)
        verify_database(staged_checkpoint, "checkpoints")
        os.replace(staged_checkpoint, checkpoint)

        backup_keys = set()
        for record in external_records:
            artifact = artifact_from_record(record)
            backup_keys.add((artifact.storage_provider, artifact.storage_key))
            write_artifact_object(artifact, (directory / record["file"]).read_bytes())
        for key, (artifact, previous) in artifact_rollbacks.items():
            if key not in backup_keys and previous is not None:
                delete_artifact_object(artifact)

        assert_database_current()
        restored_artifacts = {artifact.id: artifact for artifact in load_artifacts()}
        if set(restored_artifacts) != {record["id"] for record in records}:
            raise MySQLBackupError("恢复后的 Artifact 元数据与备份不一致。")
        for record in records:
            read_artifact(restored_artifacts[record["id"]])
        return {
            "database": target["database"],
            "checkpoints": str(checkpoint),
            "artifacts_restored": len(records),
            "rollback_directory": str(rollback),
        }
    except Exception as exc:
        rollback_errors = []
        if mysql_started:
            try:
                restore_mysql(target, rollback / "agent.sql")
            except Exception as rollback_exc:
                rollback_errors.append(f"MySQL：{rollback_exc}")
        if checkpoint_started:
            try:
                shutil.copyfile(rollback / "checkpoints.db", checkpoint)
            except Exception as rollback_exc:
                rollback_errors.append(f"检查点：{rollback_exc}")
        for artifact, previous in reversed(list(artifact_rollbacks.values())):
            try:
                if previous is None:
                    delete_artifact_object(artifact)
                else:
                    write_artifact_object(artifact, previous)
            except Exception as rollback_exc:
                rollback_errors.append(f"Artifact {artifact.id}：{rollback_exc}")
        if rollback_errors:
            raise MySQLBackupError(f"恢复失败且回滚不完整，请立即人工核查：{rollback_errors}") from exc
        shutil.rmtree(rollback, ignore_errors=True)
        if isinstance(exc, BackupError):
            raise
        raise MySQLBackupError(f"恢复失败，已回滚 MySQL、检查点和 Artifact：{exc}") from exc
    finally:
        staged_checkpoint.unlink(missing_ok=True)


def default_backup_directory() -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path("/backups") / timestamp if Path("/backups").is_dir() else Path("backups") / timestamp


def main() -> None:
    parser = argparse.ArgumentParser(description="MySQL、LangGraph 检查点与 Artifact 一致备份恢复")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("create", "verify", "restore"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument(
            "--directory",
            type=Path,
            default=default_backup_directory() if command == "create" else None,
            required=command != "create",
        )
    for command in ("create", "restore"):
        subparsers.choices[command].add_argument("--quiesced", action="store_true", help="确认 API 和 Worker 已停止")
    subparsers.choices["restore"].add_argument("--yes", action="store_true", help="确认替换当前数据库与对象")
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = create_mysql_backup(
                args.directory,
                settings.database_url,
                settings.checkpoint_database_url,
                quiesced=args.quiesced,
            )
        elif args.command == "verify":
            result = verify_mysql_backup(args.directory)
        else:
            result = restore_mysql_backup(
                args.directory,
                settings.database_url,
                settings.checkpoint_database_url,
                confirmed=args.yes,
                quiesced=args.quiesced,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except BackupError as exc:
        parser.exit(1, f"错误：{exc}\n")


if __name__ == "__main__":
    main()
