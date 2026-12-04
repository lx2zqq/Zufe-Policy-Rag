"""通知切片表、向量索引与长期保留标记。

Revision ID: 0004_notice_chunks
Revises: 0003_user_is_active
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from alembic import op

revision: str = "0004_notice_chunks"
down_revision: str | None = "0003_user_is_active"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "notice_snapshots",
        sa.Column(
            "is_pinned",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )

    op.create_table(
        "notice_chunks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("notice_id", sa.BigInteger(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section_title", sa.String(length=255), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("embedding", Vector(dim=1024), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["notice_id"],
            ["notice_snapshots.id"],
            name="fk_notice_chunks_notice_id_notice_snapshots",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notice_chunks"),
    )
    op.create_index("ix_notice_chunks_notice_id", "notice_chunks", ["notice_id"])
    op.create_index(
        "ix_notice_chunks_embedding_hnsw",
        "notice_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_notice_chunks_embedding_hnsw", table_name="notice_chunks")
    op.drop_index("ix_notice_chunks_notice_id", table_name="notice_chunks")
    op.drop_table("notice_chunks")
    op.drop_column("notice_snapshots", "is_pinned")
