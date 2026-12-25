"""通知新增 academic_year 列并按显式学年/发布日期回填。

Revision ID: 0014_notice_academic_year
Revises: 0013_notice_keep_forever
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.services.notice_academic_year import resolve_notice_academic_year

revision: str = "0014_notice_academic_year"
down_revision: str | None = "0013_notice_keep_forever"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

notice_snapshots = sa.table(
    "notice_snapshots",
    sa.column("id", sa.BigInteger()),
    sa.column("title", sa.String()),
    sa.column("content", sa.Text()),
    sa.column("publish_date", sa.Date()),
    sa.column("notice_type", sa.String()),
    sa.column("academic_year", sa.String(length=20)),
)


def upgrade() -> None:
    op.add_column(
        "notice_snapshots",
        sa.Column("academic_year", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_notice_snapshots_academic_year",
        "notice_snapshots",
        ["academic_year"],
        unique=False,
    )

    bind = op.get_bind()
    rows = bind.execute(
        sa.select(
            notice_snapshots.c.id,
            notice_snapshots.c.title,
            notice_snapshots.c.content,
            notice_snapshots.c.publish_date,
            notice_snapshots.c.notice_type,
        )
    ).all()
    for notice_id, title, content, publish_date, notice_type in rows:
        academic_year = resolve_notice_academic_year(
            title=title,
            content=content,
            publish_date=publish_date,
            notice_type=notice_type,
        )
        if academic_year is not None:
            bind.execute(
                notice_snapshots.update()
                .where(notice_snapshots.c.id == notice_id)
                .values(academic_year=academic_year)
            )


def downgrade() -> None:
    op.drop_index("ix_notice_snapshots_academic_year", table_name="notice_snapshots")
    op.drop_column("notice_snapshots", "academic_year")
