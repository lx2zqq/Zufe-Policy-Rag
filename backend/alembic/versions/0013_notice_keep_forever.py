"""通知新增长期保留标记，与列表置顶显示解耦。

Revision ID: 0013_notice_keep_forever
Revises: 0012_rule_id_nullable
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_notice_keep_forever"
down_revision: str | None = "0012_rule_id_nullable"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

notice_snapshots = sa.table(
    "notice_snapshots",
    sa.column("is_pinned", sa.Boolean()),
    sa.column("keep_forever", sa.Boolean()),
)


def upgrade() -> None:
    op.add_column(
        "notice_snapshots",
        sa.Column(
            "keep_forever",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    # 存量数据历史上用 is_pinned 同时表示长期保留，升级时同步回填避免行为退化。
    op.execute(
        notice_snapshots.update()
        .where(notice_snapshots.c.is_pinned.is_(True))
        .values(keep_forever=True)
    )


def downgrade() -> None:
    # 降级回旧版本仅认识 is_pinned 的结构时，先把长期保留标记折叠回置顶。
    op.execute(
        notice_snapshots.update()
        .where(notice_snapshots.c.keep_forever.is_(True))
        .values(is_pinned=True)
    )
    op.drop_column("notice_snapshots", "keep_forever")
