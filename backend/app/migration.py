from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from app.config import settings
from app.db import engine, migrate_local_schema
from app.models import Base


BASE_DIR = Path(__file__).resolve().parent.parent
INITIAL_REVISION = "814d022c45e3"


class DatabaseMigrationRequired(RuntimeError):
    pass


def migration_config() -> Config:
    config = Config(str(BASE_DIR / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    return config


def head_revision() -> str:
    scripts = ScriptDirectory.from_config(migration_config())
    head = scripts.get_current_head()
    if head is None:
        raise DatabaseMigrationRequired("没有可用的数据库迁移版本。")
    return head


def upgrade_database() -> None:
    if engine.dialect.name == "sqlite":
        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
        if tables - {"alembic_version"} and "alembic_version" not in tables:
            Base.metadata.create_all(bind=engine)
            migrate_local_schema()
            for table in Base.metadata.sorted_tables:
                for index in table.indexes:
                    index.create(bind=engine, checkfirst=True)
            command.stamp(migration_config(), INITIAL_REVISION)
    command.upgrade(migration_config(), "head")


def current_revision() -> str | None:
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        return context.get_current_revision()


def assert_database_current() -> None:
    expected = head_revision()
    actual = current_revision()
    if actual != expected:
        raise DatabaseMigrationRequired(
            f"数据库迁移版本为 {actual or '未初始化'}，要求 {expected}。"
            "请先停止 API 和 Worker，再执行 python -m app.migrate upgrade。"
        )


def prepare_database() -> None:
    if engine.dialect.name == "sqlite":
        upgrade_database()
    else:
        assert_database_current()
