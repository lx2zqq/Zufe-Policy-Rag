"""管理端 API Schema。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import MAX_PASSWORD_BYTES
from app.schemas.auth import UserPublic
from app.schemas.feedback import AdminStatus, IssueTag, Rating
from app.schemas.grade import normalize_and_validate_grade
from app.schemas.notices import (
    AttachmentInputLink,
    NoticeAttachmentInput,
    NoticeListItem,
    validate_notice_attachment_url,
)
from app.schemas.policies import (
    PolicyListItem,
    PolicyRelationLink,
    PolicyStatus,
    RelationType,
)
from app.services.ingestion.metadata_extractor import normalize_grade_token

SourcePortal = Literal["open", "zufe", "xsgl", "jwc"]
NoticeType = Literal["notice", "guide", "calendar"]


def _normalize_grade_list(
    value: list[str] | None,
    *,
    allow_empty: bool,
) -> list[str] | None:
    """统一年级边界写法；含 all 时收敛为全体，避免范围自相矛盾。"""

    if value is None:
        return None
    normalized: list[str] = []
    for item in value:
        stripped = str(item).strip()
        if not stripped:
            continue
        token = normalize_grade_token(stripped)
        if token not in normalized:
            normalized.append(token)
    if "all" in normalized:
        return ["all"]
    if not normalized:
        if allow_empty:
            return None
        raise ValueError("列表不能为空")
    return normalized


class PolicyUploadMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, max_length=500)
    doc_number: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=100)
    source_portal: SourcePortal = "open"
    source_url: str | None = Field(default=None, max_length=2000)
    attachment_url: str | None = Field(default=None, max_length=2000)
    issue_date: date | None = None
    effective_date: date | None = None
    status: PolicyStatus | None = None
    applicable_grades: list[str] | None = None
    applicable_student_types: list[str] | None = None

    @field_validator("applicable_grades")
    @classmethod
    def normalize_grades(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_grade_list(value, allow_empty=True)

    @field_validator("applicable_student_types")
    @classmethod
    def normalize_student_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = [item.strip() for item in value if item.strip()]
        return normalized or None


class PolicyChunkPreview(BaseModel):
    clause_number: str | None = None
    section_title: str | None = None
    content: str
    token_count: int
    chunk_index: int


class PolicyUploadResponse(BaseModel):
    document: PolicyListItem
    created: bool
    status: PolicyStatus
    review_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    chunk_count: int
    preview: list[PolicyChunkPreview]
    embedded_chunks: int = 0


class PolicyUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=500)
    doc_number: str | None = Field(default=None, max_length=100)
    category: str | None = Field(default=None, max_length=100)
    source_portal: SourcePortal | None = None
    source_url: str | None = Field(default=None, max_length=2000)
    attachment_url: str | None = Field(default=None, max_length=2000)
    issue_date: date | None = None
    effective_date: date | None = None
    status: PolicyStatus | None = None
    applicable_grades: list[str] | None = None
    applicable_student_types: list[str] | None = None

    @field_validator("title", mode="before")
    @classmethod
    def strip_title(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("doc_number", "category", "source_url", "attachment_url", mode="before")
    @classmethod
    def blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("applicable_grades")
    @classmethod
    def normalize_grades(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_grade_list(value, allow_empty=False)

    @field_validator("applicable_student_types")
    @classmethod
    def normalize_student_types(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        normalized = [item.strip() for item in value if item.strip()]
        if not normalized:
            raise ValueError("列表不能为空")
        return normalized

    @model_validator(mode="after")
    def require_change(self) -> PolicyUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        return self


class PolicyMutationResponse(BaseModel):
    document: PolicyListItem
    chunk_count: int
    message: str


class PolicyToNoticeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    notice_type: NoticeType = "notice"
    source_portal: SourcePortal | None = None
    source_url: str | None = Field(default=None, max_length=2000)
    is_pinned: bool = False
    keep_forever: bool = False

    @field_validator("source_url", mode="before")
    @classmethod
    def blank_url_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("http://", "https://")):
            raise ValueError("source_url 必须以 http:// 或 https:// 开头")
        return value


class NoticeToPolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_portal: SourcePortal | None = None
    category: str | None = Field(default=None, max_length=100)
    status: PolicyStatus | None = None
    applicable_grades: list[str] | None = None

    @field_validator("category", mode="before")
    @classmethod
    def blank_category_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("applicable_grades")
    @classmethod
    def normalize_grades(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_grade_list(value, allow_empty=True)


class ContentConversionResponse(BaseModel):
    source_kind: Literal["policy", "notice"]
    target_kind: Literal["notice", "policy"]
    notice: NoticeListItem | None = None
    document: PolicyListItem | None = None
    chunk_count: int
    source_portal: str
    migrated_checklists: list[int] = Field(default_factory=list)
    message: str
    warnings: list[str] = Field(default_factory=list)


class PolicyRechunkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: int | None = Field(default=None, gt=0)


class PolicyRechunkResponse(BaseModel):
    policy_ids: list[int] = Field(default_factory=list)
    chunk_count: int = 0
    embedded_chunks: int = 0
    message: str
    warnings: list[str] = Field(default_factory=list)


class PolicyRelationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    new_doc_id: int = Field(gt=0)
    old_doc_id: int = Field(gt=0)
    relation_type: RelationType
    evidence_clause: str | None = Field(default=None, max_length=5000)

    @model_validator(mode="after")
    def validate_relation(self) -> PolicyRelationRequest:
        if self.new_doc_id == self.old_doc_id:
            raise ValueError("新旧文档不能相同")
        return self


class PolicyRelationResponse(BaseModel):
    relation: PolicyRelationLink
    old_status: str
    new_status: str
    message: str


class PolicyRelationAdminItem(BaseModel):
    id: int
    relation_type: RelationType
    evidence_clause: str | None = None
    new_doc_id: int
    new_title: str
    new_doc_number: str | None = None
    new_status: PolicyStatus
    new_issue_date: date | None = None
    old_doc_id: int
    old_title: str
    old_doc_number: str | None = None
    old_status: PolicyStatus
    old_issue_date: date | None = None
    created_at: datetime


class PolicyRelationListResponse(BaseModel):
    items: list[PolicyRelationAdminItem]
    total: int
    page: int = 1
    page_size: int = 20
    pages: int = 0


class IndexRebuildRequest(BaseModel):
    batch_size: int = Field(default=16, ge=1, le=64)
    force: bool = False


class IndexRebuildResponse(BaseModel):
    embedded_policy_chunks: int
    embedded_notices: int
    skipped_empty: int
    failed: int
    prompt_tokens: int
    elapsed_seconds: float
    bm25: dict[str, Any]
    errors: list[str] = Field(default_factory=list)


class NoticeRefreshRequest(BaseModel):
    mode: Literal["smoke", "full"] = "smoke"


class NoticeRefreshResponse(BaseModel):
    mode: Literal["smoke", "full"]
    notices_new: int
    notices_updated: int
    notices_skipped: int
    notices_failed: int
    total_notices: int
    elapsed_seconds: float
    bm25: dict[str, Any]
    log_tail: str | None = None


class NoticeSyncRequest(BaseModel):
    mode: Literal["incremental", "full_semester"] = "incremental"
    since_days: int = Field(default=2, ge=1, le=90)
    since_date: date | None = None


class NoticeSyncChangeItem(BaseModel):
    id: int
    title: str
    source_portal: SourcePortal
    notice_type: NoticeType
    publish_date: date | None = None
    is_expired: bool
    source_url: str


class NoticeSyncRunItem(BaseModel):
    ran_at: datetime
    trigger: Literal["scheduled", "startup", "manual"]
    mode: str
    added_count: int = 0
    updated_count: int = 0
    image_updated_count: int = 0
    elapsed_seconds: float = 0.0
    status: Literal["success", "failed"]
    error: str | None = None
    added_items: list[NoticeSyncChangeItem] = Field(default_factory=list)
    updated_items: list[NoticeSyncChangeItem] = Field(default_factory=list)


class NoticeSyncStatusResponse(BaseModel):
    last_sync_at: datetime | None = None
    last_success_date: date | None = None
    last_auth_success_date: date | None = None
    added_count: int = 0
    updated_count: int = 0
    auth_expired: bool = False
    auth_message: str | None = None
    last_error: str | None = None
    last_mode: str | None = None
    last_elapsed_seconds: float = 0.0
    sync_hour: int = 2
    next_scheduled_at: datetime | None = None
    last_trigger: str | None = None
    last_scheduled_at: datetime | None = None
    last_scheduled_status: Literal["success", "failed"] | None = None
    last_scheduled_error: str | None = None
    enabled_portals: list[Literal["jwc", "xsgl"]] = Field(default_factory=lambda: ["jwc"])
    recent_runs: list[NoticeSyncRunItem] = Field(default_factory=list)
    running: bool = False
    auth_state_exists: bool = False
    semester_start_date: date | None = None
    current_academic_year: str | None = None
    sync_enabled: bool = True
    message: str | None = None
    warnings: list[str] = Field(default_factory=list)


class NoticeSyncSourcesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_portals: list[Literal["jwc", "xsgl"]]


class NoticeAuthSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cookie_header: str | None = Field(default=None, max_length=20000)
    storage_state: dict[str, Any] | str | None = None

    @field_validator("cookie_header", mode="before")
    @classmethod
    def blank_cookie_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("storage_state")
    @classmethod
    def limit_storage_state(cls, value: dict[str, Any] | str | None) -> Any:
        if isinstance(value, str) and len(value) > 1_000_000:
            raise ValueError("storage_state 内容过大")
        return value

    @model_validator(mode="after")
    def require_single_source(self) -> NoticeAuthSessionRequest:
        if (self.cookie_header is None) == (self.storage_state is None):
            raise ValueError("必须且只能提供 cookie_header 或 storage_state")
        return self


class NoticeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=500)
    notice_type: Literal["notice", "calendar"] = "notice"
    source_portal: Literal["jwc", "xsgl"] = "jwc"
    source_url: str = Field(min_length=1, max_length=2000)
    publish_date: date | None = None
    content: str | None = None
    attachment_links: list[AttachmentInputLink] = Field(default_factory=list)
    is_expired: bool = False
    is_pinned: bool = False
    keep_forever: bool = False

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("source_url 必须以 http:// 或 https:// 开头")
        return value

    @field_validator("attachment_links")
    @classmethod
    def validate_attachment_links(
        cls,
        value: list[AttachmentInputLink],
    ) -> list[AttachmentInputLink]:
        normalized: list[AttachmentInputLink] = []
        for link in value:
            if isinstance(link, NoticeAttachmentInput):
                normalized.append(link)
            else:
                normalized.append(validate_notice_attachment_url(link))
        return normalized


class NoticeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=1, max_length=500)
    notice_type: NoticeType | None = None
    source_portal: SourcePortal | None = None
    source_url: str | None = Field(default=None, min_length=1, max_length=2000)
    publish_date: date | None = None
    content: str | None = None
    attachment_links: list[AttachmentInputLink] | None = None
    is_expired: bool | None = None
    is_pinned: bool | None = None
    keep_forever: bool | None = None

    @field_validator("source_url")
    @classmethod
    def validate_source_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("source_url 必须以 http:// 或 https:// 开头")
        return value

    @field_validator("attachment_links")
    @classmethod
    def validate_attachment_links(
        cls,
        value: list[AttachmentInputLink] | None,
    ) -> list[AttachmentInputLink] | None:
        if value is None:
            return None
        normalized: list[AttachmentInputLink] = []
        for link in value:
            if isinstance(link, NoticeAttachmentInput):
                normalized.append(link)
            else:
                normalized.append(validate_notice_attachment_url(link))
        return normalized

    @model_validator(mode="after")
    def require_change(self) -> NoticeUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        return self


class NoticeUpdateResponse(BaseModel):
    notice: NoticeListItem
    embedding_cleared: bool
    message: str
    warnings: list[str] = Field(default_factory=list)


class NoticeImageParseResponse(BaseModel):
    notice: NoticeListItem
    updated: bool
    message: str
    warnings: list[str] = Field(default_factory=list)


class NoticeSemesterRolloverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dry_run: bool = True
    current_semester_start: date | None = None
    archive_before: date | None = None
    academic_year: str | None = None
    archive_only: bool = False
    delete_past: bool = False
    only_current_semester: bool = False

    @model_validator(mode="after")
    def normalize_archive_boundary(self) -> NoticeSemesterRolloverRequest:
        if self.only_current_semester:
            self.archive_before = None
        return self


class NoticeSemesterRolloverResponse(BaseModel):
    dry_run: bool
    current_semester_start: date
    archive_before: date | None = None
    target_academic_year: str | None = None
    delete_past: bool = False
    archive_count: int = 0
    delete_count: int = 0
    deleted_chunk_count: int = 0
    skipped_pinned_count: int = 0
    skipped_referenced_count: int = 0
    protected_count: int = 0
    archived_titles: list[str] = Field(default_factory=list)
    deleted_titles: list[str] = Field(default_factory=list)
    referenced_titles: list[str] = Field(default_factory=list)
    pinned_titles: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    bm25: dict[str, Any] | None = None
    message: str | None = None


class ProcessChecklistCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    process_name: str = Field(min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    steps: list[str] | None = None
    steps_mode: Literal["ordered", "category"] | None = None
    materials: str | None = None
    location: str | None = None
    deadline: str | None = None
    basis_clauses: str | None = None
    source_doc_ids: list[int] = Field(default_factory=list)
    source_notice_ids: list[int] = Field(default_factory=list)


class ProcessChecklistUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    process_name: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=100)
    steps: list[str] | None = None
    steps_mode: Literal["ordered", "category"] | None = None
    materials: str | None = None
    location: str | None = None
    deadline: str | None = None
    basis_clauses: str | None = None
    source_doc_ids: list[int] | None = None
    source_notice_ids: list[int] | None = None

    @model_validator(mode="after")
    def require_change(self) -> ProcessChecklistUpdate:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        return self


class AdminFeedbackItem(BaseModel):
    id: int
    qa_record_id: int
    user_id: int | None = None
    username: str | None = None
    rating: Rating
    issue_tag: IssueTag | None = None
    comment: str | None = None
    admin_status: AdminStatus
    admin_note: str | None = None
    created_at: datetime
    question: str | None = None
    answer: str | None = None


class AdminFeedbackListResponse(BaseModel):
    items: list[AdminFeedbackItem]
    page: int
    page_size: int
    total: int
    pages: int


class AdminFeedbackUpdate(BaseModel):
    admin_status: AdminStatus | None = None
    admin_note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def require_change(self) -> AdminFeedbackUpdate:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        return self


class AdminFeedbackResponse(BaseModel):
    feedback: AdminFeedbackItem
    message: str


class AdminUserItem(UserPublic):
    session_count: int = 0
    qa_count: int = 0


class AdminUserListResponse(BaseModel):
    items: list[AdminUserItem]
    page: int
    page_size: int
    total: int
    pages: int


class AdminUserUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    role: Literal["student", "admin"] | None = None
    grade: str | None = Field(default=None)
    student_type: str | None = Field(default=None, min_length=1, max_length=20)
    is_active: bool | None = None

    @field_validator("grade", mode="before")
    @classmethod
    def validate_grade(cls, value: object) -> str | None:
        return normalize_and_validate_grade(value)

    @model_validator(mode="after")
    def require_change(self) -> AdminUserUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        for field_name in ("role", "student_type", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} 不能置空")
        return self


class AdminUserResponse(BaseModel):
    user: AdminUserItem
    message: str


class AdminPasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_password: str = Field(min_length=8, max_length=72)

    @field_validator("new_password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError("密码过长，请控制在 32 个字符以内")
        return value


class AdminPasswordResetResponse(BaseModel):
    user_id: int
    message: str


class ImportPreviewUrlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2000)
    target: Literal["policy", "notice"]


class ImportPreviewResponse(BaseModel):
    target: Literal["policy", "notice"]
    title: str | None = None
    doc_number: str | None = None
    notice_type: Literal["notice", "calendar"] | None = None
    source_portal: SourcePortal = "jwc"
    source_url: str | None = None
    attachment_url: str | None = None
    publish_date: date | None = None
    issue_date: date | None = None
    effective_date: date | None = None
    status: PolicyStatus | None = None
    applicable_grades: list[str] = Field(default_factory=list)
    applicable_student_types: list[str] = Field(default_factory=list)
    content: str = ""
    attachment_links: list[NoticeAttachmentInput] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class HealthReportResponse(BaseModel):
    generated_at: datetime
    pending_review_documents: int
    repealed_documents: int
    expired_notices: int
    missing_policy_embeddings: int
    missing_notice_embeddings: int
    pending_feedbacks: int
    total_users: int
    active_users: int
    total_policy_chunks: int
    total_notices: int
    bm25: dict[str, Any]
    bm25_synced: bool
