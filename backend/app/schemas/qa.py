"""同步问答、SSE 与会话历史 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

QaMode = Literal["G0", "G1", "G2", "G3"]
RequestQaMode = Literal["AUTO", "G0", "G1", "G2", "G3"]
AblationMode = Literal["A1", "A2", "A3"]
SourceType = Literal["正式政策", "时效通知", "办事指南", "校历"]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: int | None = Field(default=None, gt=0)
    mode: RequestQaMode = "AUTO"
    grade: str | None = Field(default=None, pattern=r"^\d{4}$")
    student_type: str | None = Field(default=None, max_length=20)
    clarification_asked: bool = False
    ablation: AblationMode | None = Field(
        default=None,
        description="A1/A2/A3 消融配置；设置后按对应基础模式执行并忽略 mode。",
    )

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


class Clarification(BaseModel):
    missing_slot: Literal["grade", "student_type", "topic"]
    question: str
    options: list[str] = Field(default_factory=list)


class AskResponse(BaseModel):
    question: str
    answer: str
    mode: QaMode
    session_id: int | None = None
    record_id: int | None = None
    citations: list[Citation]
    has_version_conflict: bool
    is_abstained: bool
    degraded: bool
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    warnings: list[str] = Field(default_factory=list)
    clarification: Clarification | None = None
    trace: dict[str, Any]


class QaSessionSummary(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    record_count: int


class QaSessionListResponse(BaseModel):
    items: list[QaSessionSummary]
    total: int


class QaRecordItem(BaseModel):
    id: int
    question: str
    answer: str
    mode: QaMode
    citations: list[Citation]
    trace: dict[str, Any]
    has_version_conflict: bool
    is_abstained: bool
    latency_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    created_at: datetime
    user_feedback: Literal["helpful", "unhelpful"] | None = None


class QaSessionDetailResponse(BaseModel):
    session: QaSessionSummary
    records: list[QaRecordItem]
