"""add task otel parent span

Revision ID: d8f3a6c50b21
Revises: c7a91f2e64ab
Create Date: 2026-12-13 05:10:00.000000
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "d8f3a6c50b21"
down_revision: Union[str, Sequence[str], None] = "c7a91f2e64ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = set() if context.is_offline_mode() else {column["name"] for column in inspect(op.get_bind()).get_columns("tasks")}
    if "trace_parent_span_id" not in columns:
        op.add_column("tasks", sa.Column("trace_parent_span_id", sa.String(length=16), nullable=True))


def downgrade() -> None:
    columns = set() if context.is_offline_mode() else {column["name"] for column in inspect(op.get_bind()).get_columns("tasks")}
    if not columns or "trace_parent_span_id" in columns:
        op.drop_column("tasks", "trace_parent_span_id")
