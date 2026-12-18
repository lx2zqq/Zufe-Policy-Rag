"""学生端政策条件辅助核对与个人办理事项接口 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.policy_assistance.schemas import (
    DISCLAIMER_TEXT,
    SELF_MANAGED_LABEL,
    AdvisoryNoteOut,
    ConflictDetail,
    EvaluatedConditionItem,
    RecommendedActionItem,
    RuleInputSchema,
    RuleSourceSpec,
)


class ScenarioCatalogItem(BaseModel):
    rule_id: int
    rule_key: str
    revision: int
    title: str
    scenario: str
    subject_scope: dict[str, Any] = Field(default_factory=dict)
    process_id: int | None = None
    process_name: str | None = None
    keywords: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER_TEXT


class ScenarioSchemaResponse(BaseModel):
    rule_id: int
    rule_key: str
    revision: int
    title: str
    scenario: str
    subject_scope: dict[str, Any] = Field(default_factory=dict)
    process_id: int | None = None
    process_name: str | None = None
    input_schema: RuleInputSchema
    sources: list[RuleSourceSpec] = Field(default_factory=list)
    user_defaults: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = DISCLAIMER_TEXT


class AssistancePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_key: str = Field(min_length=1, max_length=100)
    inputs: dict[str, Any] = Field(default_factory=dict)


class AssistancePreviewResponse(BaseModel):
    rule_id: int
    rule_key: str
    revision: int
    title: str
    scenario: str
    overall_status: Literal["satisfied", "unsatisfied", "incomplete", "needs_review"]
    is_draft: bool = False
    result_summary: str
    items: list[EvaluatedConditionItem] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    conflicts: list[ConflictDetail] = Field(default_factory=list)
    advisory_notes: list[AdvisoryNoteOut] = Field(default_factory=list)
    recommended_items: list[RecommendedActionItem] = Field(default_factory=list)
    sources: list[RuleSourceSpec] = Field(default_factory=list)
    normalized_input: dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = DISCLAIMER_TEXT


class CreateEvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_key: str = Field(min_length=1, max_length=100)
    inputs: dict[str, Any] = Field(default_factory=dict)
    qa_record_id: int | None = Field(default=None, ge=1)


class EvaluationSummaryItem(BaseModel):
    id: int
    rule_id: int
    rule_key: str
    revision: int
    title: str
    scenario: str
    qa_record_id: int | None = None
    overall_status: Literal["satisfied", "unsatisfied", "incomplete", "needs_review"]
    is_draft: bool = False
    result_summary: str
    source_changed: bool = False
    source_change_reasons: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER_TEXT
    created_at: datetime


class EvaluationDetailResponse(BaseModel):
    id: int
    rule_id: int
    rule_key: str
    revision: int
    title: str
    scenario: str
    process_id: int | None = None
    qa_record_id: int | None = None
    input_json: dict[str, Any] = Field(default_factory=dict)
    overall_status: Literal["satisfied", "unsatisfied", "incomplete", "needs_review"]
    is_draft: bool = False
    result_summary: str
    items: list[EvaluatedConditionItem] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    conflicts: list[ConflictDetail] = Field(default_factory=list)
    advisory_notes: list[AdvisoryNoteOut] = Field(default_factory=list)
    recommended_items: list[RecommendedActionItem] = Field(default_factory=list)
    sources: list[RuleSourceSpec] = Field(default_factory=list)
    source_changed: bool = False
    source_change_reasons: list[str] = Field(default_factory=list)
    source_change_notice: str | None = None
    disclaimer: str = DISCLAIMER_TEXT
    created_at: datetime


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_evaluation_id: int | None = Field(default=None, ge=1)
    source_process_id: int | None = Field(default=None, ge=1)
    process_name: str | None = Field(default=None, max_length=200)
    due_at: datetime | None = None
    note: str | None = Field(default=None, max_length=1000)


class UpdateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: (
        Literal[
            "planned",
            "preparing",
            "submitted_by_student",
            "waiting_result",
            "completed",
            "cancelled",
        ]
        | None
    ) = None
    due_at: datetime | None = None


class UpdateTaskItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending", "done"]


class TaskProgress(BaseModel):
    total: int
    done: int
    required_total: int
    required_done: int


class PersonalTaskItemResponse(BaseModel):
    id: int
    item_key: str
    item_type: Literal["material", "step", "verify"]
    label: str
    required: bool
    status: Literal["pending", "done"]
    source_keys: list[str] = Field(default_factory=list)
    sort_order: int
    updated_at: datetime


class PersonalTaskResponse(BaseModel):
    id: int
    process_name: str
    scenario: str | None = None
    status: Literal[
        "planned",
        "preparing",
        "submitted_by_student",
        "waiting_result",
        "completed",
        "cancelled",
    ]
    due_at: datetime | None = None
    source_evaluation_id: int | None = None
    source_process_id: int | None = None
    snapshot: dict[str, Any] = Field(default_factory=dict)
    management_mode: str = SELF_MANAGED_LABEL
    progress: TaskProgress
    items: list[PersonalTaskItemResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
