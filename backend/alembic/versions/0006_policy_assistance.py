"""新增政策条件辅助核对与个人办理事项表。

Revision ID: 0006_policy_assistance
Revises: 0005_unify_source_portals
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_policy_assistance"
down_revision: str | None = "0005_unify_source_portals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ID_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
JSON_TYPE = postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "policy_rules",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("rule_key", sa.String(length=100), nullable=False),
        sa.Column(
            "revision",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("scenario", sa.String(length=50), nullable=False),
        sa.Column(
            "subject_scope",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "input_schema_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "expression_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "sources_json",
            JSON_TYPE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "actions_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("process_id", ID_TYPE, nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'draft'"),
            nullable=False,
        ),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("created_by", ID_TYPE, nullable=True),
        sa.Column("updated_by", ID_TYPE, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "scenario IN ('defer_exam', 'makeup_exam', 'scholarship')",
            name=op.f("ck_policy_rules_scenario"),
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'archived', 'needs_review')",
            name=op.f("ck_policy_rules_status"),
        ),
        sa.CheckConstraint(
            "revision >= 1",
            name=op.f("ck_policy_rules_revision_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["process_id"],
            ["process_checklists.id"],
            name=op.f("fk_policy_rules_process_id_process_checklists"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_policy_rules_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_policy_rules_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_policy_rules")),
        sa.UniqueConstraint(
            "rule_key",
            "revision",
            name="uq_policy_rules_key_revision",
        ),
    )
    op.create_index(
        "ix_policy_rules_scenario_status",
        "policy_rules",
        ["scenario", "status"],
        unique=False,
    )
    op.create_index(
        "uq_policy_rules_active_key",
        "policy_rules",
        ["rule_key"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "policy_evaluations",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("user_id", ID_TYPE, nullable=False),
        sa.Column("rule_id", ID_TYPE, nullable=False),
        sa.Column("qa_record_id", ID_TYPE, nullable=True),
        sa.Column(
            "input_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("overall_status", sa.String(length=20), nullable=False),
        sa.Column(
            "result_summary",
            sa.Text(),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "rule_snapshot_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "overall_status IN ('satisfied', 'unsatisfied', 'incomplete', 'needs_review')",
            name=op.f("ck_policy_evaluations_overall_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_policy_evaluations_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["policy_rules.id"],
            name=op.f("fk_policy_evaluations_rule_id_policy_rules"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["qa_record_id"],
            ["qa_records.id"],
            name=op.f("fk_policy_evaluations_qa_record_id_qa_records"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_policy_evaluations")),
    )
    op.create_index(
        "ix_policy_evaluations_user_created",
        "policy_evaluations",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_policy_evaluations_rule_id",
        "policy_evaluations",
        ["rule_id"],
        unique=False,
    )

    op.create_table(
        "policy_evaluation_items",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("evaluation_id", ID_TYPE, nullable=False),
        sa.Column("condition_key", sa.String(length=100), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("actual_value_json", JSON_TYPE, nullable=True),
        sa.Column("expected_value_json", JSON_TYPE, nullable=True),
        sa.Column(
            "source_keys_json",
            JSON_TYPE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "explanation",
            sa.Text(),
            server_default=sa.text("''"),
            nullable=False,
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('satisfied', 'unsatisfied', 'missing', 'needs_review', 'not_applicable')",
            name=op.f("ck_policy_evaluation_items_status"),
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["policy_evaluations.id"],
            name=op.f("fk_policy_evaluation_items_evaluation_id_policy_evaluations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_policy_evaluation_items")),
        sa.UniqueConstraint(
            "evaluation_id",
            "condition_key",
            name="uq_policy_evaluation_items_eval_cond",
        ),
    )
    op.create_index(
        "ix_policy_evaluation_items_eval_sort",
        "policy_evaluation_items",
        ["evaluation_id", "sort_order"],
        unique=False,
    )

    op.create_table(
        "personal_tasks",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("user_id", ID_TYPE, nullable=False),
        sa.Column("process_name", sa.String(length=200), nullable=False),
        sa.Column("scenario", sa.String(length=50), nullable=True),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default=sa.text("'planned'"),
            nullable=False,
        ),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_evaluation_id", ID_TYPE, nullable=True),
        sa.Column("source_process_id", ID_TYPE, nullable=True),
        sa.Column(
            "snapshot_json",
            JSON_TYPE,
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'preparing', 'submitted_by_student', "
            "'waiting_result', 'completed', 'cancelled')",
            name=op.f("ck_personal_tasks_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_personal_tasks_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_evaluation_id"],
            ["policy_evaluations.id"],
            name=op.f("fk_personal_tasks_source_evaluation_id_policy_evaluations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_process_id"],
            ["process_checklists.id"],
            name=op.f("fk_personal_tasks_source_process_id_process_checklists"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_personal_tasks")),
    )
    op.create_index(
        "ix_personal_tasks_user_status",
        "personal_tasks",
        ["user_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_personal_tasks_user_evaluation",
        "personal_tasks",
        ["user_id", "source_evaluation_id"],
        unique=True,
        postgresql_where=sa.text("source_evaluation_id IS NOT NULL"),
        sqlite_where=sa.text("source_evaluation_id IS NOT NULL"),
    )

    op.create_table(
        "personal_task_items",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("task_id", ID_TYPE, nullable=False),
        sa.Column("item_key", sa.String(length=100), nullable=False),
        sa.Column("item_type", sa.String(length=20), nullable=False),
        sa.Column("label", sa.String(length=500), nullable=False),
        sa.Column(
            "required",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "source_keys_json",
            JSON_TYPE,
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column(
            "sort_order",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "item_type IN ('material', 'step', 'verify')",
            name=op.f("ck_personal_task_items_item_type"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'done')",
            name=op.f("ck_personal_task_items_status"),
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["personal_tasks.id"],
            name=op.f("fk_personal_task_items_task_id_personal_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_personal_task_items")),
        sa.UniqueConstraint(
            "task_id",
            "item_key",
            name="uq_personal_task_items_task_key",
        ),
    )
    op.create_index(
        "ix_personal_task_items_task_sort",
        "personal_task_items",
        ["task_id", "sort_order"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_personal_task_items_task_sort", table_name="personal_task_items")
    op.drop_table("personal_task_items")

    op.drop_index("uq_personal_tasks_user_evaluation", table_name="personal_tasks")
    op.drop_index("ix_personal_tasks_user_status", table_name="personal_tasks")
    op.drop_table("personal_tasks")

    op.drop_index(
        "ix_policy_evaluation_items_eval_sort",
        table_name="policy_evaluation_items",
    )
    op.drop_table("policy_evaluation_items")

    op.drop_index("ix_policy_evaluations_rule_id", table_name="policy_evaluations")
    op.drop_index("ix_policy_evaluations_user_created", table_name="policy_evaluations")
    op.drop_table("policy_evaluations")

    op.drop_index("uq_policy_rules_active_key", table_name="policy_rules")
    op.drop_index("ix_policy_rules_scenario_status", table_name="policy_rules")
    op.drop_table("policy_rules")
