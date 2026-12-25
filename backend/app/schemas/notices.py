"""通知、校历与办事流程 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

SourcePortal = Literal["open", "zufe", "xsgl", "jwc"]


def validate_notice_attachment_url(value: str) -> str:
    """附件地址只允许远程 http(s) 或 data:image，禁止本地路径与路径穿越。"""

    candidate = value.strip() if isinstance(value, str) else ""
    if not candidate:
        raise ValueError("附件地址不能为空")
    if candidate.lower().startswith("data:image/"):
        return candidate
    if "\\" in candidate or any(ch.isspace() for ch in candidate):
        raise ValueError("附件地址格式不合法")
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("附件地址仅支持 http://、https:// 或 data:image/")
    return candidate


class NoticeAttachment(BaseModel):
    """附件读模型；历史数据可能含相对路径或空格，读取时不做严格地址校验。"""

    name: str = ""
    url: str


class NoticeAttachmentInput(BaseModel):
    """附件写模型；管理端写入前严格校验地址，避免本地路径与路径穿越。"""

    name: str = ""
    url: str

    @field_validator("url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return validate_notice_attachment_url(value)


AttachmentLink = str | NoticeAttachment
AttachmentInputLink = str | NoticeAttachmentInput


class NoticeListItem(BaseModel):
    id: int
    title: str
    source_portal: SourcePortal
    notice_type: str
    source_url: str
    publish_date: date | None = None
    fetched_at: datetime
    content: str | None = None
    attachment_links: list[AttachmentLink] = Field(default_factory=list)
    academic_year: str | None = None
    is_expired: bool
    is_pinned: bool = False
    keep_forever: bool = False


class NoticeListResponse(BaseModel):
    items: list[NoticeListItem]
    page: int
    page_size: int
    total: int
    pages: int
    semester_start_date: date | None = None
    current_academic_year: str | None = None


class ProcessSourceLink(BaseModel):
    id: int
    title: str


class ProcessChecklistItem(BaseModel):
    id: int
    process_name: str
    category: str | None = None
    steps: dict[str, Any]
    source_doc_ids: list[int] = Field(default_factory=list)
    source_notice_ids: list[int] = Field(default_factory=list)
    source_docs: list[ProcessSourceLink] = Field(default_factory=list)
    source_notices: list[ProcessSourceLink] = Field(default_factory=list)
    updated_at: datetime
