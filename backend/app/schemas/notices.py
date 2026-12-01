"""通知、校历与办事流程 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field


class NoticeListItem(BaseModel):
    id: int
    title: str
    source_portal: str
    notice_type: str
    source_url: str
    publish_date: date | None = None
    fetched_at: datetime
    content: str | None = None
    attachment_links: list[str] = Field(default_factory=list)
    is_expired: bool


class NoticeListResponse(BaseModel):
    items: list[NoticeListItem]
    page: int
    page_size: int
    total: int
    pages: int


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
