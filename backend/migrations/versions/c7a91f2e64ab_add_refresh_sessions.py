"""add rotating refresh sessions

Revision ID: c7a91f2e64ab
Revises: b2ffdc374649
Create Date: 2026-12-04 01:30:00.000000
"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = "c7a91f2e64ab"
down_revision: Union[str, Sequence[str], None] = "b2ffdc374649"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = set() if context.is_offline_mode() else set(inspect(op.get_bind()).get_table_names())
    if "refresh_sessions" not in tables:
        op.create_table(
            "refresh_sessions",
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("family_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("token_hash"),
        )
        with op.batch_alter_table("refresh_sessions", schema=None) as batch_op:
            batch_op.create_index(batch_op.f("ix_refresh_sessions_expires_at"), ["expires_at"], unique=False)
            batch_op.create_index(batch_op.f("ix_refresh_sessions_family_id"), ["family_id"], unique=False)
            batch_op.create_index(batch_op.f("ix_refresh_sessions_user_id"), ["user_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("refresh_sessions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_refresh_sessions_user_id"))
        batch_op.drop_index(batch_op.f("ix_refresh_sessions_family_id"))
        batch_op.drop_index(batch_op.f("ix_refresh_sessions_expires_at"))
    op.drop_table("refresh_sessions")
