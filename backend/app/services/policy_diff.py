"""政策版本配对与条款级 Diff。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models.policy import PolicyChunk, PolicyDocument, PolicyRelation
from app.services.ingestion.metadata_extractor import (
    extract_doc_number,
    normalize_doc_number,
)
from app.services.retrieval.bm25_index import tokenize
from app.services.retrieval.version_resolver import normalize_policy_title

WHITESPACE_RE = re.compile(r"\s+")
CLAUSE_NUMBER_RE = re.compile(r"第([零〇一二两三四五六七八九十百千]+)([条款章节项])")
CHINESE_NUMERAL_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
CHINESE_NUMERAL_UNITS = {"十": 10, "百": 100, "千": 1000}
GENERIC_NAME_TOKENS = {
    "管理办法",
    "办法",
    "规定",
    "细则",
    "实施方案",
    "浙江财经大学",
    "本科生",
    "学生",
    "浙江",
    "财经",
    "大学",
    "管理",
    "本科",
    "研究",
    "有效",
    "现行",
    "失效",
    "作废",
    "废止",
    "替代",
    "版本",
    "修订",
    "新旧",
    "对比",
    "比较",
    "区别",
    "差异",
    "不同",
    "变化",
    "什么",
    "怎么",
    "如何",
    "哪些",
    "是否",
    "请问",
}


@dataclass(slots=True)
class ClauseEntry:
    key: str
    clause_number: str | None
    section_title: str | None
    content: str
    chunk_index: int


@dataclass(slots=True)
class ClauseDiffEntry:
    clause_number: str | None
    section_title: str | None
    old_content: str | None
    new_content: str | None
    similarity: float | None = None


class PolicyDiffError(ValueError):
    """政策版本无法配对或文档不存在。"""


class PolicyDiffArgumentError(PolicyDiffError):
    """版本对比参数非法（如新旧文档相同）。"""


async def load_document(
    session: AsyncSession,
    doc_id: int,
    *,
    include_pending: bool = True,
) -> PolicyDocument:
    document = await session.get(PolicyDocument, doc_id)
    if document is None or (not include_pending and document.status == "pending_review"):
        raise PolicyDiffError(f"政策文档 {doc_id} 不存在")
    return document


async def _load_pair(
    session: AsyncSession,
    *,
    old_doc_id: int,
    new_doc_id: int,
    include_pending: bool = True,
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation]]:
    """加载新旧文档及关系；不计算 Diff，供显式双 ID 场景复用。"""

    if old_doc_id == new_doc_id:
        raise PolicyDiffArgumentError("新旧文档不能相同")
    old_document = await load_document(
        session,
        old_doc_id,
        include_pending=include_pending,
    )
    new_document = await load_document(
        session,
        new_doc_id,
        include_pending=include_pending,
    )
    relations = list(
        await session.scalars(
            select(PolicyRelation).where(
                or_(
                    (PolicyRelation.new_doc_id == new_doc_id)
                    & (PolicyRelation.old_doc_id == old_doc_id),
                    (PolicyRelation.new_doc_id == old_doc_id)
                    & (PolicyRelation.old_doc_id == new_doc_id),
                )
            )
        )
    )
    return old_document, new_document, relations


async def compare_policy_ids(
    session: AsyncSession,
    *,
    old_doc_id: int,
    new_doc_id: int,
    include_pending: bool = True,
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation], dict[str, Any]]:
    old_document, new_document, relations = await _load_pair(
        session,
        old_doc_id=old_doc_id,
        new_doc_id=new_doc_id,
        include_pending=include_pending,
    )
    old_chunks = list(
        await session.scalars(
            select(PolicyChunk)
            .where(PolicyChunk.document_id == old_document.id)
            .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
        )
    )
    new_chunks = list(
        await session.scalars(
            select(PolicyChunk)
            .where(PolicyChunk.document_id == new_document.id)
            .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
        )
    )
    diff = diff_clause_chunks(old_chunks, new_chunks)
    return old_document, new_document, relations, diff


async def resolve_version_pair(
    session: AsyncSession,
    *,
    topic_or_doc_number: str,
    old_doc_id: int | None = None,
    new_doc_id: int | None = None,
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation]]:
    """根据显式 ID 或事项/文号定位一对新旧版本。"""

    if (old_doc_id is None) != (new_doc_id is None):
        raise PolicyDiffError("old_doc_id 与 new_doc_id 必须同时提供")
    if old_doc_id is not None and new_doc_id is not None:
        return await _load_pair(
            session,
            old_doc_id=old_doc_id,
            new_doc_id=new_doc_id,
        )

    topic = topic_or_doc_number.strip().strip("《》")
    if not topic:
        raise PolicyDiffError("政策事项或文号不能为空")

    documents = list(
        await session.scalars(
            select(PolicyDocument)
            .options(defer(PolicyDocument.raw_text))
            .order_by(PolicyDocument.id)
        )
    )
    number_hint = extract_doc_number(topic)
    normalized_number = _normalize_number(number_hint or topic)
    number_matches = [
        document
        for document in documents
        if normalized_number
        and document.doc_number
        and _normalize_number(document.doc_number) == normalized_number
    ]
    matches = number_matches or _match_policy_group(topic, documents)
    if not matches and normalized_number:
        relation_by_evidence = await _relation_from_evidence(session, normalized_number)
        if relation_by_evidence is not None:
            old_document, new_document, relations = relation_by_evidence
            return old_document, new_document, relations
    if not matches:
        raise PolicyDiffError(f"未找到与“{topic}”匹配的政策文档")

    # 以归一标题组定位同事项版本，避免把不同事项的政策硬凑成一对。
    normalized_titles = {normalize_policy_title(document.title) for document in matches}
    group_documents = [
        document
        for document in documents
        if normalize_policy_title(document.title) in normalized_titles
    ]
    group_ids = {document.id for document in group_documents}
    all_relations = list(
        await session.scalars(select(PolicyRelation).order_by(PolicyRelation.id))
    )
    group_relations = [
        relation
        for relation in all_relations
        if relation.new_doc_id in group_ids and relation.old_doc_id in group_ids
    ]
    candidate_relations = group_relations or [
        relation
        for relation in all_relations
        if relation.new_doc_id in group_ids or relation.old_doc_id in group_ids
    ]
    if candidate_relations:
        documents_by_id = {document.id: document for document in documents}
        relation = max(
            candidate_relations,
            key=lambda item: _relation_rank(item, documents_by_id),
        )
        old_document = await load_document(session, relation.old_doc_id)
        new_document = await load_document(session, relation.new_doc_id)
        return old_document, new_document, candidate_relations

    if len(group_documents) >= 2:
        old_document, new_document = _pair_without_relation(group_documents)
        return old_document, new_document, []

    raise PolicyDiffError("找到单个文档但没有可用的版本关系，请显式传入新旧文档 ID")


def _match_policy_group(
    topic: str,
    documents: list[PolicyDocument],
) -> list[PolicyDocument]:
    """按归一标题与主题词重合度挑选同事项政策组。"""

    normalized_topic = normalize_policy_title(topic)
    if not normalized_topic:
        return []
    exact = [
        document
        for document in documents
        if normalize_policy_title(document.title) == normalized_topic
    ]
    if exact:
        return exact
    contained = [
        document
        for document in documents
        if normalized_topic in normalize_policy_title(document.title)
    ]
    if contained:
        groups: dict[str, list[PolicyDocument]] = {}
        for document in contained:
            groups.setdefault(normalize_policy_title(document.title), []).append(document)
        return _pick_title_group(groups, normalized_topic)
    tokens = {
        token
        for token in tokenize(topic)
        if len(token) >= 2
        and not token.isdigit()
        and token not in GENERIC_NAME_TOKENS
    }
    if not tokens:
        return []
    scored: list[tuple[int, PolicyDocument]] = []
    for document in documents:
        title_tokens = {token for token in tokenize(document.title) if len(token) >= 2}
        overlap = tokens & title_tokens
        if not overlap or len(overlap) * 2 <= len(tokens):
            continue
        scored.append((sum(len(token) for token in overlap), document))
    if not scored:
        return []
    best_score = max(score for score, _ in scored)
    threshold = max(2, best_score * 0.75)
    best = [document for score, document in scored if score >= threshold]
    # 仅保留得分最高的单一归一标题组，避免多个不同事项混在一起配对。
    groups = {}
    for document in best:
        groups.setdefault(normalize_policy_title(document.title), []).append(document)
    return _pick_title_group(groups, normalized_topic)


def _pick_title_group(
    groups: dict[str, list[PolicyDocument]],
    normalized_topic: str,
) -> list[PolicyDocument]:
    """多个标题组同时包含主题词时，优先标题更贴近主题词且更新的版本组。"""

    def score(item: tuple[str, list[PolicyDocument]]) -> tuple[int, float, int, date, int]:
        title, documents = item
        ratio = len(normalized_topic) / max(len(title), 1)
        # 版本对比场景优先选择存在多版本/修订记录的标题组。
        has_versions = 1 if len(documents) > 1 else 0
        effective = any(document.status == "effective" for document in documents)
        latest_date, latest_id = max(_version_sort_key(document) for document in documents)
        return (has_versions, ratio, 1 if effective else 0, latest_date, latest_id)

    _, chosen = max(groups.items(), key=score)
    return chosen


def _relation_rank(
    relation: PolicyRelation,
    documents_by_id: dict[int, PolicyDocument],
) -> tuple[int, date, int, int]:
    new_document = documents_by_id.get(relation.new_doc_id)
    if new_document is None:
        return (0, date.min, 0, relation.id)
    effective_priority = 1 if new_document.status == "effective" else 0
    sorted_date, document_id = _version_sort_key(new_document)
    return (effective_priority, sorted_date, document_id, relation.id)


def _pair_without_relation(
    documents: list[PolicyDocument],
) -> tuple[PolicyDocument, PolicyDocument]:
    """无显式关系时按有效性优先、日期次之确定新旧配对。"""

    ordered = sorted(documents, key=_version_sort_key)
    effective = [document for document in ordered if document.status == "effective"]
    if effective:
        new_document = max(effective, key=_version_sort_key)
        others = [document for document in ordered if document.id != new_document.id]
        old_document = min(others, key=_version_sort_key)
        return old_document, new_document
    return ordered[0], ordered[-1]


def diff_clause_chunks(
    old_chunks: list[PolicyChunk],
    new_chunks: list[PolicyChunk],
) -> dict[str, Any]:
    """按条款号聚合并比较；无条款号时按片段位置对齐。"""

    old_map = _group_chunks(old_chunks)
    new_map = _group_chunks(new_chunks)

    added: list[ClauseDiffEntry] = []
    removed: list[ClauseDiffEntry] = []
    changed: list[ClauseDiffEntry] = []
    unchanged_count = 0

    for key, new_entry in new_map.items():
        old_entry = old_map.get(key)
        if old_entry is None:
            added.append(_added_entry(new_entry))
            continue
        old_norm = _compact(old_entry.content)
        new_norm = _compact(new_entry.content)
        if old_norm == new_norm:
            unchanged_count += 1
            continue
        similarity = SequenceMatcher(None, old_norm, new_norm).ratio()
        changed.append(
            ClauseDiffEntry(
                clause_number=new_entry.clause_number or old_entry.clause_number,
                section_title=new_entry.section_title or old_entry.section_title,
                old_content=old_entry.content,
                new_content=new_entry.content,
                similarity=round(similarity, 4),
            )
        )

    for key, old_entry in old_map.items():
        if key not in new_map:
            removed.append(_removed_entry(old_entry))

    return {
        "added": [asdict(entry) for entry in added],
        "removed": [asdict(entry) for entry in removed],
        "changed": [asdict(entry) for entry in changed],
        "unchanged_count": unchanged_count,
        "old_clause_count": len(old_map),
        "new_clause_count": len(new_map),
    }


def document_summary(document: PolicyDocument) -> dict[str, Any]:
    return {
        "id": document.id,
        "title": document.title,
        "doc_number": document.doc_number,
        "status": document.status,
        "source_portal": document.source_portal,
        "category": document.category,
        "issue_date": document.issue_date.isoformat() if document.issue_date else None,
        "effective_date": document.effective_date.isoformat()
        if document.effective_date
        else None,
        "source_url": document.source_url,
    }


_ATTACHMENT_MARKER_RE = re.compile(r"^(附件|附录|附表)[：:]?\s*(\d+)?")


def _attachment_label(clause: str) -> str | None:
    """识别附件/附录标题并返回稳定标签；不使用 section_title 参与分组。"""

    text = WHITESPACE_RE.sub("", unicodedata.normalize("NFKC", clause or ""))
    if not text:
        return None
    match = _ATTACHMENT_MARKER_RE.match(text)
    if match is None:
        return None
    if match.group(2):
        return f"{match.group(1)}{match.group(2)}"
    return text[:40]


def _group_chunks(chunks: list[PolicyChunk]) -> dict[str, ClauseEntry]:
    """按正文条款聚合；区分附件/附则与正文，并对同文重号条款追加序号。

    - 连续分片（长条款拆片）合并到同一条款；
    - 交叉重复出现的同号条款（如正文与附则/附件中的“第一条”）用 #2、#3 区分；
    - 不把 section_title 直接拼进 key，避免目录噪声或章节改名导致条款错位。
    """

    grouped: dict[str, ClauseEntry] = {}
    content_parts: dict[str, list[str]] = {}
    seen_clause_counts: dict[str, int] = {}
    seen_attachment_counts: dict[str, int] = {}
    last_normalized = ""
    last_chunk_index: int | None = None
    last_key: str | None = None
    last_was_attachment = False
    last_attachment_label: str | None = None

    for chunk in chunks:
        clause = (chunk.clause_number or "").strip()
        content = chunk.content.strip()
        normalized_clause = _normalize_clause_number(clause)
        attachment_label = _attachment_label(clause)
        key: str | None = None

        if attachment_label is not None:
            # 非连续出现的同名附件视为另一个附件块，追加序号避免合并。
            repeat_attachment = (
                attachment_label == last_attachment_label
                and last_was_attachment
            )
            if repeat_attachment and last_key is not None:
                key = last_key
            else:
                count = seen_attachment_counts.get(attachment_label, 0) + 1
                seen_attachment_counts[attachment_label] = count
                suffix = f"#{count}" if count > 1 else ""
                key = f"attachment:{attachment_label}{suffix}"
        else:
            is_continuation = (
                bool(normalized_clause)
                and last_key is not None
                and not last_was_attachment
                and normalized_clause == last_normalized
                and last_chunk_index is not None
                and chunk.chunk_index == last_chunk_index + 1
                and not content.startswith(clause)
            )
            if is_continuation:
                key = last_key
            else:
                base = (
                    f"clause:{normalized_clause}"
                    if normalized_clause
                    else f"chunk:{chunk.chunk_index}"
                )
                if normalized_clause:
                    count = seen_clause_counts.get(base, 0) + 1
                    seen_clause_counts[base] = count
                    key = base if count == 1 else f"{base}#{count}"
                else:
                    key = base

        assert key is not None
        if key not in grouped:
            grouped[key] = ClauseEntry(
                key=key,
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=content,
                chunk_index=chunk.chunk_index,
            )
            content_parts[key] = [content]
        elif content not in content_parts[key]:
            content_parts[key].append(content)

        last_normalized = normalized_clause
        last_chunk_index = chunk.chunk_index
        last_key = key
        last_was_attachment = attachment_label is not None
        last_attachment_label = attachment_label

    for key, parts in content_parts.items():
        grouped[key].content = "\n".join(parts)
    return grouped


def _added_entry(entry: ClauseEntry) -> ClauseDiffEntry:
    return ClauseDiffEntry(
        clause_number=entry.clause_number,
        section_title=entry.section_title,
        old_content=None,
        new_content=entry.content,
    )


def _removed_entry(entry: ClauseEntry) -> ClauseDiffEntry:
    return ClauseDiffEntry(
        clause_number=entry.clause_number,
        section_title=entry.section_title,
        old_content=entry.content,
        new_content=None,
    )


def _compact(value: str) -> str:
    return WHITESPACE_RE.sub("", value)


def _version_sort_key(document: PolicyDocument) -> tuple[date, int]:
    """无显式关系时按生效/发文日期判断新旧，日期缺失才用 ID 兜底。"""

    primary = document.effective_date or document.issue_date
    return primary or date.min, document.id


def _chinese_numeral_to_int(token: str) -> int | None:
    if not token:
        return None
    if token.isdigit():
        return int(token)
    total = current = 0
    for char in token:
        if char in CHINESE_NUMERAL_DIGITS:
            current = CHINESE_NUMERAL_DIGITS[char]
        elif char in CHINESE_NUMERAL_UNITS:
            total += (current or 1) * CHINESE_NUMERAL_UNITS[char]
            current = 0
        else:
            return None
    return total + current


def _normalize_clause_number(clause: str) -> str:
    """把“第一条”与“第1条”等中文/阿拉伯条款号归一到同一键。"""

    normalized = WHITESPACE_RE.sub("", unicodedata.normalize("NFKC", clause))

    def replace(match: re.Match[str]) -> str:
        number = _chinese_numeral_to_int(match.group(1))
        if number is None:
            return match.group(0)
        return f"第{number}{match.group(2)}"

    return CLAUSE_NUMBER_RE.sub(replace, normalized)


async def _relation_from_evidence(
    session: AsyncSession,
    normalized_number: str,
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation]] | None:
    relations = list(
        await session.scalars(
            select(PolicyRelation).order_by(PolicyRelation.new_doc_id.desc(), PolicyRelation.id.desc())
        )
    )
    for relation in relations:
        if normalized_number in _compact(relation.evidence_clause or ""):
            old_document = await load_document(session, relation.old_doc_id)
            new_document = await load_document(session, relation.new_doc_id)
            return old_document, new_document, [relation]
    return None


def _normalize_number(value: str) -> str | None:
    try:
        return normalize_doc_number(value)
    except (TypeError, ValueError):
        return None
