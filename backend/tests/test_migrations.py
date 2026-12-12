import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app import migration
from app.models import Base


BACKEND_DIR = Path(__file__).resolve().parents[1]


def run_migration_cli(database_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["AGENT_DATABASE_URL"] = f"sqlite:///{database_path.as_posix()}"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def test_empty_database_upgrade_is_idempotent_and_matches_models(tmp_path):
    database_path = tmp_path / "empty.db"
    for _ in range(2):
        result = run_migration_cli(database_path, "app.migrate", "upgrade")
        assert result.returncode == 0, result.stdout + result.stderr

    check = run_migration_cli(database_path, "app.migrate", "check")
    assert check.returncode == 0, check.stdout + check.stderr
    drift = run_migration_cli(database_path, "alembic", "check")
    assert drift.returncode == 0, drift.stdout + drift.stderr

    with sqlite3.connect(database_path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert set(Base.metadata.tables) <= tables
    assert revision == migration.head_revision()


def test_legacy_database_is_baselined_without_losing_business_data(tmp_path):
    database_path = tmp_path / "legacy.db"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE tasks (
                id VARCHAR(36) PRIMARY KEY NOT NULL,
                goal TEXT NOT NULL,
                status VARCHAR(32) NOT NULL,
                risk_level VARCHAR(16) NOT NULL,
                context JSON NOT NULL,
                result JSON,
                confirmation_preview JSON,
                confirmation_key VARCHAR(128),
                error TEXT,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                task_id VARCHAR(36) NOT NULL REFERENCES tasks(id),
                seq INTEGER NOT NULL,
                type VARCHAR(64) NOT NULL,
                payload JSON NOT NULL,
                created_at DATETIME NOT NULL,
                UNIQUE(task_id, seq)
            );
            CREATE TABLE artifacts (
                id VARCHAR(36) PRIMARY KEY NOT NULL,
                task_id VARCHAR(36) NOT NULL REFERENCES tasks(id),
                kind VARCHAR(32) NOT NULL,
                title VARCHAR(200) NOT NULL,
                content TEXT NOT NULL,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE orders (
                id VARCHAR(32) PRIMARY KEY NOT NULL,
                customer_name VARCHAR(100) NOT NULL,
                product VARCHAR(200) NOT NULL,
                amount FLOAT NOT NULL,
                status VARCHAR(32) NOT NULL,
                delivered_at DATETIME
            );
            CREATE TABLE return_appointments (
                id VARCHAR(36) PRIMARY KEY NOT NULL,
                order_id VARCHAR(32) NOT NULL,
                reason TEXT NOT NULL,
                status VARCHAR(32) NOT NULL,
                created_at DATETIME NOT NULL,
                UNIQUE(order_id),
                FOREIGN KEY(order_id) REFERENCES orders(id)
            );
            INSERT INTO tasks VALUES (
                'task-legacy', 'legacy goal', 'completed', 'read_only', '{}', NULL,
                NULL, NULL, NULL, '2026-01-01 00:00:00', '2026-01-01 00:00:00'
            );
            INSERT INTO events(task_id, seq, type, payload, created_at) VALUES
                ('task-legacy', 1, 'RUN_STARTED', '{}', '2026-01-01 00:00:00'),
                ('task-legacy', 2, 'RUN_FINISHED', '{}', '2026-01-01 00:00:01');
            INSERT INTO artifacts VALUES (
                'artifact-legacy', 'task-legacy', 'report', '旧周报', '# 售后周报\n政策依据',
                '2026-01-01 00:00:02'
            );
            INSERT INTO orders VALUES (
                'SO-LEGACY', '客户', '商品', 100, 'delivered', '2026-01-01 00:00:00'
            );
            """
        )

    result = run_migration_cli(database_path, "app.migrate", "upgrade")
    assert result.returncode == 0, result.stdout + result.stderr
    drift = run_migration_cli(database_path, "alembic", "check")
    assert drift.returncode == 0, drift.stdout + drift.stderr

    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        task = connection.execute("SELECT * FROM tasks WHERE id = 'task-legacy'").fetchone()
        order = connection.execute("SELECT * FROM orders WHERE id = 'SO-LEGACY'").fetchone()
        artifact = connection.execute("SELECT * FROM artifacts WHERE id = 'artifact-legacy'").fetchone()
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        indexes = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert task["goal"] == "legacy goal"
    assert task["trace_id"] == "task-legacy"
    assert task["trace_parent_span_id"] is None
    assert task["tenant_id"] == "tenant-a"
    assert task["event_seq"] == 2
    assert order["tenant_id"] == "tenant-a"
    artifact_payload = "# 售后周报\n政策依据".encode("utf-8")
    assert artifact["storage_provider"] == "database"
    assert artifact["size_bytes"] == len(artifact_payload)
    assert artifact["checksum_sha256"] == hashlib.sha256(artifact_payload).hexdigest()
    assert revision == migration.head_revision()
    assert set(Base.metadata.tables) <= tables
    assert "ix_tasks_tenant_id" in indexes
    assert "uq_tasks_retry_request" not in indexes


def test_mysql_migration_sql_can_be_rendered_without_a_server():
    env = os.environ.copy()
    env["AGENT_DATABASE_URL"] = "mysql+pymysql://demo:demo@127.0.0.1/agent"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CREATE TABLE tasks" in result.stdout
    assert "CREATE TABLE knowledge_documents" in result.stdout
    assert "trace_parent_span_id" in result.stdout


def test_check_rejects_an_unversioned_database(tmp_path):
    database_path = tmp_path / "unversioned.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute("CREATE TABLE tasks (id VARCHAR(36) PRIMARY KEY)")

    result = run_migration_cli(database_path, "app.migrate", "check")
    assert result.returncode != 0
    assert "python -m app.migrate upgrade" in result.stderr


def test_non_sqlite_startup_never_auto_migrates(monkeypatch):
    class Dialect:
        name = "mysql"

    class Engine:
        dialect = Dialect()

    monkeypatch.setattr(migration, "engine", Engine())
    monkeypatch.setattr(migration, "upgrade_database", lambda: pytest.fail("不应自动执行迁移"))
    monkeypatch.setattr(
        migration,
        "assert_database_current",
        lambda: (_ for _ in ()).throw(migration.DatabaseMigrationRequired("需要迁移")),
    )
    with pytest.raises(migration.DatabaseMigrationRequired, match="需要迁移"):
        migration.prepare_database()
