"""管理端「政策 ↔ 通知」互转与存量政策清洗重切。

转换函数只负责事务内变更（与上传流程一致），向量化与 BM25 重建由调用方
在 commit 之后执行，避免把外部模型调用混进数据库事务。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.assistance import PolicyRule
from app.models.notice import NoticeChunk, NoticeSnapshot, ProcessChecklist
from app.models.policy import (
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.services.ingestion import notice_blocklist
from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.metadata_extractor import extract_metadata, normalize_doc_number
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.ingestion.parser import (
    parse_file,
    reflow_plain_text,
    sha256_text,
)
from app.services.notice_academic_year import resolve_notice_academic_year

logger = logging.getLogger(__name__)

SOURCE_PORTALS = {"open", "zufe", "xsgl", "jwc"}
POLICY_PORTALS = SOURCE_PORTALS
NOTICE_PORTALS = SOURCE_PORTALS
NOTICE_TYPES = {"notice", "guide", "calendar"}
POLICY_STATUSES = {"effective", "repealed", "pending_review"}


@dataclass(slots=True)
class ConversionResult:
    source_kind: str
    target_kind: str
    chunk_count: int
    source_portal: str
    source_url: str
    notice: NoticeSnapshot | None = None
    document: PolicyDocument | None = None
    migrated_checklists: list[int] = field(default_factory=list)
    # 通知转政策时写入的黑名单/清单快照，调用方提交失败时据此回滚文件。
    governance_snapshot: notice_blocklist.GovernanceFileSnapshot | None = None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _valid_attachment_url(link: Any) -> str | None:
    """附件列表兼容字符串与 {name, url}；只接受可访问的 http(s) 地址。"""

    if isinstance(link, dict):
        link = link.get("url")
    candidate = _text(link)
    if not candidate:
        return None
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return candidate


def _first_attachment_url(links: Any) -> str | None:
    if not isinstance(links, list):
        return None
    for link in links:
        candidate = _valid_attachment_url(link)
        if candidate:
            return candidate
    return None


def _resolve_target_portal(
    requested: str | None,
    *,
    source_portal: str,
    allowed: set[str],
    label: str,
) -> str:
    if requested is None:
        # 渠道已统一，互转默认原样保留源实体渠道。
        if source_portal in allowed:
            return source_portal
        raise AppError(
            422,
            "INVALID_SOURCE_PORTAL",
            f"{label}不支持下述来源：{source_portal}",
        )
    portal = requested.strip()
    if portal not in allowed:
        options = "/".join(sorted(allowed))
        raise AppError(
            422,
            "INVALID_SOURCE_PORTAL",
            f"{label}仅支持 {options}",
        )
    return portal


def _normalize_ids(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    normalized: list[int] = []
    for value in values:
        try:
            normalized.append(int(value))
        except (TypeError, ValueError):
            continue
    return normalized


async def _migrate_checklists(
    session: AsyncSession,
    *,
    from_policy_id: int | None = None,
    from_notice_id: int | None = None,
    to_policy_id: int | None = None,
    to_notice_id: int | None = None,
) -> list[int]:
    """把办事清单中的旧引用平移到转换后的实体，避免 JSON 引用死链。"""

    checklists = list(await session.scalars(select(ProcessChecklist)))
    migrated: list[int] = []
    for checklist in checklists:
        doc_ids = _normalize_ids(checklist.source_doc_ids)
        notice_ids = _normalize_ids(checklist.source_notice_ids)
        changed = False
        if from_policy_id is not None and from_policy_id in doc_ids:
            doc_ids = [item for item in doc_ids if item != from_policy_id]
            if to_notice_id is not None and to_notice_id not in notice_ids:
                notice_ids.append(to_notice_id)
            changed = True
        if from_notice_id is not None and from_notice_id in notice_ids:
            notice_ids = [item for item in notice_ids if item != from_notice_id]
            if to_policy_id is not None and to_policy_id not in doc_ids:
                doc_ids.append(to_policy_id)
            changed = True
        if changed:
            checklist.source_doc_ids = doc_ids
            checklist.source_notice_ids = notice_ids
            migrated.append(checklist.id)
    return migrated


def _normalize_clause(value: Any) -> str:
    return "".join(str(value or "").split())


async def _migrate_policy_rules(
    session: AsyncSession,
    *,
    from_policy_id: int | None = None,
    from_notice_id: int | None = None,
    target_notice: NoticeSnapshot | None = None,
    target_document: PolicyDocument | None = None,
    target_clause_numbers: set[str] | None = None,
) -> list[int]:
    """将核对规则 sources_json 中引用的实体同步平移至转换后对象。"""

    rules = list(await session.scalars(select(PolicyRule)))
    migrated: list[int] = []
    for rule in rules:
        raw_sources = list(rule.sources_json or [])
        updated_sources: list[dict[str, Any]] = []
        changed = False
        for src in raw_sources:
            if not isinstance(src, dict):
                updated_sources.append(src)
                continue
            if (
                from_policy_id is not None
                and target_notice is not None
                and src.get("kind") == "policy"
                and _normalize_ids([src.get("document_id")]) == [from_policy_id]
            ):
                migrated_src = dict(src)
                migrated_src["kind"] = "notice"
                migrated_src["notice_id"] = target_notice.id
                migrated_src["document_id"] = None
                migrated_src["title"] = target_notice.title
                migrated_src["source_url"] = target_notice.source_url
                migrated_src["content_hash"] = target_notice.content_hash
                updated_sources.append(migrated_src)
                changed = True
                continue
            if (
                from_notice_id is not None
                and target_document is not None
                and src.get("kind") == "notice"
                and _normalize_ids([src.get("notice_id")]) == [from_notice_id]
            ):
                migrated_src = dict(src)
                migrated_src["kind"] = "policy"
                migrated_src["document_id"] = target_document.id
                migrated_src["notice_id"] = None
                migrated_src["title"] = target_document.title
                migrated_src["doc_number"] = target_document.doc_number
                migrated_src["source_url"] = target_document.source_url
                migrated_src["content_hash"] = target_document.content_hash
                raw_clause = _text(src.get("clause_number"))
                if raw_clause:
                    norm_clause = _normalize_clause(raw_clause)
                    candidates = target_clause_numbers or set()
                    matched = norm_clause in candidates or any(
                        norm_clause in item or item in norm_clause
                        for item in candidates
                    )
                    if not matched:
                        migrated_src["clause_number"] = None
                updated_sources.append(migrated_src)
                changed = True
                continue
            updated_sources.append(src)
        if changed:
            rule.sources_json = updated_sources
            migrated.append(rule.id)
    return migrated


async def _policy_source_text(session: AsyncSession, policy: PolicyDocument) -> str:
    raw = (policy.raw_text or "").strip()
    if raw:
        return raw
    # 早期入库可能只有切片没有 raw_text，按切片顺序拼接还原。
    chunks = list(
        await session.scalars(
            select(PolicyChunk)
            .where(PolicyChunk.document_id == policy.id)
            .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
        )
    )
    return "\n\n".join(
        chunk.content.strip() for chunk in chunks if (chunk.content or "").strip()
    )


async def convert_policy_to_notice(
    session: AsyncSession,
    policy_id: int,
    *,
    notice_type: str = "notice",
    source_portal: str | None = None,
    source_url: str | None = None,
    is_pinned: bool = False,
    keep_forever: bool = False,
) -> ConversionResult:
    """把政策文档转为通知快照，删除政策及其切片与版本关系。"""

    policy = await session.get(PolicyDocument, policy_id)
    if policy is None:
        raise AppError(404, "POLICY_NOT_FOUND", "政策文档不存在")
    if notice_type not in NOTICE_TYPES:
        raise AppError(
            422,
            "INVALID_NOTICE_TYPE",
            "通知类型仅支持 notice/guide/calendar",
        )

    target_portal = _resolve_target_portal(
        source_portal,
        source_portal=policy.source_portal,
        allowed=NOTICE_PORTALS,
        label="通知站点",
    )
    resolved_url = (
        _text(source_url) or _text(policy.source_url) or _text(policy.attachment_url)
    )
    if not resolved_url:
        raise AppError(
            422,
            "SOURCE_URL_REQUIRED",
            "原政策缺少原文链接，请补填来源链接后再转为通知",
        )

    raw_text = await _policy_source_text(session, policy)
    content = reflow_plain_text(raw_text) if raw_text else None
    attachment_url = _text(policy.attachment_url)
    attachment_links = [attachment_url] if attachment_url else []

    conflict_id = await session.scalar(
        select(NoticeSnapshot.id)
        .where(NoticeSnapshot.source_url == resolved_url)
        .limit(1)
    )
    if conflict_id is not None:
        raise AppError(
            409,
            "NOTICE_URL_CONFLICT",
            "该来源 URL 已被其他通知使用",
        )

    notice = NoticeSnapshot(
        title=policy.title,
        source_portal=target_portal,
        notice_type=notice_type,
        source_url=resolved_url,
        publish_date=policy.issue_date,
        content=content,
        content_hash=compute_notice_content_hash(
            policy.title,
            content,
            attachment_links,
        ),
        attachment_links=attachment_links,
        academic_year=resolve_notice_academic_year(
            title=policy.title,
            content=content,
            publish_date=policy.issue_date,
            notice_type=notice_type,
        ),
        is_expired=False,
        is_pinned=is_pinned,
        keep_forever=keep_forever,
        embedding=None,
    )
    session.add(notice)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(
            409,
            "NOTICE_URL_CONFLICT",
            "该来源 URL 已被其他通知使用",
        ) from exc

    chunk_count = await replace_notice_chunks(session, notice)
    migrated = await _migrate_checklists(
        session,
        from_policy_id=policy.id,
        to_notice_id=notice.id,
    )
    await _migrate_policy_rules(
        session,
        from_policy_id=policy.id,
        target_notice=notice,
    )

    await session.execute(
        delete(PolicyChunk).where(PolicyChunk.document_id == policy.id)
    )
    await session.execute(
        delete(PolicyRelation).where(
            (PolicyRelation.new_doc_id == policy.id)
            | (PolicyRelation.old_doc_id == policy.id)
        )
    )
    await session.execute(
        delete(PolicyRelationTombstone).where(
            (PolicyRelationTombstone.new_doc_id == policy.id)
            | (PolicyRelationTombstone.old_doc_id == policy.id)
        )
    )
    await session.delete(policy)
    await session.flush()

    return ConversionResult(
        source_kind="policy",
        target_kind="notice",
        chunk_count=chunk_count,
        source_portal=target_portal,
        source_url=resolved_url,
        notice=notice,
        migrated_checklists=migrated,
    )


async def convert_notice_to_policy(
    session: AsyncSession,
    notice_id: int,
    *,
    source_portal: str | None = None,
    category: str | None = None,
    status: str | None = None,
    applicable_grades: list[str] | None = None,
    blocklist_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> ConversionResult:
    """把通知快照转为政策文档，删除通知及其切片并阻止通知同步复活。"""

    notice = await session.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(404, "NOTICE_NOT_FOUND", "通知快照不存在")
    if status is not None and status not in POLICY_STATUSES:
        raise AppError(
            422,
            "INVALID_POLICY_STATUS",
            "效力状态仅支持 effective/repealed/pending_review",
        )

    raw_content = (notice.content or "").strip()
    if not raw_content:
        raise AppError(
            422,
            "NOTICE_CONTENT_EMPTY",
            "该通知正文为空，无法转为政策",
        )

    target_portal = _resolve_target_portal(
        source_portal,
        source_portal=notice.source_portal,
        allowed=POLICY_PORTALS,
        label="政策来源站点",
    )
    notice_source_url = notice.source_url
    content = reflow_plain_text(raw_content)
    if not content:
        raise AppError(
            422,
            "NOTICE_CONTENT_EMPTY",
            "该通知正文清洗后为空，无法转为政策",
        )
    extracted = extract_metadata(content, title_hint=notice.title)
    title = (notice.title or extracted.title or "未命名政策")[:500]
    doc_number = (
        normalize_doc_number(extracted.doc_number)[:100]
        if extracted.doc_number
        else None
    )
    final_status = status or extracted.status
    if final_status not in POLICY_STATUSES:
        raise AppError(
            422,
            "INVALID_POLICY_STATUS",
            "效力状态仅支持 effective/repealed/pending_review",
        )
    grades = [
        item.strip()
        for item in (applicable_grades or extracted.applicable_grades or ["all"])
        if item.strip()
    ] or ["all"]
    student_types = extracted.applicable_student_types or ["本科生"]
    attachment_url = _first_attachment_url(notice.attachment_links)
    content_hash = sha256_text(content)

    conflict_id = await session.scalar(
        select(PolicyDocument.id)
        .where(PolicyDocument.content_hash == content_hash)
        .limit(1)
    )
    if conflict_id is not None:
        raise AppError(
            409,
            "POLICY_CONTENT_EXISTS",
            f"已存在相同正文的政策文档（#{conflict_id}），请先核对后重试",
        )

    chunks = chunk_document(
        content,
        doc_number=doc_number,
        source_portal=target_portal,
        status=final_status,
        applicable_grades=grades,
        source_url=notice_source_url,
    )
    if not chunks:
        raise AppError(
            422,
            "NOTICE_CONTENT_EMPTY",
            "该通知正文未生成有效条款，无法转为政策",
        )
    document = PolicyDocument(
        title=title,
        doc_number=doc_number,
        source_portal=target_portal,
        category=_text(category),
        source_url=notice_source_url,
        attachment_url=attachment_url,
        issue_date=notice.publish_date,
        effective_date=extracted.effective_date,
        status=final_status,
        applicable_grades=grades,
        applicable_student_types=student_types,
        raw_text=content,
        content_hash=content_hash,
        status_override=final_status if status is not None else None,
    )
    session.add(document)
    await session.flush()

    for chunk in chunks:
        session.add(
            PolicyChunk(
                document_id=document.id,
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                token_count=chunk.token_count,
                chunk_index=chunk.chunk_index,
                embedding=None,
                metadata_json=chunk.metadata_json,
            )
        )
    await session.flush()

    migrated = await _migrate_checklists(
        session,
        from_notice_id=notice.id,
        to_policy_id=document.id,
    )
    target_clause_numbers = {
        _normalize_clause(chunk.clause_number)
        for chunk in chunks
        if _normalize_clause(chunk.clause_number)
    }
    await _migrate_policy_rules(
        session,
        from_notice_id=notice.id,
        target_document=document,
        target_clause_numbers=target_clause_numbers,
    )
    await session.execute(
        delete(NoticeChunk).where(NoticeChunk.notice_id == notice.id)
    )
    await session.delete(notice)
    await session.flush()
    try:
        governance_snapshot = notice_blocklist.block_and_remove_notice_urls(
            {notice_source_url},
            blocklist_path=blocklist_path,
            manifest_path=manifest_path,
        )
    except OSError as exc:
        raise AppError(
            500,
            "NOTICE_GOVERNANCE_FAILED",
            "更新通知黑名单或核验清单失败，请稍后重试",
        ) from exc

    return ConversionResult(
        source_kind="notice",
        target_kind="policy",
        chunk_count=len(chunks),
        source_portal=target_portal,
        source_url=notice_source_url,
        document=document,
        migrated_checklists=migrated,
        governance_snapshot=governance_snapshot,
    )


async def _replace_policy_chunks(
    session: AsyncSession,
    document: PolicyDocument,
    text: str,
) -> int:
    chunks = chunk_document(
        text,
        doc_number=document.doc_number,
        source_portal=document.source_portal,
        status=document.status,
        applicable_grades=list(document.applicable_grades or []),
        source_url=document.source_url,
    )
    await session.execute(
        delete(PolicyChunk).where(PolicyChunk.document_id == document.id)
    )
    for chunk in chunks:
        session.add(
            PolicyChunk(
                document_id=document.id,
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                token_count=chunk.token_count,
                chunk_index=chunk.chunk_index,
                embedding=None,
                metadata_json=chunk.metadata_json,
            )
        )
    await session.flush()
    return len(chunks)


async def _content_hash_conflict(
    session: AsyncSession,
    *,
    content_hash: str,
    document_id: int,
) -> bool:
    conflict = await session.scalar(
        select(PolicyDocument.id)
        .where(
            PolicyDocument.content_hash == content_hash,
            PolicyDocument.id != document_id,
        )
        .limit(1)
    )
    return conflict is not None


async def rechunk_policy_document(
    session: AsyncSession,
    document: PolicyDocument,
) -> int:
    """对存量 raw_text 做段落重排并重建切片；无正文时保持原样。"""

    raw = (document.raw_text or "").strip()
    if not raw:
        return 0

    cleaned = reflow_plain_text(raw)
    if not cleaned:
        return 0
    document.raw_text = cleaned
    new_hash = sha256_text(cleaned)
    if new_hash != document.content_hash and not await _content_hash_conflict(
        session,
        content_hash=new_hash,
        document_id=document.id,
    ):
        document.content_hash = new_hash
    return await _replace_policy_chunks(session, document, cleaned)


async def reparse_policy_from_file(
    session: AsyncSession,
    document: PolicyDocument,
    file_path: Path,
    *,
    content_type: str | None = None,
) -> int:
    """用本地原始文件重新解析单篇政策，仅更新正文、哈希与切片。"""

    parsed = parse_file(
        file_path,
        content_type=content_type,
        source_url=document.source_url,
    )
    if not parsed.ok:
        raise AppError(
            422,
            "POLICY_PARSE_FAILED",
            f"政策文件解析失败：{parsed.parse_error or '未知错误'}",
        )
    if await _content_hash_conflict(
        session,
        content_hash=parsed.content_hash,
        document_id=document.id,
    ):
        raise AppError(
            409,
            "POLICY_CONTENT_CONFLICT",
            "重新解析出的正文与其他政策重复，已跳过",
        )

    document.raw_text = parsed.text
    document.content_hash = parsed.content_hash
    return await _replace_policy_chunks(session, document, parsed.text)
