"""为 qa_records 增加流式状态与错误信息字段。

Revision ID: 0011_qa_record_status
Revises: 0010_stage3_admin_sync_security
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_qa_record_status"
down_revision: str | None = "0010_stage3_admin_sync_security"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUS_CHECK_NAME = "ck_qa_records_status"
STATUS_CHECK_SQL = "status IN ('streaming', 'completed', 'aborted', 'failed')"
STATUS_INDEX_NAME = "ix_qa_records_status"


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "qa_records",
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'completed'"),
        ),
    )
    op.add_column(
        "qa_records",
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.create_index(STATUS_INDEX_NAME, "qa_records", ["status"])
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("qa_records", recreate="always") as batch_op:
            batch_op.create_check_constraint(
                STATUS_CHECK_NAME,
                STATUS_CHECK_SQL,
            )
    else:
        op.create_check_constraint(
            STATUS_CHECK_NAME,
            "qa_records",
            STATUS_CHECK_SQL,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("qa_records", recreate="always") as batch_op:
            batch_op.drop_constraint(STATUS_CHECK_NAME, type_="check")
    else:
        op.drop_constraint(STATUS_CHECK_NAME, "qa_records", type_="check")
    op.drop_index(STATUS_INDEX_NAME, table_name="qa_records")
    op.drop_column("qa_records", "error_message")
    op.drop_column("qa_records", "status")
