"""政策浏览、详情与版本对比 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

PolicyStatus = Literal["effective", "repealed", "pending_review"]
RelationType = Literal["repeals", "amends", "supersedes"]
# 政策与通知共用四个采集渠道，互转时保留原渠道。
SourcePortal = Literal["open", "zufe", "xsgl", "jwc"]


class PolicyListItem(BaseModel):
    id: int
    title: str
    doc_number: str | None = None
    source_portal: SourcePortal
    category: str | None = None
    source_url: str | None = None
    attachment_url: str | None = None
    issue_date: date | None = None
    effective_date: date | None = None
    status: PolicyStatus
    applicable_grades: list[str] = Field(default_factory=list)
    applicable_student_types: list[str] = Field(default_factory=list)
    created_at: datetime


class PolicyListResponse(BaseModel):
    items: list[PolicyListItem]
    page: int
    page_size: int
    total: int
    pages: int


class PolicyChunkItem(BaseModel):
    id: int
    clause_number: str | None = None
    section_title: str | None = None
    content: str
    token_count: int | None = None
    chunk_index: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class PolicyRelationLink(BaseModel):
    id: int
    relation_type: RelationType
    new_doc_id: int
    new_title: str
    new_doc_number: str | None = None
    old_doc_id: int
    old_title: str
    old_doc_number: str | None = None
    evidence_clause: str | None = None


class PolicyMetaResponse(BaseModel):
    """政策库轻量元数据：分类全集与可对比的新旧版本对。"""

    categories: list[str] = Field(default_factory=list)
    compare_pairs: list[PolicyRelationLink] = Field(default_factory=list)


class PolicyDetailResponse(BaseModel):
    document: PolicyListItem
    chunks: list[PolicyChunkItem]
    relations: list[PolicyRelationLink]
    version_chain: list[PolicyListItem]


class ClauseDiffItem(BaseModel):
    clause_number: str | None = None
    section_title: str | None = None
    old_content: str | None = None
    new_content: str | None = None
    similarity: float | None = None


class PolicyCompareResponse(BaseModel):
    old_document: PolicyListItem
    new_document: PolicyListItem
    relations: list[PolicyRelationLink]
    added: list[ClauseDiffItem]
    removed: list[ClauseDiffItem]
    changed: list[ClauseDiffItem]
    unchanged_count: int
    old_clause_count: int
    new_clause_count: int
