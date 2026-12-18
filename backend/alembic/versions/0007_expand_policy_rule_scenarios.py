"""扩展核对规则场景白名单至 8 个业务场景。

Revision ID: 0007_expand_rule_scenarios
Revises: 0006_policy_assistance
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_expand_rule_scenarios"
down_revision: str | None = "0006_policy_assistance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_SCENARIO_CHECK = "scenario IN ('defer_exam', 'makeup_exam', 'scholarship')"
NEW_SCENARIO_CHECK = (
    "scenario IN ('defer_exam', 'makeup_exam', 'scholarship', "
    "'work_study', 'discipline_appeal', 'study_suspension', "
    "'resume_study', 'major_transfer')"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_rules", recreate="always") as batch_op:
            batch_op.drop_constraint(op.f("ck_policy_rules_scenario"), type_="check")
            batch_op.create_check_constraint(
                op.f("ck_policy_rules_scenario"),
                NEW_SCENARIO_CHECK,
            )
    else:
        op.drop_constraint(
            op.f("ck_policy_rules_scenario"),
            "policy_rules",
            type_="check",
        )
        op.create_check_constraint(
            op.f("ck_policy_rules_scenario"),
            "policy_rules",
            NEW_SCENARIO_CHECK,
        )


def downgrade() -> None:
    bind = op.get_bind()
    op.execute(
        sa.text(
            "DELETE FROM policy_rules WHERE scenario NOT IN "
            "('defer_exam', 'makeup_exam', 'scholarship')"
        )
    )
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("policy_rules", recreate="always") as batch_op:
            batch_op.drop_constraint(op.f("ck_policy_rules_scenario"), type_="check")
            batch_op.create_check_constraint(
                op.f("ck_policy_rules_scenario"),
                OLD_SCENARIO_CHECK,
            )
    else:
        op.drop_constraint(
            op.f("ck_policy_rules_scenario"),
            "policy_rules",
            type_="check",
        )
        op.create_check_constraint(
            op.f("ck_policy_rules_scenario"),
            "policy_rules",
            OLD_SCENARIO_CHECK,
        )
