"""统一政策与通知的来源渠道白名单。

Revision ID: 0005_unify_source_portals
Revises: 0004_notice_chunks
Create Date: 2026-12-05
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005_unify_source_portals"
down_revision: str | None = "0004_notice_chunks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

POLICY_CONSTRAINT = "ck_policy_documents_source_portal"
NOTICE_CONSTRAINT = "ck_notice_snapshots_source_portal"
# 政策与通知共用同一批采集站点，互转时无需再做渠道映射。
UNIFIED_PORTAL_CHECK = "source_portal IN ('open', 'zufe', 'xsgl', 'jwc')"


def upgrade() -> None:
    # op.f() 阻止 Alembic 命名约定对已带前缀的约束名再次拼接。
    op.drop_constraint(op.f(POLICY_CONSTRAINT), "policy_documents", type_="check")
    op.create_check_constraint(
        op.f(POLICY_CONSTRAINT),
        "policy_documents",
        UNIFIED_PORTAL_CHECK,
    )
    op.drop_constraint(op.f(NOTICE_CONSTRAINT), "notice_snapshots", type_="check")
    op.create_check_constraint(
        op.f(NOTICE_CONSTRAINT),
        "notice_snapshots",
        UNIFIED_PORTAL_CHECK,
    )


def downgrade() -> None:
    op.drop_constraint(op.f(POLICY_CONSTRAINT), "policy_documents", type_="check")
    op.create_check_constraint(
        op.f(POLICY_CONSTRAINT),
        "policy_documents",
        "source_portal IN ('open', 'xsgl', 'jwc')",
    )
    op.drop_constraint(op.f(NOTICE_CONSTRAINT), "notice_snapshots", type_="check")
    op.create_check_constraint(
        op.f(NOTICE_CONSTRAINT),
        "notice_snapshots",
        "source_portal IN ('xsgl', 'jwc', 'zufe')",
    )
