"""add artifact object storage metadata

Revision ID: b2ffdc374649
Revises: e1bf7e7c4367
Create Date: 2026-11-25 01:48:06.437048
"""
import hashlib
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy import inspect


revision: str = 'b2ffdc374649'
down_revision: Union[str, Sequence[str], None] = 'e1bf7e7c4367'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {"content": {"nullable": False}} if context.is_offline_mode() else {
        column["name"]: column for column in inspect(op.get_bind()).get_columns("artifacts")
    }
    additions = {
        "storage_provider": sa.Column("storage_provider", sa.String(length=32), server_default="database", nullable=False),
        "storage_key": sa.Column("storage_key", sa.String(length=500), nullable=True),
        "content_type": sa.Column(
            "content_type", sa.String(length=100), server_default="text/markdown; charset=utf-8", nullable=False
        ),
        "size_bytes": sa.Column("size_bytes", sa.Integer(), server_default="0", nullable=False),
        "checksum_sha256": sa.Column("checksum_sha256", sa.String(length=64), nullable=True),
    }
    if any(name not in columns for name in additions) or not columns["content"]["nullable"]:
        with op.batch_alter_table("artifacts") as batch_op:
            for name, column in additions.items():
                if name not in columns:
                    batch_op.add_column(column)
            if not columns["content"]["nullable"]:
                batch_op.alter_column("content", existing_type=sa.Text(), nullable=True)

    artifacts = sa.table(
        "artifacts",
        sa.column("id", sa.String(length=36)),
        sa.column("content", sa.Text()),
        sa.column("storage_provider", sa.String(length=32)),
        sa.column("content_type", sa.String(length=100)),
        sa.column("size_bytes", sa.Integer()),
        sa.column("checksum_sha256", sa.String(length=64)),
    )
    connection = op.get_bind()
    if connection.dialect.name == "mysql":
        op.execute(
            """
            UPDATE artifacts SET
                storage_provider = 'database',
                content_type = 'text/markdown; charset=utf-8',
                size_bytes = OCTET_LENGTH(COALESCE(content, '')),
                checksum_sha256 = SHA2(COALESCE(content, ''), 256)
            """
        )
    elif context.is_offline_mode():
        raise RuntimeError("该数据库的离线迁移尚未实现产物校验和回填。")
    else:
        rows = connection.execute(sa.select(artifacts.c.id, artifacts.c.content)).mappings().all()
        for row in rows:
            payload = (row["content"] or "").encode("utf-8")
            connection.execute(
                sa.update(artifacts)
                .where(artifacts.c.id == row["id"])
                .values(
                    storage_provider="database",
                    content_type="text/markdown; charset=utf-8",
                    size_bytes=len(payload),
                    checksum_sha256=hashlib.sha256(payload).hexdigest(),
                )
            )

    if columns.get("checksum_sha256", {}).get("nullable", True):
        with op.batch_alter_table("artifacts") as batch_op:
            batch_op.alter_column("checksum_sha256", existing_type=sa.String(length=64), nullable=False)
            batch_op.alter_column("storage_provider", existing_type=sa.String(length=32), server_default=None)
            batch_op.alter_column("content_type", existing_type=sa.String(length=100), server_default=None)
            batch_op.alter_column("size_bytes", existing_type=sa.Integer(), server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("artifacts") as batch_op:
        batch_op.drop_column("checksum_sha256")
        batch_op.drop_column("size_bytes")
        batch_op.drop_column("content_type")
        batch_op.drop_column("storage_key")
        batch_op.drop_column("storage_provider")
        batch_op.alter_column("content", existing_type=sa.Text(), nullable=False)
