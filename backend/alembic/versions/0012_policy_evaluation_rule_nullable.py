"""核对报告允许在规则物理删除后保留：rule_id 改可空并设置 SET NULL。

Revision ID: 0012_policy_evaluation_rule_nullable
Revises: 0011_qa_record_status
Create Date: 2026-12-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_policy_evaluation_rule_nullable"
down_revision: str | None = "0011_qa_record_status"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ID_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
FK_NAME = "fk_policy_evaluations_rule_id_policy_rules"
LEGACY_RULE_KEY = "legacy_deleted_rule"


def _backfill_orphan_evaluations(bind: sa.Connection) -> None:
    """降级恢复 NOT NULL 前，把所有已失去规则的报告挂到兜底停用规则。"""

    orphan_count = int(
        bind.execute(
            sa.text("SELECT COUNT(*) FROM policy_evaluations WHERE rule_id IS NULL")
        ).scalar()
        or 0
    )
    if orphan_count == 0:
        return
    placeholder_id = bind.execute(
        sa.text(
            "SELECT id FROM policy_rules WHERE rule_key = :rule_key "
            "ORDER BY id LIMIT 1"
        ),
        {"rule_key": LEGACY_RULE_KEY},
    ).scalar()
    if placeholder_id is None:
        bind.execute(
            sa.text(
                "INSERT INTO policy_rules ("
                "rule_key, revision, title, scenario, subject_scope, "
                "input_schema_json, expression_json, sources_json, actions_json, "
                "status, review_note, created_at, updated_at"
                ") VALUES ("
                ":rule_key, 1, :title, 'defer_exam', '{}', '{}', '{}', '[]', '{}', "
                "'archived', :review_note, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP"
                ")"
            ),
            {
                "rule_key": LEGACY_RULE_KEY,
                "title": "已删除规则（降级兜底）",
                "review_note": "由迁移 0012 降级自动生成，用于承接已删除规则的核对报告",
            },
        )
        placeholder_id = bind.execute(
            sa.text(
                "SELECT id FROM policy_rules WHERE rule_key = :rule_key "
                "ORDER BY id LIMIT 1"
            ),
            {"rule_key": LEGACY_RULE_KEY},
        ).scalar()
    bind.execute(
        sa.text(
            "UPDATE policy_evaluations SET rule_id = :rule_id "
            "WHERE rule_id IS NULL"
        ),
        {"rule_id": placeholder_id},
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_evaluations", recreate="always") as batch_op:
            batch_op.drop_constraint(FK_NAME, type_="foreignkey")
            batch_op.alter_column(
                "rule_id",
                existing_type=ID_TYPE,
                nullable=True,
            )
            batch_op.create_foreign_key(
                FK_NAME,
                "policy_rules",
                ["rule_id"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        op.drop_constraint(FK_NAME, "policy_evaluations", type_="foreignkey")
        op.alter_column(
            "policy_evaluations",
            "rule_id",
            existing_type=ID_TYPE,
            nullable=True,
        )
        op.create_foreign_key(
            FK_NAME,
            "policy_evaluations",
            "policy_rules",
            ["rule_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    _backfill_orphan_evaluations(bind)
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_evaluations", recreate="always") as batch_op:
            batch_op.drop_constraint(FK_NAME, type_="foreignkey")
            batch_op.alter_column(
                "rule_id",
                existing_type=ID_TYPE,
                nullable=False,
            )
            batch_op.create_foreign_key(
                FK_NAME,
                "policy_rules",
                ["rule_id"],
                ["id"],
                ondelete="RESTRICT",
            )
    else:
        op.drop_constraint(FK_NAME, "policy_evaluations", type_="foreignkey")
        op.alter_column(
            "policy_evaluations",
            "rule_id",
            existing_type=ID_TYPE,
            nullable=False,
        )
        op.create_foreign_key(
            FK_NAME,
            "policy_evaluations",
            "policy_rules",
            ["rule_id"],
            ["id"],
            ondelete="RESTRICT",
        )
