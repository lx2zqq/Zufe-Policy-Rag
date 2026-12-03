"""通知快照来源白名单加入学校官网（zufe）。

Revision ID: 0002_notice_source_portal_zufe
Revises: 0001_initial
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_notice_source_portal_zufe"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT_NAME = "ck_notice_snapshots_source_portal"


def upgrade() -> None:
    op.drop_constraint(CONSTRAINT_NAME, "notice_snapshots", type_="check")
    op.create_check_constraint(
        CONSTRAINT_NAME,
        "notice_snapshots",
        "source_portal IN ('xsgl', 'jwc', 'zufe')",
    )


def downgrade() -> None:
    op.drop_constraint(CONSTRAINT_NAME, "notice_snapshots", type_="check")
    op.create_check_constraint(
        CONSTRAINT_NAME,
        "notice_snapshots",
        "source_portal IN ('xsgl', 'jwc')",
    )
