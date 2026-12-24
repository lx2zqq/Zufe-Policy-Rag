"""政策、通知与流程清单的幂等入库服务。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.notice import (
    NoticeSnapshot,
    ProcessChecklist,
    ProcessChecklistTombstone,
)
from app.models.policy import (
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.services.ingestion import notice_blocklist
from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.image_notices import (
    PLACEHOLDER_CONTENTS,
    image_attachment_urls,
    transcribe_image_links,
)
from app.services.ingestion.manifest_io import read_manifest
from app.services.ingestion.metadata_extractor import (
    extract_metadata,
    normalize_doc_number,
    normalize_title,
    parse_date_value,
)
from app.services.ingestion.notice_chunker import (
    ensure_notice_chunks,
    replace_notice_chunks,
)
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.ingestion.parser import parse_file, sha256_text
from app.services.ingestion.process_defaults import (
    DEFAULT_PROCESS_CHECKLISTS,
    normalize_checklist_fields,
)
from app.services.ingestion.relation_extractor import extract_relations
from app.services.ingestion.types import (
    DocumentStatus,
    IngestionStats,
    ParsedDocument,
)
from app.services.llm.deepseek import DeepSeekClient

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[4]
SOURCE_PORTALS = {"open", "zufe", "xsgl", "jwc"}
ALLOWED_PORTALS = SOURCE_PORTALS
NOTICE_PORTALS = SOURCE_PORTALS
PORTAL_BY_HOST = {
    "open.zufe.edu.cn": "open",
    "xsgl.zufe.edu.cn": "xsgl",
    "jwc.zufe.edu.cn": "jwc",
    "www.zufe.edu.cn": "zufe",
}
VALID_STATUSES = {"effective", "repealed", "pending_review"}
REVIEW_DOWNLOAD_STATUSES = {"failed", "error", "blocked", "auth_required", "skipped"}
DEFAULT_MISSING = "未在公开材料中找到"
NOTICE_MAX_AGE_DAYS = 365
CALENDAR_YEAR_RANGE_RE = re.compile(
    r"(?P<start_year>(?:19|20)\d{2})\s*[-—–－~～至]\s*(?P<end_year>(?:19|20)\d{2})"
)


def _coerce_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    return parse_date_value(value)


def _calendar_end_years(title: str | None, content: str | None) -> list[int]:
    text = "\n".join(part for part in (title, content) if part)
    return [int(match.group("end_year")) for match in CALENDAR_YEAR_RANGE_RE.finditer(text)]


def is_notice_expired(
    notice_type: str | None,
    *,
    title: str | None = None,
    content: str | None = None,
    publish_date: date | datetime | str | None = None,
    today: date | None = None,
    keep_forever: bool = False,
) -> bool:
    """按通知类型自动判定时效，供采集脚本与入库流程共用。

    - notice：发布日期超过 365 天，或年份早于当前年份 - 1；
    - calendar：标题/正文中的学年结束年份早于当前年份；
    - guide：指南类通知默认长期有效、不参与自动归档，人工显式标记仍由调用方保留；
    - 长期有效材料不参与自动归档判定。
    """

    if keep_forever:
        return False
    normalized = (notice_type or "notice").strip().lower()
    if normalized == "guide":
        return False
    current = today or date.today()
    if normalized == "notice":
        published = _coerce_date(publish_date)
        if published is None:
            return False
        return (current - published).days > NOTICE_MAX_AGE_DAYS or (
            published.year < current.year - 1
        )
    if normalized == "calendar":
        end_years = _calendar_end_years(title, content)
        if not end_years:
            return False
        latest_end_year = max(end_years)
        if latest_end_year < current.year:
            return True
        # 学年在结束年份暑期结束，9 月进入新学年后旧校历不再有效。
        return latest_end_year == current.year and current >= date(latest_end_year, 9, 1)
    return False


@dataclass(slots=True)
class _ResolvedPolicy:
    source_url: str
    source_portal: str
    title: str
    doc_number: str | None
    issue_date: date | None
    effective_date: date | None
    applicable_grades: list[str]
    applicable_student_types: list[str]
    status: DocumentStatus
    raw_text: str | None
    content_hash: str
    review_reasons: list[str]


def _text(value: Any) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _list_of_text(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _attachment_links(value: Any) -> list[Any]:
    """兼容旧 list[str] 与新 [{name, url}]，保留原格式以便渐进迁移。"""

    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    links: list[Any] = []
    seen: set[str] = set()
    for entry in value:
        if isinstance(entry, dict):
            url = _text(entry.get("url"))
            if not url or url in seen:
                continue
            seen.add(url)
            links.append({"name": _text(entry.get("name")) or "", "url": url})
            continue
        url = _text(entry)
        if not url or url in seen:
            continue
        seen.add(url)
        links.append(url)
    return links


def _portal_from_url(source_url: str | None) -> str | None:
    if not source_url:
        return None
    host = (urlparse(source_url).hostname or "").lower()
    return PORTAL_BY_HOST.get(host)


def _resolve_source_portal(item: dict[str, Any]) -> str | None:
    declared = _text(item.get("source_portal"))
    if declared in ALLOWED_PORTALS:
        return declared
    return _portal_from_url(_text(item.get("source_url")))


def _resolve_file_path(
    item: dict[str, Any],
    manifest_path: Path,
    project_root: Path,
) -> Path | None:
    raw_path = _text(item.get("file_path"))
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate
    project_candidate = project_root / candidate
    if project_candidate.exists():
        return project_candidate
    return manifest_path.parent / candidate


def _parse_datetime_value(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _datetime_equal(left: datetime | None, right: datetime | None) -> bool:
    if left is None or right is None:
        return left is right
    if left.tzinfo is None:
        left = left.replace(tzinfo=UTC)
    if right.tzinfo is None:
        right = right.replace(tzinfo=UTC)
    return left == right


def _fallback_title(item: dict[str, Any], source_url: str, file_path: Path | None) -> str:
    if file_path and file_path.stem:
        return file_path.stem
    path = urlparse(source_url).path.rstrip("/")
    return Path(path).stem or "未命名政策文档"


def _merge_reason(reasons: list[str], reason: str) -> None:
    if reason and reason not in reasons:
        reasons.append(reason)


def _apply_manifest_overrides(
    item: dict[str, Any],
    metadata: Any,
    title_fallback: str,
) -> tuple[str, str | None, date | None, date | None, list[str], list[str]]:
    title = _text(item.get("title")) or metadata.title or title_fallback
    doc_number_value = _text(item.get("doc_number")) or metadata.doc_number
    doc_number = normalize_doc_number(doc_number_value) if doc_number_value else None
    issue_raw = item.get("issue_date")
    issue_date = parse_date_value(issue_raw) if issue_raw not in (None, "") else metadata.issue_date
    effective_raw = item.get("effective_date")
    effective_date = (
        parse_date_value(effective_raw)
        if effective_raw not in (None, "")
        else metadata.effective_date
    )
    grades_override = _list_of_text(item.get("applicable_grades"))
    grades = grades_override or metadata.applicable_grades or ["all"]
    type_override = _list_of_text(item.get("applicable_student_types"))
    student_types = type_override or metadata.applicable_student_types or ["本科生"]
    return title, doc_number, issue_date, effective_date, grades, student_types


def _determine_status(
    item: dict[str, Any],
    parsed: ParsedDocument,
    title: str | None,
    doc_number: str | None,
    issue_date: date | None,
    reasons: list[str],
) -> DocumentStatus:
    if not title:
        _merge_reason(reasons, "缺少标题")
    if not doc_number:
        _merge_reason(reasons, "缺少发文文号")
    if not issue_date:
        _merge_reason(reasons, "缺少正文落款/发文日期")
    if not parsed.ok:
        _merge_reason(reasons, parsed.parse_error or "文件解析失败")
    if _text(item.get("parse_error")):
        _merge_reason(reasons, f"采集清单标记解析异常：{_text(item.get('parse_error'))}")
    if item.get("review_required"):
        _merge_reason(reasons, "采集清单标记为待人工核验")
    for reason in _list_of_text(item.get("review_reasons")):
        _merge_reason(reasons, reason)
    if _text(item.get("download_status")) in REVIEW_DOWNLOAD_STATUSES:
        _merge_reason(reasons, f"采集状态异常：{_text(item.get('download_status'))}")

    override = _text(item.get("status")) or _text(item.get("status_override"))
    if reasons:
        return "pending_review"
    if override in VALID_STATUSES:
        return override  # type: ignore[return-value]
    return "effective"


async def _find_existing_policy(
    session: AsyncSession,
    *,
    content_hash: str,
    source_url: str,
    doc_number: str | None,
    title: str,
) -> tuple[PolicyDocument | None, str | None]:
    existing = await session.scalar(
        select(PolicyDocument).where(PolicyDocument.content_hash == content_hash).limit(1)
    )
    if existing:
        return existing, "content_hash"

    existing = await session.scalar(
        select(PolicyDocument).where(PolicyDocument.source_url == source_url).limit(1)
    )
    if existing:
        return existing, "source_url"

    if doc_number:
        candidates = list(await session.scalars(select(PolicyDocument)))
        for candidate in candidates:
            if (
                candidate.doc_number
                and normalize_doc_number(candidate.doc_number) == doc_number
                and normalize_title(candidate.title) == normalize_title(title)
            ):
                return candidate, "doc_identity"
    return None, None


def _policy_fields_changed(existing: PolicyDocument, desired: dict[str, Any]) -> bool:
    for field, value in desired.items():
        if getattr(existing, field) != value:
            return True
    return False


def _has_valid_metadata(document: PolicyDocument) -> bool:
    return bool(document.title and document.doc_number and document.issue_date)


def _status_override(item: dict[str, Any]) -> str | None:
    return _text(item.get("status")) or _text(item.get("status_override"))


CHUNK_METADATA_FIELDS = (
    "doc_number",
    "status",
    "source_portal",
    "applicable_grades",
    "source_url",
)


async def _chunk_count(session: AsyncSession, document_id: int) -> int:
    count = await session.scalar(
        select(func.count(PolicyChunk.id)).where(PolicyChunk.document_id == document_id)
    )
    return int(count or 0)


async def _update_chunk_status(session: AsyncSession, document_id: int, status: str) -> None:
    chunks = list(await session.scalars(select(PolicyChunk).where(PolicyChunk.document_id == document_id)))
    for chunk in chunks:
        metadata = dict(chunk.metadata_json or {})
        if metadata.get("status") != status:
            metadata["status"] = status
            chunk.metadata_json = metadata


async def _update_chunk_metadata(session: AsyncSession, document: PolicyDocument) -> None:
    """正文未变时原地同步条款元数据，保留已有 embedding 与条款主键。"""

    chunks = list(
        await session.scalars(
            select(PolicyChunk).where(PolicyChunk.document_id == document.id)
        )
    )
    for chunk in chunks:
        metadata = dict(chunk.metadata_json or {})
        changed = False
        for key in CHUNK_METADATA_FIELDS:
            value = getattr(document, key)
            if metadata.get(key) != value:
                metadata[key] = value
                changed = True
        if changed:
            chunk.metadata_json = metadata


async def _write_chunks(
    session: AsyncSession,
    document: PolicyDocument,
    chunks: list[Any],
    stats: IngestionStats,
) -> None:
    await session.execute(delete(PolicyChunk).where(PolicyChunk.document_id == document.id))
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
        stats.chunks_written += 1


async def _upsert_policy_item(
    session: AsyncSession,
    item: dict[str, Any],
    manifest_path: Path,
    project_root: Path,
    stats: IngestionStats,
    observed_dates: dict[int, date],
) -> None:
    source_url = _text(item.get("source_url"))
    source_portal = _resolve_source_portal(item)
    if not source_url or not source_portal:
        stats.policies_failed += 1
        stats.failures.append(f"政策条目缺少合法 source_url/source_portal：{item.get('title') or '未命名'}")
        return

    file_path = _resolve_file_path(item, manifest_path, project_root)
    parsed = (
        parse_file(
            file_path,
            content_type=_text(item.get("content_type")),
            source_url=source_url,
        )
        if file_path is not None
        else ParsedDocument(parse_error="原始文件路径缺失或下载失败")
    )

    metadata = extract_metadata(
        parsed.text if parsed.ok else "",
        title_hint=_text(item.get("title")) or parsed.title,
    )
    title_fallback = _fallback_title(item, source_url, file_path)
    title, doc_number, issue_date, effective_date, grades, student_types = (
        _apply_manifest_overrides(item, metadata, title_fallback)
    )
    category = _text(item.get("category"))
    attachment_url = _text(item.get("attachment_url"))

    reasons: list[str] = []
    override = _status_override(item)
    status = _determine_status(item, parsed, title, doc_number, issue_date, reasons)

    if parsed.ok:
        content_hash = parsed.content_hash
        raw_text: str | None = parsed.text
    else:
        raw_text = None
        content_hash = sha256_text(
            "|".join(
                [
                    "INGEST_ERROR",
                    source_url,
                    title,
                    _text(item.get("parse_error")) or parsed.parse_error or "未知错误",
                    str(file_path or ""),
                ]
            )
        )

    existing, matched_by = await _find_existing_policy(
        session,
        content_hash=content_hash,
        source_url=source_url,
        doc_number=doc_number,
        title=title,
    )

    if existing is not None:
        manual_status = (
            existing.status_override
            if existing.status_override in VALID_STATUSES
            else None
        )
        if manual_status is not None:
            # 管理端手工纠正/恢复的状态优先于清单重放与自动判定。
            status = manual_status
        elif existing.status == "repealed":
            if override == "effective":
                # 人工在清单中显式纠正此前误标的废止状态。
                status = "effective"
            elif status != "repealed":
                status = "repealed"
        elif (
            existing.status == "effective"
            and status == "pending_review"
            and _has_valid_metadata(existing)
            and override in (None, "effective")
        ):
            # 旧清单缺字段时不得把已人工审核有效的文档降回待核验。
            status = "effective"
        if matched_by != "source_url" and existing.source_url:
            source_url = existing.source_url
        if _has_valid_metadata(existing):
            # 旧清单缺字段时保留库内已核验元数据，避免状态保护被后续重跑破坏。
            doc_number = doc_number or existing.doc_number
            issue_date = issue_date or existing.issue_date
            effective_date = effective_date or existing.effective_date
            category = category or existing.category
            attachment_url = attachment_url or existing.attachment_url
        if not parsed.ok and existing.raw_text:
            raw_text = existing.raw_text
            content_hash = existing.content_hash

    chunks = (
        chunk_document(
            parsed.text,
            doc_number=doc_number,
            source_portal=source_portal,
            status=status,
            applicable_grades=grades,
            source_url=source_url,
        )
        if parsed.ok
        else []
    )
    if parsed.ok and not chunks:
        _merge_reason(reasons, "未生成任何条款片段")
        status = "pending_review"

    desired = {
        "title": title,
        "doc_number": doc_number,
        "source_portal": source_portal,
        "category": category,
        "source_url": source_url,
        "attachment_url": attachment_url,
        "issue_date": issue_date,
        "effective_date": effective_date,
        "status": status,
        "applicable_grades": grades,
        "applicable_student_types": student_types,
        "raw_text": raw_text,
        "content_hash": content_hash,
    }

    listing_date = parse_date_value(item.get("listing_date"))
    if existing is None:
        document = PolicyDocument(**desired)
        session.add(document)
        await session.flush()
        if listing_date is not None:
            observed_dates[document.id] = listing_date
        if chunks:
            await _write_chunks(session, document, chunks, stats)
        stats.policies_new += 1
        return

    if listing_date is not None:
        observed_dates[existing.id] = listing_date
    existing_chunks = await _chunk_count(session, existing.id)
    content_changed = existing.content_hash != content_hash
    chunks_need_rebuild = parsed.ok and (
        content_changed or (existing_chunks == 0 and bool(chunks))
    )
    fields_changed = _policy_fields_changed(existing, desired)
    if not fields_changed and not chunks_need_rebuild:
        stats.policies_skipped += 1
        return

    for field, value in desired.items():
        setattr(existing, field, value)
    await session.flush()

    if chunks_need_rebuild:
        await _write_chunks(session, existing, chunks, stats)
    elif parsed.ok:
        # 仅元数据变化：原地更新 chunk 元数据，不删除条款、不清空向量。
        await _update_chunk_metadata(session, existing)
    else:
        await _update_chunk_status(session, existing.id, status)
    stats.policies_updated += 1


async def _transcribe_image_notice(
    title: str,
    attachment_links: list[Any],
    project_root: Path,
) -> str | None:
    """入库阶段补解析纯图片通知；失败时保持原文并记录日志。"""

    if not settings.deepseek_api_key:
        return None
    client = DeepSeekClient()
    try:
        text, _source = await transcribe_image_links(
            title,
            attachment_links,
            client=client,
            base_dir=project_root,
            allowed_dir=project_root,
        )
        logger.info("入库阶段图片多模态解析成功：%s", title)
        return text
    except Exception as exc:  # 图片解析失败不得阻塞整批入库
        logger.warning("入库阶段图片多模态解析失败 %s：%s", title, exc)
        return None
    finally:
        await client.aclose()


def _is_short_notice_content(
    content: str | None,
    title: str | None,
    notice_type: str | None,
) -> bool:
    """正文为空、与标题相同或校历过短时，视为等待图片转写的占位文本。"""

    stripped = (content or "").strip()
    if not stripped:
        return True
    if stripped == (title or "").strip() or stripped in PLACEHOLDER_CONTENTS:
        return True
    return notice_type == "calendar" and len(stripped) < 120


def _has_transcribed_notice_content(notice: NoticeSnapshot) -> bool:
    content = (notice.content or "").strip()
    if not content or content in PLACEHOLDER_CONTENTS:
        return False
    if content == (notice.title or "").strip():
        return False
    return not (notice.notice_type == "calendar" and len(content) < 120)


async def _upsert_notice_item(
    session: AsyncSession,
    item: dict[str, Any],
    manifest_path: Path,
    project_root: Path,
    stats: IngestionStats,
) -> None:
    source_url = _text(item.get("source_url"))
    source_portal = _text(item.get("source_portal"))
    notice_type = _text(item.get("notice_type"))
    title = _text(item.get("title"))
    if not source_url or not title or source_portal not in NOTICE_PORTALS:
        stats.notices_failed += 1
        stats.failures.append(f"通知条目字段不完整：{title or '未命名'}")
        return
    if notice_type not in {"notice", "guide", "calendar"}:
        stats.notices_failed += 1
        stats.failures.append(f"通知类型非法：{title}（{notice_type or '空'}）")
        return

    content = _text(item.get("content"))
    file_path = _resolve_file_path(item, manifest_path, project_root)
    if not content and file_path:
        parsed = parse_file(file_path, source_url=source_url)
        content = parsed.text if parsed.ok else None
    attachment_links = _attachment_links(item.get("attachment_links"))
    content_is_placeholder = _is_short_notice_content(content, title, notice_type)

    # 先查已有记录：清单仍只有标题占位时，保留此前图片转写出的长正文。
    existing = await session.scalar(
        select(NoticeSnapshot).where(NoticeSnapshot.source_url == source_url).limit(1)
    )
    preserve_existing_content = (
        existing is not None
        and content_is_placeholder
        and _has_transcribed_notice_content(existing)
    )
    if preserve_existing_content:
        content = existing.content
    elif content_is_placeholder and image_attachment_urls(attachment_links):
        content = await _transcribe_image_notice(
            title,
            attachment_links,
            project_root,
        ) or content
    fetched_at = _parse_datetime_value(item.get("fetched_at"))
    if fetched_at is None:
        fetched_at = datetime.now(UTC)
        stats.failures.append(f"通知缺少 fetched_at，已使用入库时间：{title}")
    content_hash = compute_notice_content_hash(title, content, attachment_links)
    publish_date = parse_date_value(item.get("publish_date"))
    pinned_value = item.get("is_pinned")
    is_pinned = (
        bool(pinned_value)
        if pinned_value is not None
        else bool(existing.is_pinned) if existing is not None else False
    )
    keep_value = item.get("keep_forever")
    if keep_value is not None:
        keep_forever = bool(keep_value)
    elif existing is not None:
        keep_forever = bool(existing.keep_forever)
    else:
        # 兼容旧版清单：历史上仅用 is_pinned 表示长期有效。
        keep_forever = is_pinned
    manifest_override_raw = item.get("is_expired_override")
    manifest_override = (
        bool(manifest_override_raw) if manifest_override_raw is not None else None
    )
    rule_expired = bool(item.get("is_expired", False)) or is_notice_expired(
        notice_type,
        title=title,
        content=content,
        publish_date=publish_date,
        keep_forever=keep_forever,
    )
    # 人工归档/恢复有效的覆盖值优先；override 为 None 时按规则自动判定归档状态。
    existing_override = existing.is_expired_override if existing is not None else None
    expired_override = (
        existing_override if existing_override is not None else manifest_override
    )
    is_expired = (
        bool(expired_override) if expired_override is not None else rule_expired
    )

    if existing is None:
        snapshot = NoticeSnapshot(
            title=title,
            source_portal=source_portal,
            notice_type=notice_type,
            source_url=source_url,
            publish_date=publish_date,
            fetched_at=fetched_at,
            content=content,
            content_hash=content_hash,
            attachment_links=attachment_links,
            is_expired=is_expired,
            is_expired_override=expired_override,
            is_pinned=is_pinned,
            keep_forever=keep_forever,
            embedding=None,
        )
        session.add(snapshot)
        await session.flush()
        await replace_notice_chunks(session, snapshot)
        stats.notices_new += 1
        stats.notice_changed_ids.append(snapshot.id)
        stats.notice_added_ids.append(snapshot.id)
        return

    title_changed = existing.title != title
    content_changed = existing.content != content
    attachment_changed = list(existing.attachment_links or []) != attachment_links
    content_hash_changed = existing.content_hash != content_hash
    changed = any(
        [
            title_changed,
            existing.source_portal != source_portal,
            existing.notice_type != notice_type,
            existing.publish_date != publish_date,
            not _datetime_equal(existing.fetched_at, fetched_at),
            content_changed,
            content_hash_changed,
            attachment_changed,
            bool(existing.is_expired) != is_expired,
            existing.is_expired_override != expired_override,
            bool(existing.is_pinned) != is_pinned,
            bool(existing.keep_forever) != keep_forever,
        ]
    )
    if not changed:
        stats.notices_skipped += 1
        return

    existing.title = title
    existing.source_portal = source_portal
    existing.notice_type = notice_type
    existing.publish_date = publish_date
    existing.fetched_at = fetched_at
    existing.content = content
    existing.content_hash = content_hash
    existing.attachment_links = attachment_links
    existing.is_expired = is_expired
    existing.is_expired_override = expired_override
    existing.is_pinned = is_pinned
    existing.keep_forever = keep_forever
    if title_changed or content_changed or attachment_changed:
        # 标题、正文或附件变化后旧切片与向量必然失配，等待索引重建重新生成。
        existing.embedding = None
        await replace_notice_chunks(session, existing)
        stats.notice_changed_ids.append(existing.id)
    stats.notices_updated += 1
    stats.notice_updated_ids.append(existing.id)


async def _sync_default_checklists(session: AsyncSession, stats: IngestionStats) -> None:
    tombstoned_names = set(
        await session.scalars(select(ProcessChecklistTombstone.process_name))
    )
    for item in DEFAULT_PROCESS_CHECKLISTS:
        process_name = item["process_name"]
        if process_name in tombstoned_names:
            stats.checklists_skipped += 1
            stats.checklists_suppressed += 1
            continue
        existing = await session.scalar(
            select(ProcessChecklist).where(ProcessChecklist.process_name == process_name)
        )
        if existing is not None:
            stats.checklists_skipped += 1
            continue
        session.add(
            ProcessChecklist(
                process_name=process_name,
                category=item.get("category"),
                steps_json=normalize_checklist_fields(item.get("steps_json")),
                source_doc_ids=[],
                source_notice_ids=[],
            )
        )
        stats.checklists_created += 1


def _document_date_hint(
    document: PolicyDocument,
    observed_dates: dict[int, date],
) -> date | None:
    return document.issue_date or document.effective_date or observed_dates.get(document.id)


def _resolve_relation_target(
    *,
    current: PolicyDocument,
    old_title: str | None,
    old_doc_number: str | None,
    by_number: dict[str, list[PolicyDocument]],
    by_title: dict[str, list[PolicyDocument]],
    observed_dates: dict[int, date],
) -> PolicyDocument | None:
    """优先按文号精确匹配；标题回退必须能证明候选版本更早且文号不冲突。"""

    number_key = normalize_doc_number(old_doc_number) if old_doc_number else None
    title_key = normalize_title(old_title) if old_title else None

    if number_key:
        candidates = list(by_number.get(number_key, []))
        if title_key:
            titled = [item for item in candidates if normalize_title(item.title) == title_key]
            if titled:
                candidates = titled
        candidates = [item for item in candidates if item.id != current.id]
        if candidates:
            return max(
                candidates,
                key=lambda item: (_document_date_hint(item, observed_dates) or date.min, item.id),
            )

    if not title_key:
        return None

    candidates = [
        item
        for item in by_title.get(title_key, [])
        if item.id != current.id
    ]
    if number_key:
        # 同名不同版时，目标自身已有文号却不等于废止条款引用的文号，必须排除。
        candidates = [
            item
            for item in candidates
            if not item.doc_number or normalize_doc_number(item.doc_number) == number_key
        ]

    current_date = _document_date_hint(current, observed_dates)
    if current_date is None:
        return None

    dated_candidates = [
        item
        for item in candidates
        if (_document_date_hint(item, observed_dates) is not None)
        and (_document_date_hint(item, observed_dates) or date.max) < current_date
    ]
    if not dated_candidates:
        return None
    return max(
        dated_candidates,
        key=lambda item: (_document_date_hint(item, observed_dates) or date.min, item.id),
    )


async def _process_relations(
    session: AsyncSession,
    stats: IngestionStats,
    observed_dates: dict[int, date],
) -> None:
    documents = list(await session.scalars(select(PolicyDocument).order_by(PolicyDocument.id)))
    by_number: dict[str, list[PolicyDocument]] = {}
    by_title: dict[str, list[PolicyDocument]] = {}
    for document in documents:
        if document.doc_number:
            by_number.setdefault(normalize_doc_number(document.doc_number), []).append(document)
        by_title.setdefault(normalize_title(document.title), []).append(document)

    repealed_ids: set[int] = set()
    tombstone_rows = await session.execute(
        select(
            PolicyRelationTombstone.new_doc_id,
            PolicyRelationTombstone.old_doc_id,
            PolicyRelationTombstone.relation_type,
        )
    )
    tombstoned_relations = {
        (int(new_id), int(old_id), str(relation_type))
        for new_id, old_id, relation_type in tombstone_rows.all()
    }
    for document in documents:
        if not document.raw_text:
            continue
        for candidate in extract_relations(document.raw_text):
            target = _resolve_relation_target(
                current=document,
                old_title=candidate.old_title,
                old_doc_number=candidate.old_doc_number,
                by_number=by_number,
                by_title=by_title,
                observed_dates=observed_dates,
            )
            if target is None:
                stats.relations_unresolved += 1
                logger.info(
                    "版本关系未匹配：%s -> %s/%s",
                    document.title,
                    candidate.old_doc_number,
                    candidate.old_title,
                )
                continue

            relation_key = (document.id, target.id, candidate.relation_type)
            if relation_key in tombstoned_relations:
                # 管理员手工删除过的关系不得被同步重放复活。
                stats.relations_suppressed += 1
                continue

            existing_relation = await session.scalar(
                select(PolicyRelation.id)
                .where(
                    PolicyRelation.new_doc_id == document.id,
                    PolicyRelation.old_doc_id == target.id,
                    PolicyRelation.relation_type == candidate.relation_type,
                )
                .limit(1)
            )
            if existing_relation is not None:
                stats.relations_existing += 1
            else:
                session.add(
                    PolicyRelation(
                        new_doc_id=document.id,
                        old_doc_id=target.id,
                        relation_type=candidate.relation_type,
                        evidence_clause=candidate.evidence_clause,
                    )
                )
                stats.relations_created += 1

            if (
                candidate.relation_type in {"repeals", "supersedes"}
                and target.status != "repealed"
                and target.status_override not in VALID_STATUSES
            ):
                target.status = "repealed"
                repealed_ids.add(target.id)
                stats.policies_marked_repealed += 1

    if repealed_ids:
        await session.flush()
        for document_id in repealed_ids:
            await _update_chunk_status(session, document_id, "repealed")


async def _populate_totals(session: AsyncSession, stats: IngestionStats) -> None:
    await session.flush()
    status_rows = await session.execute(
        select(PolicyDocument.status, func.count(PolicyDocument.id)).group_by(PolicyDocument.status)
    )
    status_counts = {status: 0 for status in ("effective", "repealed", "pending_review")}
    status_counts.update({str(status): int(count) for status, count in status_rows.all()})
    stats.status_counts = status_counts
    stats.total_chunks = int(
        await session.scalar(select(func.count(PolicyChunk.id))) or 0
    )
    stats.total_relations = int(
        await session.scalar(select(func.count(PolicyRelation.id))) or 0
    )
    stats.total_notices = int(
        await session.scalar(select(func.count(NoticeSnapshot.id))) or 0
    )


async def ingest_corpus(
    session: AsyncSession,
    *,
    policies_manifest: Path | None = None,
    notices_manifest: Path | None = None,
    project_root: Path | None = None,
    notice_source_urls: set[str] | None = None,
    notice_blocklist_path: Path | None = None,
) -> IngestionStats:
    """读取核验清单并完成幂等入库；调用方负责最终 commit。

    ``notice_source_urls`` 非 None 时仅处理集合内的通知条目，供增量同步使用。
    黑名单中的 URL 在任何模式下都不会入库，避免已删除通知复活。
    """

    root = (project_root or PROJECT_ROOT).resolve()
    stats = IngestionStats()
    observed_dates: dict[int, date] = {}

    if policies_manifest is not None:
        manifest_path = Path(policies_manifest).resolve()
        for item in read_manifest(manifest_path):
            try:
                async with session.begin_nested():
                    await _upsert_policy_item(
                        session,
                        item,
                        manifest_path,
                        root,
                        stats,
                        observed_dates,
                    )
            except Exception as exc:
                logger.exception("政策入库失败：%s", item.get("title"))
                stats.policies_failed += 1
                stats.failures.append(f"政策入库异常：{item.get('title') or '未命名'}（{exc}）")

    if notices_manifest is not None:
        manifest_path = Path(notices_manifest).resolve()
        allowed_urls = (
            {url.strip() for url in notice_source_urls if url.strip()}
            if notice_source_urls is not None
            else None
        )
        blocked_urls = notice_blocklist.read_blocked_notice_urls(notice_blocklist_path)
        for item in read_manifest(manifest_path):
            source_url = _text(item.get("source_url")) or ""
            if allowed_urls is not None and source_url not in allowed_urls:
                continue
            if source_url and source_url in blocked_urls:
                logger.info("跳过黑名单中的通知 URL：%s", source_url)
                continue
            try:
                async with session.begin_nested():
                    await _upsert_notice_item(session, item, manifest_path, root, stats)
            except Exception as exc:
                logger.exception("通知入库失败：%s", item.get("title"))
                stats.notices_failed += 1
                stats.failures.append(f"通知入库异常：{item.get('title') or '未命名'}（{exc}）")

    await _process_relations(session, stats, observed_dates)
    await _sync_default_checklists(session, stats)
    if notices_manifest is not None:
        # 存量通知可能早于切片表上线，入库后统一幂等回填。
        await ensure_notice_chunks(session)
    await _populate_totals(session, stats)
    return stats
