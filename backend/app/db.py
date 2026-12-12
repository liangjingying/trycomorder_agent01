from collections.abc import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings


class Base(DeclarativeBase):
    pass


engine_options: dict = {}
if settings.database_url.startswith("sqlite"):
    engine_options["connect_args"] = {"check_same_thread": False}
    if settings.database_url in {"sqlite://", "sqlite:///:memory:"}:
        engine_options["poolclass"] = StaticPool
else:
    engine_options["pool_pre_ping"] = True

engine = create_engine(settings.database_url, **engine_options)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as db:
        yield db


def migrate_local_schema() -> None:
    if not settings.database_url.startswith("sqlite"):
        return
    additions = {
        "tasks": {
            "trace_id": "VARCHAR(36)",
            "trace_parent_span_id": "VARCHAR(16)",
            "tenant_id": "VARCHAR(64) NOT NULL DEFAULT 'tenant-a'",
            "user_id": "VARCHAR(36) NOT NULL DEFAULT 'user-operator'",
            "event_seq": "INTEGER NOT NULL DEFAULT 0",
            "worker_id": "VARCHAR(64)",
            "lease_expires_at": "DATETIME",
            "worker_attempts": "INTEGER NOT NULL DEFAULT 0",
            "cancel_requested_at": "DATETIME",
            "retry_of_id": "VARCHAR(36)",
            "retry_request_key": "VARCHAR(128)",
            "retry_attempt": "INTEGER NOT NULL DEFAULT 1",
        },
        "orders": {"tenant_id": "VARCHAR(64) NOT NULL DEFAULT 'tenant-a'"},
        "return_appointments": {"tenant_id": "VARCHAR(64) NOT NULL DEFAULT 'tenant-a'"},
    }
    with engine.begin() as connection:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        for table, columns in additions.items():
            if table not in tables:
                continue
            existing = {column["name"] for column in inspector.get_columns(table)}
            for column, definition in columns.items():
                if column not in existing:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {definition}"))
        if "tasks" in tables:
            connection.execute(text("UPDATE tasks SET trace_id = id WHERE trace_id IS NULL"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tasks_trace_id ON tasks (trace_id)"))
            connection.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_retry_request "
                    "ON tasks (retry_of_id, retry_request_key)"
                )
            )
            connection.execute(
                text(
                    "UPDATE tasks SET event_seq = COALESCE("
                    "(SELECT MAX(events.seq) FROM events WHERE events.task_id = tasks.id), 0)"
                )
            )
