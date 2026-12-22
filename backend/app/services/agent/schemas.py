"""Agent Planner 决策与 6 个工具的严格参数模型。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

STRICT_CONFIG = ConfigDict(
    extra="forbid",
    strict=True,
    str_strip_whitespace=True,
)


class ToolArgs(BaseModel):
    model_config = STRICT_CONFIG


class SearchPolicyArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=500)
    doc_id: int | None = Field(default=None, ge=1)
    grade: str | None = Field(default=None, pattern=r"^\d{4}$")
    student_type: str | None = Field(default=None, max_length=20)
    include_repealed: bool = False
    top_k: int = Field(default=10, ge=1, le=20)


class GetPolicyClausesArgs(ToolArgs):
    doc_id: int | None = Field(default=None, ge=1)
    doc_number: str | None = Field(default=None, max_length=100)
    clause_numbers: list[str] = Field(min_length=1, max_length=20)
    context_window: int = Field(default=1, ge=0, le=3)

    @field_validator("clause_numbers")
    @classmethod
    def normalize_clauses(cls, value: list[str]) -> list[str]:
        normalized = [re.sub(r"\s+", "", item) for item in value if item.strip()]
        if not normalized:
            raise ValueError("clause_numbers 不能为空")
        return normalized

    @model_validator(mode="after")
    def require_document_reference(self) -> GetPolicyClausesArgs:
        if self.doc_id is None and not self.doc_number:
            raise ValueError("doc_id 与 doc_number 至少填写一个")
        return self


class ComparePolicyVersionsArgs(ToolArgs):
    topic_or_doc_number: str = Field(min_length=1, max_length=200)
    old_doc_id: int | None = Field(default=None, ge=1)
    new_doc_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def require_pair_together(self) -> ComparePolicyVersionsArgs:
        if (self.old_doc_id is None) != (self.new_doc_id is None):
            raise ValueError("old_doc_id 与 new_doc_id 必须同时提供或同时省略")
        if self.old_doc_id is not None and self.old_doc_id == self.new_doc_id:
            raise ValueError("新旧版本不能是同一文档")
        return self


class SearchNoticesArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=500)
    notice_type: Literal["notice", "guide", "calendar"] | None = None
    only_active: bool = True
    top_k: int = Field(default=5, ge=1, le=20)


class SearchOfficialWebArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=500)


class GetProcessChecklistArgs(ToolArgs):
    process_name: str = Field(min_length=1, max_length=200)


class AskClarificationArgs(ToolArgs):
    missing_slot: Literal["grade", "student_type", "topic"]
    question_to_user: str = Field(min_length=2, max_length=300)
    options: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("options")
    @classmethod
    def normalize_options(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()][:6]


class PlannerDecision(BaseModel):
    """Planner 每步严格 JSON。"""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    thought: str = Field(min_length=1, max_length=1200)
    action: Literal["tool", "final"]
    tool_name: str | None = Field(default=None, max_length=80)
    tool_args: dict[str, Any] = Field(default_factory=dict)
    evidence_sufficient: bool = True

    @model_validator(mode="after")
    def validate_action(self) -> PlannerDecision:
        if self.action == "tool" and not self.tool_name:
            raise ValueError("action=tool 时必须提供 tool_name")
        if self.action == "final" and self.tool_name:
            raise ValueError("action=final 时不得提供 tool_name")
        return self
