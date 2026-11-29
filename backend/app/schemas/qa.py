"""同步问答接口 Schema。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

QaMode = Literal["G0", "G1", "G2"]
SourceType = Literal["正式政策", "时效通知", "办事指南", "校历"]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: int | None = Field(default=None, gt=0)
    mode: QaMode = "G2"
    grade: str | None = Field(default=None, pattern=r"^\d{4}$")
    student_type: str | None = Field(default=None, max_length=20)

    @field_validator("question")
    @classmethod
    def normalize_question(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("问题不能为空")
        return normalized

    @field_validator("student_type")
    @classmethod
    def normalize_student_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class Citation(BaseModel):
    index: int = Field(ge=1)
    source_type: SourceType
    doc_title: str
    doc_number: str | None = None
    clause_number: str | None = None
    status: str
    source_url: str | None = None
    fetched_at: str | None = None
    excerpt: str


class AskResponse(BaseModel):
    question: str
    answer: str
    mode: QaMode
    session_id: int
    record_id: int
    citations: list[Citation]
    has_version_conflict: bool
    is_abstained: bool
    degraded: bool
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    warnings: list[str] = Field(default_factory=list)
    trace: dict[str, Any]
