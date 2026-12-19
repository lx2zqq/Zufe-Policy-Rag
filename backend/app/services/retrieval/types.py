"""检索与版本解析共用的数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Intent = Literal[
    "policy_qa",
    "version_check",
    "version_compare",
    "notice_query",
    "process_query",
]
SourceType = Literal["正式政策", "时效通知", "办事指南", "校历"]


@dataclass(slots=True)
class QuerySlots:
    """仅包含用户明确表达或请求显式传入的槽位。"""

    grade: str | None = None
    student_type: str | None = None
    policy_topic: str | None = None
    time_ref: str | None = None
    intent: Intent = "policy_qa"

    def to_dict(self) -> dict[str, Any]:
        return {
            "grade": self.grade,
            "student_type": self.student_type,
            "policy_topic": self.policy_topic,
            "time_ref": self.time_ref,
            "intent": self.intent,
        }


@dataclass(slots=True)
class VersionDocument:
    id: int
    title: str
    doc_number: str | None
    status: str
    issue_date: str | None
    source_url: str | None
    version_year: str | None = None
    is_target: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "doc_number": self.doc_number,
            "status": self.status,
            "issue_date": self.issue_date,
            "source_url": self.source_url,
            "version_year": self.version_year,
            "is_target": self.is_target,
        }


@dataclass(slots=True)
class VersionRelationInfo:
    new_doc_id: int
    old_doc_id: int
    relation_type: str
    evidence_clause: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "new_doc_id": self.new_doc_id,
            "old_doc_id": self.old_doc_id,
            "relation_type": self.relation_type,
            "evidence_clause": self.evidence_clause,
        }


@dataclass(slots=True)
class VersionContext:
    valid_doc_ids: list[int] = field(default_factory=list)
    # 用户问题中明确点名（《标题》或文号）的政策文档，供检索时优先锚定。
    anchor_doc_ids: list[int] = field(default_factory=list)
    included_history: bool = False
    version_conflict: bool = False
    conflict_titles: list[str] = field(default_factory=list)
    matched_documents: list[VersionDocument] = field(default_factory=list)
    relations: list[VersionRelationInfo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_trace(self) -> dict[str, Any]:
        return {
            "valid_doc_ids": self.valid_doc_ids,
            "anchor_doc_ids": self.anchor_doc_ids,
            "included_history": self.included_history,
            "version_conflict": self.version_conflict,
            "conflict_titles": self.conflict_titles,
            "matched_documents": [doc.to_dict() for doc in self.matched_documents],
            "relations": [relation.to_dict() for relation in self.relations],
            "warnings": self.warnings,
        }


@dataclass(slots=True)
class Evidence:
    """最终证据单元，索引从 1 开始用于 [n] 引用。"""

    index: int
    source_type: SourceType
    content: str
    doc_title: str
    doc_number: str | None = None
    clause_number: str | None = None
    section_title: str | None = None
    status: str = "effective"
    source_url: str | None = None
    fetched_at: str | None = None
    publish_date: str | None = None
    is_expired: bool = False
    score: float = 0.0
    rerank_score: float | None = None
    doc_id: int | None = None
    chunk_id: int | None = None
    notice_id: int | None = None
    notice_chunk_id: int | None = None
    source_portal: str | None = None

    def to_citation(self, excerpt_length: int = 800) -> dict[str, Any]:
        excerpt = self.content.strip().replace("\n", " ")
        if len(excerpt) > excerpt_length:
            excerpt = excerpt[:excerpt_length] + "…"
        return {
            "index": self.index,
            "source_type": self.source_type,
            "doc_title": self.doc_title,
            "doc_number": self.doc_number,
            "clause_number": self.clause_number,
            "status": self.status,
            "source_url": self.source_url,
            "fetched_at": self.fetched_at,
            "excerpt": excerpt,
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "notice_id": self.notice_id,
            "notice_chunk_id": self.notice_chunk_id,
        }

    def to_prompt_block(self) -> str:
        lines = [
            f"[{self.index}] 来源类型：{self.source_type}",
            f"标题：{self.doc_title}",
            f"文号：{self.doc_number or '未标注'}",
            f"条款：{self.clause_number or '未标注'}",
            f"章节：{self.section_title or '未标注'}",
            f"效力状态：{self.status}",
            f"原文链接：{self.source_url or '无'}",
        ]
        if self.fetched_at:
            lines.append(f"抓取时间：{self.fetched_at}")
        if self.publish_date:
            lines.append(f"发布日期：{self.publish_date}")
        if self.is_expired:
            lines.append("时效状态：已过期，仅可作为历史参考")
        lines.append(f"内容：{self.content}")
        return "\n".join(lines)


@dataclass(slots=True)
class RetrievalBundle:
    policy_evidence: list[Evidence] = field(default_factory=list)
    notice_evidence: list[Evidence] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)

    @property
    def all_evidence(self) -> list[Evidence]:
        return [*self.policy_evidence, *self.notice_evidence]


@dataclass(slots=True)
class RetrievalCandidate:
    """融合与精排阶段的内部候选。"""

    key: str
    source_type: SourceType
    content: str
    doc_title: str
    doc_number: str | None = None
    clause_number: str | None = None
    section_title: str | None = None
    status: str = "effective"
    source_url: str | None = None
    fetched_at: str | None = None
    publish_date: str | None = None
    is_expired: bool = False
    doc_id: int | None = None
    chunk_id: int | None = None
    notice_id: int | None = None
    notice_chunk_id: int | None = None
    source_portal: str | None = None
    embedding: list[float] | None = None
    vector_score: float | None = None
    bm25_score: float | None = None
    rrf_score: float = 0.0
    rerank_score: float | None = None

    def to_evidence(self, index: int) -> Evidence:
        return Evidence(
            index=index,
            source_type=self.source_type,
            content=self.content,
            doc_title=self.doc_title,
            doc_number=self.doc_number,
            clause_number=self.clause_number,
            section_title=self.section_title,
            status=self.status,
            source_url=self.source_url,
            fetched_at=self.fetched_at,
            publish_date=self.publish_date,
            is_expired=self.is_expired,
            score=self.rerank_score if self.rerank_score is not None else self.rrf_score,
            rerank_score=self.rerank_score,
            doc_id=self.doc_id,
            chunk_id=self.chunk_id,
            notice_id=self.notice_id,
            notice_chunk_id=self.notice_chunk_id,
            source_portal=self.source_portal,
        )


def evidence_identity_key(evidence: Evidence) -> tuple[Any, ...]:
    """生成跨检索/Agent/展示通用的证据去重键。"""

    if evidence.chunk_id is not None:
        return ("policy", evidence.chunk_id)
    if evidence.notice_chunk_id is not None:
        return ("notice_chunk", evidence.notice_chunk_id)
    if evidence.notice_id is not None:
        return ("notice", evidence.notice_id)
    return (
        evidence.source_type,
        evidence.doc_title,
        evidence.clause_number,
        evidence.content[:120],
    )


def summarize_evidence_counts(evidence: list[Evidence]) -> dict[str, int]:
    """按证据去重键统计入池的正式政策条款数与通知/指南/校历数。"""

    seen: set[tuple[Any, ...]] = set()
    policy = 0
    notice = 0
    for item in evidence:
        key = evidence_identity_key(item)
        if key in seen:
            continue
        seen.add(key)
        if item.source_type == "正式政策":
            policy += 1
        else:
            notice += 1
    return {
        "policy": policy,
        "notice": notice,
        "total": policy + notice,
    }


def channel_failed(channel: dict[str, Any]) -> bool:
    """BM25 失败且向量通道未成功时，该检索通道视为整体失败。"""

    return channel.get("bm25_status") == "error" and channel.get("vector_status") != "ok"


def retrieval_channel_statuses(retrieval: dict[str, Any]) -> list[tuple[str, bool]]:
    channels: list[tuple[str, bool]] = []
    policy = retrieval.get("policy")
    if isinstance(policy, dict):
        channels.append(("policy", channel_failed(policy)))
    elif "bm25_status" in retrieval or "vector_status" in retrieval:
        channels.append(("policy", channel_failed(retrieval)))
    notices = retrieval.get("notices")
    if (
        isinstance(notices, dict)
        and notices.get("status") != "disabled_by_ablation"
        and ("bm25_status" in notices or "vector_status" in notices)
    ):
        channels.append(("notices", channel_failed(notices)))
    return channels


def retrieval_trace_failed(retrieval: Any) -> bool:
    """仅当全部可用通道都失败时判定检索故障，避免单路降级被误报为异常。"""

    if not isinstance(retrieval, dict):
        return False
    if retrieval.get("error") or retrieval.get("status") == "error":
        return True
    channels = retrieval_channel_statuses(retrieval)
    if not channels:
        return False
    return all(failed for _, failed in channels)


def retrieval_failure_detail(retrieval: dict[str, Any]) -> str:
    top_error = retrieval.get("error")
    if isinstance(top_error, str) and top_error.strip():
        return top_error.strip()
    details: list[str] = []
    query_embedding = retrieval.get("query_embedding")
    if isinstance(query_embedding, dict) and query_embedding.get("status") == "error":
        error = query_embedding.get("error")
        if isinstance(error, str) and error.strip():
            details.append(error.strip())
    channels: list[dict[str, Any]] = []
    policy = retrieval.get("policy")
    if isinstance(policy, dict):
        channels.append(policy)
    elif "bm25_status" in retrieval or "vector_status" in retrieval:
        channels.append(retrieval)
    notices = retrieval.get("notices")
    if (
        isinstance(notices, dict)
        and notices.get("status") != "disabled_by_ablation"
        and ("bm25_status" in notices or "vector_status" in notices)
    ):
        channels.append(notices)
    for channel in channels:
        if not channel_failed(channel):
            continue
        for error_key in ("bm25_error", "vector_error"):
            error = channel.get(error_key)
            if isinstance(error, str) and error.strip():
                details.append(error.strip())
    return "；".join(dict.fromkeys(details)) or "检索服务暂时不可用"
