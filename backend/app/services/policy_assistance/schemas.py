"""政策条件辅助核对规则与评估输出强类型定义。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DISCLAIMER_TEXT = "仅作公开政策辅助核对，不代表学校最终审批"
SELF_MANAGED_LABEL = "学生自主管理"

SCENARIOS = (
    "defer_exam",
    "makeup_exam",
    "scholarship",
    "work_study",
    "discipline_appeal",
    "study_suspension",
    "resume_study",
    "major_transfer",
)
RuleScenarioLiteral = Literal[
    "defer_exam",
    "makeup_exam",
    "scholarship",
    "work_study",
    "discipline_appeal",
    "study_suspension",
    "resume_study",
    "major_transfer",
]
RULE_STATUSES = ("draft", "active", "archived", "needs_review")
EVALUATION_OVERALL_STATUSES = ("satisfied", "unsatisfied", "incomplete", "needs_review")
ITEM_STATUSES = ("satisfied", "unsatisfied", "missing", "needs_review", "not_applicable")
TASK_STATUSES = (
    "planned",
    "preparing",
    "submitted_by_student",
    "waiting_result",
    "completed",
    "cancelled",
)
TASK_ITEM_TYPES = ("material", "step", "verify")

ALLOWED_LEAF_OPS = ("eq", "in", "gte", "lte", "manual_review", "credit_floor_met")
ALLOWED_LOGIC_OPS = ("all", "any", "not")


class FieldOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str | int | float | bool
    label: str


class VisibilityPredicate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    op: Literal["eq", "in", "neq"] = "eq"
    value: Any


class InputFieldSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    type: Literal["boolean", "select", "number", "integer", "date", "text"]
    required: bool = True
    options: list[FieldOption] = Field(default_factory=list)
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    help_text: str | None = None
    default_from_user: Literal["grade", "student_type"] | None = None
    visible_when: list[VisibilityPredicate] = Field(default_factory=list)


class RuleInputSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: list[InputFieldSpec] = Field(default_factory=list)


class SourceBindHint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_number: str | None = None
    title: str | None = None
    clause_number: str | None = None
    source_url_contains: str | None = None
    notice_type: str | None = None


class RuleSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_key: str
    kind: Literal["policy", "notice"]
    document_id: int | None = None
    notice_id: int | None = None
    title: str
    doc_number: str | None = None
    clause_number: str | None = None
    excerpt: str
    source_url: str | None = None
    content_hash: str | None = None
    source_label: str | None = None
    bind_hint: SourceBindHint | None = None


class ConditionNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal[
        "all",
        "any",
        "not",
        "eq",
        "in",
        "gte",
        "lte",
        "manual_review",
        "credit_floor_met",
    ]
    condition_key: str | None = None
    label: str | None = None
    field: str | None = None
    value: Any = None
    params: dict[str, str] = Field(default_factory=dict)
    children: list[ConditionNode] = Field(default_factory=list)
    child: ConditionNode | None = None
    when: list[VisibilityPredicate] = Field(default_factory=list)
    source_keys: list[str] = Field(default_factory=list)
    conflict_source_keys: list[str] = Field(default_factory=list)
    explanations: dict[str, str] = Field(default_factory=dict)
    record_item: bool | None = None
    sort_order: int = 0


ConditionNode.model_rebuild()


class ActionItemTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_key: str
    item_type: Literal["material", "step", "verify"]
    label: str
    required: bool = True
    source_keys: list[str] = Field(default_factory=list)
    sort_order: int = 0


class AdvisoryNoteSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note_key: str
    title: str
    content: str
    source_keys: list[str] = Field(default_factory=list)


class ActionBranchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_key: str
    when_overall: list[str] = Field(default_factory=list)
    when_inputs: list[VisibilityPredicate] = Field(default_factory=list)
    when_conditions: dict[str, str] = Field(default_factory=dict)
    summary: str | None = None
    items: list[ActionItemTemplate] = Field(default_factory=list)
    advisory_notes: list[AdvisoryNoteSpec] = Field(default_factory=list)


class RuleActionsSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_process_name: str | None = None
    keywords: list[str] = Field(default_factory=list)
    summary_templates: dict[str, str] = Field(default_factory=dict)
    branches: list[ActionBranchSpec] = Field(default_factory=list)
    advisory_notes: list[AdvisoryNoteSpec] = Field(default_factory=list)


class EvaluatedConditionItem(BaseModel):
    condition_key: str
    label: str
    status: Literal[
        "satisfied",
        "unsatisfied",
        "missing",
        "needs_review",
        "not_applicable",
    ]
    actual_value: Any = None
    expected_value: Any = None
    source_keys: list[str] = Field(default_factory=list)
    explanation: str = ""
    sort_order: int = 0


class ConflictDetail(BaseModel):
    condition_key: str
    label: str
    summary: str
    sources: list[RuleSourceSpec] = Field(default_factory=list)


class AdvisoryNoteOut(BaseModel):
    note_key: str
    title: str
    content: str
    source_keys: list[str] = Field(default_factory=list)


class RecommendedActionItem(BaseModel):
    item_key: str
    item_type: Literal["material", "step", "verify"]
    label: str
    required: bool = True
    source_keys: list[str] = Field(default_factory=list)
    sort_order: int = 0


class EngineEvaluationOutput(BaseModel):
    overall_status: Literal["satisfied", "unsatisfied", "incomplete", "needs_review"]
    is_draft: bool = False
    result_summary: str
    items: list[EvaluatedConditionItem] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    conflicts: list[ConflictDetail] = Field(default_factory=list)
    advisory_notes: list[AdvisoryNoteOut] = Field(default_factory=list)
    recommended_items: list[RecommendedActionItem] = Field(default_factory=list)
    normalized_input: dict[str, Any] = Field(default_factory=dict)
