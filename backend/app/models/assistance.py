"""政策条件辅助核对与个人办理事项 ORM 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    ID_TYPE,
    JSON_TYPE,
    Base,
    CreatedAtMixin,
    TimestampMixin,
)


class PolicyRule(Base, TimestampMixin):
    __tablename__ = "policy_rules"
    __table_args__ = (
        UniqueConstraint("rule_key", "revision", name="uq_policy_rules_key_revision"),
        CheckConstraint(
            "scenario IN ('defer_exam', 'makeup_exam', 'scholarship', "
            "'work_study', 'discipline_appeal', 'study_suspension', "
            "'resume_study', 'major_transfer')",
            name="scenario",
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived', 'needs_review')",
            name="status",
        ),
        CheckConstraint("revision >= 1", name="revision_positive"),
        Index("ix_policy_rules_scenario_status", "scenario", "status"),
        Index(
            "uq_policy_rules_active_key",
            "rule_key",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    rule_key: Mapped[str] = mapped_column(String(100), nullable=False)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    scenario: Mapped[str] = mapped_column(String(50), nullable=False)
    subject_scope: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    input_schema_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    expression_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    sources_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    actions_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    process_id: Mapped[int | None] = mapped_column(
        ID_TYPE,
        ForeignKey("process_checklists.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="draft", server_default="draft"
    )
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class PolicyEvaluation(Base, CreatedAtMixin):
    __tablename__ = "policy_evaluations"
    __table_args__ = (
        CheckConstraint(
            "overall_status IN ('satisfied', 'unsatisfied', 'incomplete', 'needs_review')",
            name="overall_status",
        ),
        CheckConstraint(
            "is_draft OR overall_status <> 'incomplete'",
            name="draft_status_consistency",
        ),
        Index("ix_policy_evaluations_user_created", "user_id", "created_at"),
        Index("ix_policy_evaluations_user_draft", "user_id", "is_draft"),
        Index("ix_policy_evaluations_rule_id", "rule_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("policy_rules.id", ondelete="SET NULL"), nullable=True
    )
    qa_record_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("qa_records.id", ondelete="SET NULL"), nullable=True
    )
    input_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    overall_status: Mapped[str] = mapped_column(String(20), nullable=False)
    is_draft: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    result_summary: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    rule_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )


class PolicyEvaluationItem(Base):
    __tablename__ = "policy_evaluation_items"
    __table_args__ = (
        UniqueConstraint(
            "evaluation_id",
            "condition_key",
            name="uq_policy_evaluation_items_eval_cond",
        ),
        CheckConstraint(
            "status IN ('satisfied', 'unsatisfied', 'missing', 'needs_review', 'not_applicable')",
            name="status",
        ),
        Index("ix_policy_evaluation_items_eval_sort", "evaluation_id", "sort_order"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    evaluation_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_evaluations.id", ondelete="CASCADE"), nullable=False
    )
    condition_key: Mapped[str] = mapped_column(String(100), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    actual_value_json: Mapped[Any] = mapped_column(JSON_TYPE, nullable=True)
    expected_value_json: Mapped[Any] = mapped_column(JSON_TYPE, nullable=True)
    source_keys_json: Mapped[list[str]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    explanation: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )


class PersonalTask(Base, TimestampMixin):
    __tablename__ = "personal_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'preparing', 'submitted_by_student', "
            "'waiting_result', 'completed', 'cancelled')",
            name="status",
        ),
        Index("ix_personal_tasks_user_status", "user_id", "status"),
        Index(
            "uq_personal_tasks_user_evaluation",
            "user_id",
            "source_evaluation_id",
            unique=True,
            postgresql_where=text("source_evaluation_id IS NOT NULL"),
            sqlite_where=text("source_evaluation_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    process_name: Mapped[str] = mapped_column(String(200), nullable=False)
    scenario: Mapped[str | None] = mapped_column(String(50), nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="planned", server_default="planned"
    )
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_evaluation_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("policy_evaluations.id", ondelete="SET NULL"), nullable=True
    )
    source_process_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("process_checklists.id", ondelete="SET NULL"), nullable=True
    )
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )


class PersonalTaskItem(Base):
    __tablename__ = "personal_task_items"
    __table_args__ = (
        UniqueConstraint("task_id", "item_key", name="uq_personal_task_items_task_key"),
        CheckConstraint(
            "item_type IN ('material', 'step', 'verify')",
            name="item_type",
        ),
        CheckConstraint("status IN ('pending', 'done')", name="status"),
        Index("ix_personal_task_items_task_sort", "task_id", "sort_order"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("personal_tasks.id", ondelete="CASCADE"), nullable=False
    )
    item_key: Mapped[str] = mapped_column(String(100), nullable=False)
    item_type: Mapped[str] = mapped_column(String(20), nullable=False)
    label: Mapped[str] = mapped_column(String(500), nullable=False)
    required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    source_keys_json: Mapped[list[str]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
