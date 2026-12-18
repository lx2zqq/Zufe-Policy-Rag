"""新增核对报告草稿标记并回填历史数据。

Revision ID: 0008_policy_evaluation_draft
Revises: 0007_expand_rule_scenarios
Create Date: 2026-12-18
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0008_policy_evaluation_draft"
down_revision: str | None = "0007_expand_rule_scenarios"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None
CHECK_NAME = "ck_policy_evaluations_draft_status_consistency"
INDEX_NAME = "ix_policy_evaluations_user_draft"


def _missing_fields(raw: Any) -> list[Any]:
    if isinstance(raw, str):
        try:
            snapshot = json.loads(raw)
        except json.JSONDecodeError:
            return []
    elif isinstance(raw, dict):
        snapshot = raw
    else:
        return []
    fields = snapshot.get("missing_fields") or []
    return fields if isinstance(fields, list) else []


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "policy_evaluations",
        sa.Column(
            "is_draft",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    rows = bind.execute(
        sa.text(
            "SELECT id, overall_status, rule_snapshot_json FROM policy_evaluations"
        )
    ).all()
    draft_ids = [
        int(row.id)
        for row in rows
        if row.overall_status == "incomplete" or bool(_missing_fields(row.rule_snapshot_json))
    ]
    for row_id in draft_ids:
        bind.execute(
            sa.text(
                "UPDATE policy_evaluations SET is_draft = true WHERE id = :row_id"
            ),
            {"row_id": row_id},
        )

    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_evaluations", recreate="always") as batch_op:
            batch_op.create_check_constraint(
                op.f(CHECK_NAME),
                "is_draft OR overall_status <> 'incomplete'",
            )
    else:
        op.create_check_constraint(
            op.f(CHECK_NAME),
            "policy_evaluations",
            "is_draft OR overall_status <> 'incomplete'",
        )
    op.create_index(
        INDEX_NAME,
        "policy_evaluations",
        ["user_id", "is_draft"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_index(INDEX_NAME, table_name="policy_evaluations")
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_evaluations", recreate="always") as batch_op:
            batch_op.drop_constraint(op.f(CHECK_NAME), type_="check")
            batch_op.drop_column("is_draft")
    else:
        op.drop_constraint(
            op.f(CHECK_NAME),
            "policy_evaluations",
            type_="check",
        )
        op.drop_column("policy_evaluations", "is_draft")
