"""normalize legacy sqlite constraints

Revision ID: e1bf7e7c4367
Revises: 814d022c45e3
Create Date: 2026-11-25 01:03:23.115839
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = 'e1bf7e7c4367'
down_revision: Union[str, Sequence[str], None] = '814d022c45e3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return
    inspector = inspect(bind)
    if "tasks" not in inspector.get_table_names():
        return
    columns = {column["name"]: column for column in inspector.get_columns("tasks")}
    indexes = {index["name"] for index in inspector.get_indexes("tasks")}
    has_legacy_retry_index = "uq_tasks_retry_request" in indexes
    if not columns["trace_id"]["nullable"] and not has_legacy_retry_index:
        return
    with op.batch_alter_table("tasks") as batch_op:
        if has_legacy_retry_index:
            batch_op.drop_index("uq_tasks_retry_request")
        if columns["trace_id"]["nullable"]:
            batch_op.alter_column("trace_id", existing_type=sa.String(length=36), nullable=False)
        if has_legacy_retry_index:
            batch_op.create_unique_constraint(
                "uq_tasks_retry_of_id",
                ["retry_of_id", "retry_request_key"],
            )


def downgrade() -> None:
    pass
