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
    "实施方案",
    "浙江财经大学",
    "本科生",
    "学生",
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


async def load_document(session: AsyncSession, doc_id: int) -> PolicyDocument:
    document = await session.get(PolicyDocument, doc_id)
    if document is None:
        raise PolicyDiffError(f"政策文档 {doc_id} 不存在")
    return document


async def _load_pair(
    session: AsyncSession,
    *,
    old_doc_id: int,
    new_doc_id: int,
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation]]:
    """加载新旧文档及关系；不计算 Diff，供显式双 ID 场景复用。"""

    if old_doc_id == new_doc_id:
        raise PolicyDiffArgumentError("新旧文档不能相同")
    old_document = await load_document(session, old_doc_id)
    new_document = await load_document(session, new_doc_id)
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
) -> tuple[PolicyDocument, PolicyDocument, list[PolicyRelation], dict[str, Any]]:
    old_document, new_document, relations = await _load_pair(
        session,
        old_doc_id=old_doc_id,
        new_doc_id=new_doc_id,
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
    tokens = {
        token
        for token in tokenize(topic)
        if len(token) >= 2 and token not in GENERIC_NAME_TOKENS
    }
    title_matches = [
        document
        for document in documents
        if topic in document.title
        or any(token in document.title for token in tokens)
    ]
    matches = number_matches or title_matches
    if not matches and normalized_number:
        relation_by_evidence = await _relation_from_evidence(session, normalized_number)
        if relation_by_evidence is not None:
            old_document, new_document, relations = relation_by_evidence
            return old_document, new_document, relations
    if not matches:
        raise PolicyDiffError(f"未找到与“{topic}”匹配的政策文档")

    match_ids = {document.id for document in matches}
    relations = list(
        await session.scalars(
            select(PolicyRelation)
            .where(
                or_(
                    PolicyRelation.new_doc_id.in_(match_ids),
                    PolicyRelation.old_doc_id.in_(match_ids),
                )
            )
            .order_by(PolicyRelation.new_doc_id.desc(), PolicyRelation.id.desc())
        )
    )
    if relations:
        relation = relations[0]
        old_document = await load_document(session, relation.old_doc_id)
        new_document = await load_document(session, relation.new_doc_id)
        return old_document, new_document, relations

    if len(matches) >= 2:
        ordered = sorted(matches, key=_version_sort_key)
        return ordered[0], ordered[-1], []

    raise PolicyDiffError("找到单个文档但没有可用的版本关系，请显式传入新旧文档 ID")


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


def _group_chunks(chunks: list[PolicyChunk]) -> dict[str, ClauseEntry]:
    grouped: dict[str, ClauseEntry] = {}
    content_parts: dict[str, list[str]] = {}
    for chunk in chunks:
        clause = (chunk.clause_number or "").strip()
        normalized_clause = _normalize_clause_number(clause)
        key = (
            f"clause:{normalized_clause}"
            if normalized_clause
            else f"chunk:{chunk.chunk_index}"
        )
        content = chunk.content.strip()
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
