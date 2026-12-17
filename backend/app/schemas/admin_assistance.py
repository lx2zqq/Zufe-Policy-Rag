"""管理端政策条件辅助核对规则接口 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.assistance import AssistancePreviewResponse


class AdminRuleItem(BaseModel):
    id: int
    rule_key: str
    revision: int
    title: str
    scenario: Literal["defer_exam", "makeup_exam", "scholarship"]
    subject_scope: dict[str, Any] = Field(default_factory=dict)
    input_schema_json: dict[str, Any] = Field(default_factory=dict)
    expression_json: dict[str, Any] = Field(default_factory=dict)
    sources_json: list[dict[str, Any]] = Field(default_factory=list)
    actions_json: dict[str, Any] = Field(default_factory=dict)
    process_id: int | None = None
    status: Literal["draft", "active", "archived", "needs_review"]
    review_note: str | None = None
    source_check_ok: bool = True
    source_check_reasons: list[str] = Field(default_factory=list)
    created_by: int | None = None
    updated_by: int | None = None
    created_at: datetime
    updated_at: datetime


class AdminRuleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_rule_id: int | None = Field(default=None, ge=1)
    rule_key: str | None = Field(default=None, min_length=1, max_length=100)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    scenario: Literal["defer_exam", "makeup_exam", "scholarship"] | None = None
    subject_scope: dict[str, Any] | None = None
    input_schema_json: dict[str, Any] | None = None
    expression_json: dict[str, Any] | None = None
    sources_json: list[dict[str, Any]] | None = None
    actions_json: dict[str, Any] | None = None
    process_id: int | None = Field(default=None, ge=1)


class AdminRuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    scenario: Literal["defer_exam", "makeup_exam", "scholarship"] | None = None
    subject_scope: dict[str, Any] | None = None
    input_schema_json: dict[str, Any] | None = None
    expression_json: dict[str, Any] | None = None
    sources_json: list[dict[str, Any]] | None = None
    actions_json: dict[str, Any] | None = None
    process_id: int | None = Field(default=None, ge=1)
    review_note: str | None = None


class AdminRuleValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_inputs: dict[str, Any] | None = None


class AdminRuleValidateResponse(BaseModel):
    rule_id: int
    definition_ok: bool
    definition_errors: list[str] = Field(default_factory=list)
    sources_ok: bool
    source_reasons: list[str] = Field(default_factory=list)
    source_details: list[dict[str, Any]] = Field(default_factory=list)
    sample_preview: AssistancePreviewResponse | None = None


class AdminSourceRecheckFlaggedItem(BaseModel):
    rule_id: int
    rule_key: str
    revision: int
    title: str
    reasons: list[str] = Field(default_factory=list)


class AdminSourceRecheckResponse(BaseModel):
    checked_count: int
    ok_count: int
    flagged_count: int
    flagged_rules: list[AdminSourceRecheckFlaggedItem] = Field(default_factory=list)
