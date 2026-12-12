import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing, suppress
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import settings
from app.models import Artifact
from app.services.artifacts import (
    ArtifactObjectNotFound,
    delete_artifact_object,
    read_artifact,
    read_artifact_object,
    write_artifact_object,
)


FORMAT_VERSION = 2
SUPPORTED_FORMAT_VERSIONS = {1, 2}
MANIFEST_NAME = "manifest.json"
DATABASES = {
    "agent": ("agent.db", "tasks"),
    "checkpoints": ("checkpoints.db", "checkpoints"),
}


class BackupError(Exception):
    pass


def sqlite_path(url: str) -> Path:
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite" or not parsed.database or parsed.database == ":memory:":
        raise BackupError("备份与恢复仅支持文件型 SQLite 数据库。")
    return Path(parsed.database).resolve()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_database(path: Path, required_table: str) -> None:
    try:
        with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as connection:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if integrity != ("ok",):
                raise BackupError(f"数据库完整性校验失败：{path.name}。")
            foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
            if foreign_keys:
                raise BackupError(f"数据库外键校验失败：{path.name}。")
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (required_table,)
            ).fetchone()
            if table is None:
                raise BackupError(f"备份缺少必需的 {required_table} 表：{path.name}。")
    except sqlite3.Error as exc:
        raise BackupError(f"无法读取 SQLite 备份 {path.name}：{exc}") from exc


def read_database_artifacts(database_path: Path) -> list[Artifact]:
    with closing(sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "artifacts" not in tables:
            return []
        columns = {row[1] for row in connection.execute("PRAGMA table_info(artifacts)")}
        rows = connection.execute("SELECT * FROM artifacts ORDER BY id").fetchall()
    artifacts = []
    for row in rows:
        content = row["content"]
        payload = (content or "").encode("utf-8")
        artifacts.append(
            Artifact(
                id=row["id"],
                task_id=row["task_id"],
                kind=row["kind"],
                title=row["title"],
                content=content,
                storage_provider=row["storage_provider"] if "storage_provider" in columns else "database",
                storage_key=row["storage_key"] if "storage_key" in columns else None,
                content_type=row["content_type"] if "content_type" in columns else "text/markdown; charset=utf-8",
                size_bytes=row["size_bytes"] if "size_bytes" in columns else len(payload),
                checksum_sha256=(
                    row["checksum_sha256"] if "checksum_sha256" in columns else hashlib.sha256(payload).hexdigest()
                ),
            )
        )
    return artifacts


def artifact_backup_record(artifact: Artifact) -> dict:
    return {
        "id": artifact.id,
        "task_id": artifact.task_id,
        "kind": artifact.kind,
        "title": artifact.title,
        "storage_provider": artifact.storage_provider,
        "storage_key": artifact.storage_key,
        "content_type": artifact.content_type,
        "size_bytes": artifact.size_bytes,
        "checksum_sha256": artifact.checksum_sha256,
        "file": f"artifacts/{hashlib.sha256(artifact.id.encode('utf-8')).hexdigest()}.md",
    }


def artifact_from_record(record: dict) -> Artifact:
    return Artifact(
        id=record["id"],
        task_id=record["task_id"],
        kind=record["kind"],
        title=record["title"],
        content=None,
        storage_provider=record["storage_provider"],
        storage_key=record["storage_key"],
        content_type=record["content_type"],
        size_bytes=record["size_bytes"],
        checksum_sha256=record["checksum_sha256"],
    )


def verify_artifact_backup(directory: Path, manifest: dict) -> list[dict]:
    if manifest["format_version"] == 1:
        return []
    records = manifest.get("artifacts")
    if not isinstance(records, list):
        raise BackupError("备份清单缺少 Artifact 列表。")
    database_artifacts = {artifact.id: artifact for artifact in read_database_artifacts(directory / "agent.db")}
    if {record.get("id") for record in records if isinstance(record, dict)} != set(database_artifacts):
        raise BackupError("Artifact 清单与业务库元数据不一致。")
    for record in records:
        if not isinstance(record, dict):
            raise BackupError("Artifact 清单记录无效。")
        artifact = database_artifacts[record["id"]]
        expected = artifact_backup_record(artifact)
        if any(record.get(key) != value for key, value in expected.items() if key != "file"):
            raise BackupError(f"Artifact 元数据与业务库不一致：{artifact.id}。")
        if record.get("file") != expected["file"]:
            raise BackupError(f"Artifact 文件名无效：{artifact.id}。")
        path = directory / expected["file"]
        if not path.is_file() or path.stat().st_size != artifact.size_bytes:
            raise BackupError(f"Artifact 文件大小与清单不一致：{artifact.id}。")
        if sha256(path) != artifact.checksum_sha256:
            raise BackupError(f"Artifact 文件 SHA-256 与清单不一致：{artifact.id}。")
    return records


def create_backup(directory: Path, database_url: str, checkpoint_database_url: str) -> dict:
    if directory.exists():
        raise BackupError("备份目录已存在，请使用新的空目录，避免覆盖历史备份。")
    sources = {
        "agent": sqlite_path(database_url),
        "checkpoints": sqlite_path(checkpoint_database_url),
    }
    for source in sources.values():
        if not source.is_file():
            raise BackupError(f"源数据库不存在：{source.name}。")

    directory.mkdir(parents=True)
    manifest = {
        "format_version": FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "databases": {},
        "artifacts": [],
    }
    try:
        for key, source in sources.items():
            filename, required_table = DATABASES[key]
            destination = directory / filename
            with closing(sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)) as source_db:
                with closing(sqlite3.connect(destination)) as destination_db:
                    with destination_db:
                        source_db.backup(destination_db)
            verify_database(destination, required_table)
            manifest["databases"][key] = {
                "file": filename,
                "bytes": destination.stat().st_size,
                "sha256": sha256(destination),
            }
        for artifact in read_database_artifacts(directory / "agent.db"):
            payload = read_artifact(artifact).encode("utf-8")
            record = artifact_backup_record(artifact)
            destination = directory / record["file"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
            manifest["artifacts"].append(record)
        manifest_path = directory / MANIFEST_NAME
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def verify_backup(directory: Path) -> dict:
    manifest_path = directory / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BackupError("备份清单不存在或不是有效 JSON。") from exc
    if manifest.get("format_version") not in SUPPORTED_FORMAT_VERSIONS:
        raise BackupError("备份清单版本不受支持。")
    records = manifest.get("databases")
    if not isinstance(records, dict) or set(records) != set(DATABASES):
        raise BackupError("备份清单必须同时包含业务库和检查点库。")

    for key, (expected_filename, required_table) in DATABASES.items():
        record = records[key]
        if not isinstance(record, dict) or record.get("file") != expected_filename:
            raise BackupError(f"备份清单中的 {key} 文件记录无效。")
        path = directory / expected_filename
        if not path.is_file() or record.get("bytes") != path.stat().st_size:
            raise BackupError(f"备份文件大小与清单不一致：{expected_filename}。")
        if record.get("sha256") != sha256(path):
            raise BackupError(f"备份文件 SHA-256 与清单不一致：{expected_filename}。")
        verify_database(path, required_table)
    verify_artifact_backup(directory, manifest)
    return manifest


def restore_backup(
    directory: Path,
    database_url: str,
    checkpoint_database_url: str,
    *,
    confirmed: bool = False,
) -> dict:
    if not confirmed:
        raise BackupError("恢复会替换当前数据库；停止 API 和 Worker 后，使用 --yes 明确确认。")
    manifest = verify_backup(directory)
    artifact_records = manifest.get("artifacts", [])
    external_records = [record for record in artifact_records if record["storage_provider"] != "database"]
    providers = {record["storage_provider"] for record in external_records}
    if providers and providers != {settings.artifact_storage_provider}:
        raise BackupError("恢复外部 Artifact 前，请配置与备份相同的存储 provider、目录或 Bucket。")
    targets = {
        "agent": sqlite_path(database_url),
        "checkpoints": sqlite_path(checkpoint_database_url),
    }
    transaction_id = uuid.uuid4().hex
    staged: dict[str, Path] = {}
    rollbacks: dict[str, list[tuple[Path, Path]]] = {key: [] for key in targets}
    replaced: list[str] = []
    artifact_rollbacks: list[tuple[Artifact, bytes | None]] = []
    artifact_rollback_directory = directory.parent / f"{directory.name}.pre-restore-{transaction_id}"
    artifact_rollback_files: list[Path] = []
    try:
        for key, target in targets.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            filename, _ = DATABASES[key]
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=f".{target.name}.restore-", suffix=".tmp", delete=False
            ) as file:
                staged[key] = Path(file.name)
            shutil.copyfile(directory / filename, staged[key])
            if sha256(staged[key]) != sha256(directory / filename):
                raise BackupError("恢复暂存文件校验失败。")
            verify_database(staged[key], DATABASES[key][1])

        for key, target in targets.items():
            for original in (target, Path(f"{target}-wal"), Path(f"{target}-shm")):
                if original.exists():
                    rollback = original.with_name(f"{original.name}.pre-restore-{transaction_id}")
                    os.replace(original, rollback)
                    rollbacks[key].append((original, rollback))
            os.replace(staged[key], target)
            replaced.append(key)
        for record in external_records:
            artifact = artifact_from_record(record)
            try:
                previous = read_artifact_object(artifact)
            except ArtifactObjectNotFound:
                previous = None
            artifact_rollbacks.append((artifact, previous))
            if previous is not None:
                rollback_path = artifact_rollback_directory / record["file"]
                rollback_path.parent.mkdir(parents=True, exist_ok=True)
                rollback_path.write_bytes(previous)
                artifact_rollback_files.append(rollback_path)
            write_artifact_object(artifact, (directory / record["file"]).read_bytes())
        return {
            "restored": {key: str(target) for key, target in targets.items()},
            "artifacts_restored": len(artifact_records),
            "rollback_files": [
                str(rollback) for entries in rollbacks.values() for _, rollback in entries
            ] + [str(path) for path in artifact_rollback_files],
        }
    except Exception as exc:
        artifact_rollback_error = None
        for artifact, previous in reversed(artifact_rollbacks):
            try:
                if previous is None:
                    delete_artifact_object(artifact)
                else:
                    write_artifact_object(artifact, previous)
            except Exception as rollback_exc:
                artifact_rollback_error = rollback_exc
        for key in reversed(replaced):
            target = targets[key]
            target.unlink(missing_ok=True)
        for entries in rollbacks.values():
            for original, rollback in reversed(entries):
                if rollback.exists():
                    os.replace(rollback, original)
        shutil.rmtree(artifact_rollback_directory, ignore_errors=True)
        if artifact_rollback_error is not None:
            raise BackupError(f"恢复失败且 Artifact 回滚失败，请立即人工核查：{artifact_rollback_error}") from exc
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"恢复失败，已尝试回滚；请确认 API 和 Worker 已停止：{exc}") from exc
    finally:
        for path in staged.values():
            with suppress(OSError):
                path.unlink(missing_ok=True)


def default_backup_directory() -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path("backups") / timestamp


def main() -> None:
    parser = argparse.ArgumentParser(description="SQLite 双库与 Artifact 产物备份恢复")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("create", "verify", "restore"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument(
            "--directory",
            type=Path,
            default=default_backup_directory() if command == "create" else None,
            required=command != "create",
        )
    subparsers.choices["restore"].add_argument(
        "--yes", action="store_true", help="确认已停止 API 和 Worker，并替换当前数据库"
    )
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = create_backup(args.directory, settings.database_url, settings.checkpoint_database_url)
        elif args.command == "verify":
            result = verify_backup(args.directory)
        else:
            result = restore_backup(
                args.directory,
                settings.database_url,
                settings.checkpoint_database_url,
                confirmed=args.yes,
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except BackupError as exc:
        parser.exit(1, f"错误：{exc}\n")


if __name__ == "__main__":
    main()
