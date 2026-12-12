import hashlib
from pathlib import Path

import pytest

import app.mysql_backup as mysql_backup
from app.config import settings
from app.models import Artifact
from app.services.artifacts import get_artifact_storage, read_artifact_object, write_artifact_object
from tests.test_backup import BackupS3Client, make_database, read_value, update_value


DATABASE_URL = "mysql+pymysql://agent:demo-password@mysql:3306/agent"
ORIGINAL_DUMP = b"CREATE TABLE `tasks` (id TEXT); -- before-backup"
CURRENT_DUMP = b"CREATE TABLE `tasks` (id TEXT); -- after-backup"


@pytest.fixture
def backup_environment(monkeypatch, tmp_path):
    client = BackupS3Client()
    monkeypatch.setattr(settings, "artifact_storage_provider", "s3")
    monkeypatch.setattr(settings, "artifact_s3_bucket", "agent-test")
    monkeypatch.setattr("app.services.artifacts.boto3.client", lambda *args, **kwargs: client)
    get_artifact_storage.cache_clear()
    checkpoint = tmp_path / "checkpoints.db"
    make_database(checkpoint, "checkpoints", "checkpoint-before")
    payload = b"before-backup"
    artifact = Artifact(
        id="artifact-1",
        task_id="task-1",
        kind="report",
        title="report",
        content=None,
        storage_provider="s3",
        storage_key="agent-artifacts/tenant/task-1/report.md",
        content_type="text/markdown; charset=utf-8",
        size_bytes=len(payload),
        checksum_sha256=hashlib.sha256(payload).hexdigest(),
    )
    write_artifact_object(artifact, payload)
    artifacts = [artifact]
    mysql = {"dump": ORIGINAL_DUMP}
    def restore_dump(target, source):
        payload = source.read_bytes()
        mysql.update(dump=payload)
        if payload == ORIGINAL_DUMP:
            artifacts[:] = artifacts[:1]

    monkeypatch.setattr(mysql_backup, "dump_mysql", lambda target, destination: destination.write_bytes(mysql["dump"]))
    monkeypatch.setattr(mysql_backup, "restore_mysql", restore_dump)
    monkeypatch.setattr(mysql_backup, "load_artifacts", lambda: list(artifacts))
    monkeypatch.setattr(mysql_backup, "assert_database_current", lambda: None)
    yield {
        "artifact": artifact,
        "artifacts": artifacts,
        "checkpoint": checkpoint,
        "client": client,
        "mysql": mysql,
    }
    get_artifact_storage.cache_clear()


def checkpoint_url(environment) -> str:
    return f"sqlite:///{environment['checkpoint'].as_posix()}"


def test_create_requires_quiesced_and_mysql_url(backup_environment, tmp_path):
    with pytest.raises(mysql_backup.MySQLBackupError, match="--quiesced"):
        mysql_backup.create_mysql_backup(tmp_path / "backup", DATABASE_URL, checkpoint_url(backup_environment))
    with pytest.raises(mysql_backup.MySQLBackupError, match="MySQL 数据库 URL"):
        mysql_backup.create_mysql_backup(
            tmp_path / "backup",
            checkpoint_url(backup_environment),
            checkpoint_url(backup_environment),
            quiesced=True,
        )
    with pytest.raises(mysql_backup.MySQLBackupError, match="--yes"):
        mysql_backup.restore_mysql_backup(tmp_path / "backup", DATABASE_URL, checkpoint_url(backup_environment))


def test_create_and_verify_mysql_checkpoint_artifact_backup(backup_environment, tmp_path):
    backup = tmp_path / "backup"
    manifest = mysql_backup.create_mysql_backup(backup, DATABASE_URL, checkpoint_url(backup_environment), quiesced=True)
    assert manifest["kind"] == "mysql-checkpoint-artifacts"
    assert manifest["backup_directory"] == str(backup)
    assert manifest["quiesced"] is True
    assert len(manifest["artifacts"]) == 1
    assert (backup / "agent.sql").read_bytes() == ORIGINAL_DUMP
    assert read_value(backup / "checkpoints.db", "checkpoints") == "checkpoint-before"
    assert mysql_backup.verify_mysql_backup(backup) == manifest


def test_restore_replaces_all_stores_and_removes_later_objects(backup_environment, tmp_path, monkeypatch):
    real_replace = mysql_backup.os.replace

    def checked_replace(source, destination):
        if str(destination).endswith("checkpoints.db"):
            assert Path(source).parent == Path(destination).parent
        real_replace(source, destination)

    monkeypatch.setattr(mysql_backup.os, "replace", checked_replace)
    backup = tmp_path / "backup"
    mysql_backup.create_mysql_backup(backup, DATABASE_URL, checkpoint_url(backup_environment), quiesced=True)
    environment = backup_environment
    environment["mysql"]["dump"] = CURRENT_DUMP
    update_value(environment["checkpoint"], "checkpoints", "checkpoint-after")
    write_artifact_object(environment["artifact"], b"after-backup")
    later_payload = b"later-object"
    later = Artifact(
        id="artifact-2",
        task_id="task-2",
        kind="report",
        title="later",
        content=None,
        storage_provider="s3",
        storage_key="agent-artifacts/tenant/task-2/report.md",
        content_type="text/markdown; charset=utf-8",
        size_bytes=len(later_payload),
        checksum_sha256=hashlib.sha256(later_payload).hexdigest(),
    )
    environment["artifacts"].append(later)
    write_artifact_object(later, later_payload)

    result = mysql_backup.restore_mysql_backup(
        backup,
        DATABASE_URL,
        checkpoint_url(environment),
        confirmed=True,
        quiesced=True,
    )
    assert result["artifacts_restored"] == 1
    assert environment["mysql"]["dump"] == ORIGINAL_DUMP
    assert read_value(environment["checkpoint"], "checkpoints") == "checkpoint-before"
    assert read_artifact_object(environment["artifact"]) == b"before-backup"
    assert ("agent-test", later.storage_key) not in environment["client"].objects
    assert Path(result["rollback_directory"]).is_dir()


def test_tampered_backup_cannot_modify_current_stores(backup_environment, tmp_path):
    backup = tmp_path / "backup"
    manifest = mysql_backup.create_mysql_backup(backup, DATABASE_URL, checkpoint_url(backup_environment), quiesced=True)
    (backup / manifest["artifacts"][0]["file"]).write_bytes(b"XXXXXXXXXXXXX")
    environment = backup_environment
    environment["mysql"]["dump"] = CURRENT_DUMP
    write_artifact_object(environment["artifact"], b"after-backup")

    with pytest.raises(mysql_backup.MySQLBackupError, match="SHA-256"):
        mysql_backup.restore_mysql_backup(
            backup,
            DATABASE_URL,
            checkpoint_url(environment),
            confirmed=True,
            quiesced=True,
        )
    assert environment["mysql"]["dump"] == CURRENT_DUMP
    assert read_artifact_object(environment["artifact"]) == b"after-backup"


def test_artifact_failure_rolls_back_mysql_checkpoint_and_object(backup_environment, tmp_path, monkeypatch):
    backup = tmp_path / "backup"
    mysql_backup.create_mysql_backup(backup, DATABASE_URL, checkpoint_url(backup_environment), quiesced=True)
    environment = backup_environment
    environment["mysql"]["dump"] = CURRENT_DUMP
    update_value(environment["checkpoint"], "checkpoints", "checkpoint-after")
    write_artifact_object(environment["artifact"], b"after-backup")
    real_write = mysql_backup.write_artifact_object

    def fail_before_backup(artifact, payload):
        if payload == b"before-backup":
            raise mysql_backup.BackupError("injected object failure")
        real_write(artifact, payload)

    monkeypatch.setattr(mysql_backup, "write_artifact_object", fail_before_backup)
    with pytest.raises(mysql_backup.BackupError, match="injected object failure"):
        mysql_backup.restore_mysql_backup(
            backup,
            DATABASE_URL,
            checkpoint_url(environment),
            confirmed=True,
            quiesced=True,
        )
    assert environment["mysql"]["dump"] == CURRENT_DUMP
    assert read_value(environment["checkpoint"], "checkpoints") == "checkpoint-after"
    assert read_artifact_object(environment["artifact"]) == b"after-backup"
    assert not list(tmp_path.glob(".backup.rollback-*"))
