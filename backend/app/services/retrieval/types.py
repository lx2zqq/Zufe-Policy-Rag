"""检索与版本解析共用的数据结构。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

DEFAULT_EXCERPT_LENGTH = 800
DEFAULT_TABLE_EXCERPT_LENGTH = 1600
_HORIZONTAL_SPACE_RE = re.compile(r"[ \t\f\v]+")
_TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")


def _is_escaped(text: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not _is_escaped(stripped, len(stripped) - 1):
        stripped = stripped[:-1]
    cells: list[str] = []
    current: list[str] = []
    index = 0
    length = len(stripped)
    while index < length:
        char = stripped[index]
        if char == "\\" and index + 1 < length and stripped[index + 1] == "|":
            current.append("|")
            index += 2
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def _is_table_line(line: str) -> bool:
    return bool(_TABLE_LINE_RE.match(line))


def _is_table_separator(line: str) -> bool:
    if not _is_table_line(line):
        return False
    cells = _split_table_row(line)
    return bool(cells) and all(_TABLE_SEPARATOR_CELL_RE.match(cell) for cell in cells)


def _normalize_excerpt_text(content: str) -> str:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    cleaned_lines: list[str] = []
    for raw_line in normalized.split("\n"):
        line = _HORIZONTAL_SPACE_RE.sub(" ", raw_line).strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        cleaned_lines.append(line)
    while cleaned_lines and cleaned_lines[0] == "":
        cleaned_lines.pop(0)
    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    return "\n".join(cleaned_lines)


def _iter_excerpt_blocks(
    lines: list[str],
) -> list[tuple[Literal["prose", "table"], list[str]]]:
    blocks: list[tuple[Literal["prose", "table"], list[str]]] = []
    index = 0
    length = len(lines)
    while index < length:
        if _is_table_line(lines[index]):
            end = index + 1
            while end < length and _is_table_line(lines[end]):
                end += 1
            block = lines[index:end]
            if (
                len(block) >= 2
                and _is_table_separator(block[1])
                and bool(_split_table_row(block[0]))
            ):
                blocks.append(("table", block))
            else:
                blocks.append(("prose", block))
            index = end
            continue
        end = index + 1
        while end < length and not _is_table_line(lines[end]):
            end += 1
        blocks.append(("prose", lines[index:end]))
        index = end
    return blocks


def _group_table_body_entries(body_rows: list[str]) -> list[list[str]]:
    entries: list[list[str]] = []
    index = 0
    length = len(body_rows)
    while index < length:
        if index + 1 < length and _is_table_separator(body_rows[index + 1]):
            if index + 2 < length:
                entries.append(
                    [body_rows[index], body_rows[index + 1], body_rows[index + 2]]
                )
                index += 3
            else:
                # 丢弃末尾孤立的跨页重复表头与分隔行，避免截断后出现残缺表头。
                index += 2
            continue
        if _is_table_separator(body_rows[index]):
            index += 1
            continue
        entries.append([body_rows[index]])
        index += 1
    return entries


def _lines_cost(out_lines: list[str], new_lines: list[str]) -> int:
    total = 0
    has_existing = bool(out_lines)
    for line in new_lines:
        total += len(line) + (1 if has_existing else 0)
        has_existing = True
    return total


def _format_citation_excerpt(
    content: str,
    excerpt_length: int | None = None,
) -> str:
    normalized = _normalize_excerpt_text(content)
    if not normalized:
        return ""
    blocks = _iter_excerpt_blocks(normalized.split("\n"))
    has_table = any(kind == "table" for kind, _ in blocks)
    if excerpt_length is None:
        limit = DEFAULT_TABLE_EXCERPT_LENGTH if has_table else DEFAULT_EXCERPT_LENGTH
    else:
        limit = max(1, excerpt_length)
    if len(normalized) <= limit:
        return normalized

    out_lines: list[str] = []
    used = 0
    truncated = False

    for kind, block_lines in blocks:
        if kind == "prose":
            for line in block_lines:
                if not line:
                    if out_lines and out_lines[-1] != "" and used + 1 < limit:
                        out_lines.append("")
                        used += 1
                    continue
                cost = len(line) + (1 if out_lines else 0)
                if used + cost <= limit:
                    out_lines.append(line)
                    used += cost
                    continue
                remaining = limit - used - (1 if out_lines else 0)
                if not out_lines or remaining >= 16:
                    prefix = line[: max(1, remaining)].rstrip()
                    out_lines.append(f"{prefix}…")
                truncated = True
                break
            if truncated:
                break
            continue

        header = block_lines[0]
        separator = block_lines[1]
        entries = _group_table_body_entries(block_lines[2:])
        if not entries:
            min_lines = [header, separator]
            min_cost = _lines_cost(out_lines, min_lines)
            if out_lines and used + min_cost > limit:
                truncated = True
                break
            out_lines.extend(min_lines)
            used += min_cost
            continue

        min_lines = [header, separator, *entries[0]]
        min_cost = _lines_cost(out_lines, min_lines)
        if out_lines and used + min_cost > limit:
            truncated = True
            break
        out_lines.extend(min_lines)
        used += min_cost
        for entry in entries[1:]:
            entry_cost = _lines_cost(out_lines, entry)
            if used + entry_cost > limit:
                truncated = True
                break
            out_lines.extend(entry)
            used += entry_cost
        if truncated:
            break

    if truncated:
        while out_lines and out_lines[-1] == "":
            out_lines.pop()
        if not out_lines:
            return "…"
        if not out_lines[-1].endswith("…"):
            if _is_table_line(out_lines[-1]):
                # 省略号必须单独成行，避免破坏 Markdown 表格末行正则匹配。
                out_lines.append("…")
            else:
                out_lines[-1] = out_lines[-1].rstrip() + "…"
    return "\n".join(out_lines)

Intent = Literal[
    "policy_qa",
    "version_check",
    "version_compare",
    "notice_query",
    "process_query",
]
SourceType = Literal["正式政策", "时效通知", "办事指南", "校历", "官网实时检索"]


@dataclass(slots=True)
class QuerySlots:
    """仅包含用户明确表达或请求显式传入的槽位。"""

    grade: str | None = None
    student_type: str | None = None
    policy_topic: str | None = None
    time_ref: str | None = None
    intent: Intent = "policy_qa"
    # 用户明确询问往年/往期情况时，G2 按需穿透检索已归档通知。
    include_historical_notices: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "grade": self.grade,
            "student_type": self.student_type,
            "policy_topic": self.policy_topic,
            "time_ref": self.time_ref,
            "intent": self.intent,
            "include_historical_notices": self.include_historical_notices,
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
    attachment_links: list[Any] = field(default_factory=list)

    def to_citation(self, excerpt_length: int | None = None) -> dict[str, Any]:
        excerpt = _format_citation_excerpt(self.content, excerpt_length)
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
            year_hint = (
                f"（发布年份：{self.publish_date[:4]}年）"
                if self.publish_date and len(self.publish_date) >= 4
                else ""
            )
            lines.append(f"时效状态：往期归档{year_hint}，仅可作为历史参考")
            if self.source_type in {"时效通知", "办事指南", "校历"}:
                lines.append(
                    "来源说明：该信息来自往期归档通知，本年度请以最新正式通知为准；"
                    "引用该条目作答时必须明确标注发布年份，并注明“该通知已归入往期归档，请以教务处最新通知为准”"
                )
        if self.source_type == "官网实时检索" or self.status == "external_web":
            lines.append(
                "来源：学校官网公开页面实时检索（未入本地核验库，请以学校最新正式通知为准）"
            )
        attachments_line = _format_attachment_links_line(self.attachment_links)
        if attachments_line:
            lines.append(f"附件链接：{attachments_line}")
        lines.append(f"内容：{self.content}")
        return "\n".join(lines)


def _format_attachment_links_line(links: list[Any]) -> str | None:
    """格式化通知附件链接供生成模型可见，兼容 dict 与 str 两种形态。"""

    if not links:
        return None
    parts: list[str] = []
    for entry in links:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
            url = str(entry.get("url") or "").strip()
            if name and url:
                parts.append(f"{name}（{url}）")
            elif url:
                parts.append(url)
            elif name:
                parts.append(name)
        elif isinstance(entry, str):
            text = entry.strip()
            if text:
                parts.append(text)
    return "；".join(parts) if parts else None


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
    attachment_links: list[Any] = field(default_factory=list)
    embedding: list[float] | None = None
    attachment_links: list[Any] = field(default_factory=list)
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
            attachment_links=list(self.attachment_links),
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
    """按证据去重键统计入池的正式政策条款、通知/指南/校历与官网实时检索数。"""

    seen: set[tuple[Any, ...]] = set()
    policy = 0
    notice = 0
    web = 0
    for item in evidence:
        key = evidence_identity_key(item)
        if key in seen:
            continue
        seen.add(key)
        if item.source_type == "正式政策":
            policy += 1
        elif item.source_type == "官网实时检索":
            web += 1
        else:
            notice += 1
    counts = {
        "policy": policy,
        "notice": notice,
        "total": policy + notice + web,
    }
    if web:
        counts["web"] = web
    return counts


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
