"""同步问答、SSE 与会话历史 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.grade import normalize_and_validate_grade

QaMode = Literal["G0", "G1", "G2", "G3"]
QaRecordStatus = Literal["streaming", "completed", "aborted", "failed"]
RequestQaMode = Literal["AUTO", "G0", "G1", "G2", "G3"]
AblationMode = Literal["A1", "A2", "A3"]
SourceType = Literal["正式政策", "时效通知", "办事指南", "校历", "官网实时检索"]


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: int | None = Field(default=None, gt=0)
    mode: RequestQaMode = "AUTO"
    grade: str | None = Field(default=None)
    student_type: str | None = Field(default=None, max_length=20)
    # 区分提问框主动选择的学生类别与账号默认资料；仅显式选择覆盖问题中的群体词。
    student_type_explicit: bool = False
    clarification_asked: bool = False
    ablation: AblationMode | None = Field(
        default=None,
        description="A1/A2/A3 消融配置；设置后按对应基础模式执行并忽略 mode。",
    )

    @field_validator("grade", mode="before")
    @classmethod
    def validate_grade(cls, value: object) -> str | None:
        return normalize_and_validate_grade(value)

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
    original_index: int | None = None
    source_type: SourceType
    doc_title: str
    doc_number: str | None = None
    clause_number: str | None = None
    status: str
    source_url: str | None = None
    fetched_at: str | None = None
    excerpt: str
    # 供前端在引用重编号后按证据身份重映射选中的高亮引用。
    doc_id: int | None = None
    chunk_id: int | None = None
    notice_id: int | None = None
    notice_chunk_id: int | None = None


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
    status: QaRecordStatus = "completed"
    error_message: str | None = None
    citations: list[Citation]
    trace: dict[str, Any]
    has_version_conflict: bool
    is_abstained: bool
    latency_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    created_at: datetime
    user_feedback: Literal["helpful", "unhelpful"] | None = None


class QaRecordCancelResponse(BaseModel):
    record_id: int
    session_id: int
    status: QaRecordStatus


class QaSessionDetailResponse(BaseModel):
    session: QaSessionSummary
    records: list[QaRecordItem]
