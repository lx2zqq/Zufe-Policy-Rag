"""通知学期归档与旧通知清理。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.notice import NoticeChunk, NoticeSnapshot, ProcessChecklist
from app.services.ingestion import notice_blocklist
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)


class NoticeLifecycleError(RuntimeError):
    """学期清理参数不合法。"""


@dataclass(slots=True)
class _NoticeRef:
    id: int
    title: str
    publish_date: date | None
    source_url: str


@dataclass(slots=True)
class _RolloverPlan:
    current_semester_start: date
    archive_before: date | None
    archive_candidates: list[_NoticeRef] = field(default_factory=list)
    delete_candidates: list[_NoticeRef] = field(default_factory=list)
    referenced_candidates: list[_NoticeRef] = field(default_factory=list)
    pinned_candidates: list[_NoticeRef] = field(default_factory=list)
    deleted_chunk_count: int = 0
    protected_count: int = 0


@dataclass(slots=True)
class NoticeRolloverStats:
    """学期清理结果，供 CLI、API 与测试复用。"""

    dry_run: bool
    current_semester_start: date
    archive_before: date | None
    archive_count: int = 0
    delete_count: int = 0
    deleted_chunk_count: int = 0
    skipped_pinned_count: int = 0
    skipped_referenced_count: int = 0
    protected_count: int = 0
    archived_titles: list[str] = field(default_factory=list)
    deleted_titles: list[str] = field(default_factory=list)
    referenced_titles: list[str] = field(default_factory=list)
    pinned_titles: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    bm25: dict[str, Any] | None = None

    def render_report(self) -> str:
        lines = [
            "学期通知清理预览（dry-run）" if self.dry_run else "学期通知清理已完成",
            f"- 本学期起始日：{self.current_semester_start.isoformat()}",
            f"- 上学期归档起始日：{self.archive_before.isoformat() if self.archive_before else '未设置（仅保留本学期）'}",
            f"- {'将归档' if self.dry_run else '已归档'}：{self.archive_count} 条",
            f"- {'将删除' if self.dry_run else '已删除'}：{self.delete_count} 条",
            f"- {'将级联清理' if self.dry_run else '已级联清理'}切片：{self.deleted_chunk_count} 条",
            f"- 长期有效跳过：{self.skipped_pinned_count} 条",
            f"- 办事清单引用跳过：{self.skipped_referenced_count} 条",
            f"- 通知/校历保护：{self.protected_count} 条",
        ]
        if self.referenced_titles:
            lines.append("- 被办事清单引用而未删除：")
            lines.extend(f"  - {title}" for title in self.referenced_titles[:20])
        if self.pinned_titles:
            lines.append("- 长期有效而未处理：")
            lines.extend(f"  - {title}" for title in self.pinned_titles[:20])
        if self.warnings:
            lines.append("- 警告：")
            lines.extend(f"  - {message}" for message in self.warnings)
        return "\n".join(lines)


async def _load_notice_refs(
    session: AsyncSession,
    *conditions: Any,
) -> list[_NoticeRef]:
    rows = (
        await session.execute(
            select(
                NoticeSnapshot.id,
                NoticeSnapshot.title,
                NoticeSnapshot.publish_date,
                NoticeSnapshot.source_url,
            ).where(*conditions)
        )
    ).all()
    return [
        _NoticeRef(
            id=int(notice_id),
            title=title,
            publish_date=publish_date,
            source_url=str(source_url or ""),
        )
        for notice_id, title, publish_date, source_url in rows
    ]


async def _build_plan(
    session: AsyncSession,
    *,
    current_semester_start: date | None,
    archive_before: date | None,
) -> _RolloverPlan:
    current_start = current_semester_start or settings.notice_semester_start_date
    if archive_before is not None and archive_before >= current_start:
        raise NoticeLifecycleError("archive_before 必须早于当前学期起始日")

    deletion_cutoff = archive_before or current_start
    plan = _RolloverPlan(
        current_semester_start=current_start,
        archive_before=archive_before,
    )

    if archive_before is not None:
        plan.archive_candidates = await _load_notice_refs(
            session,
            NoticeSnapshot.notice_type == "notice",
            NoticeSnapshot.keep_forever.is_(False),
            NoticeSnapshot.is_expired.is_(False),
            NoticeSnapshot.publish_date.is_not(None),
            NoticeSnapshot.publish_date >= archive_before,
            NoticeSnapshot.publish_date < current_start,
        )

    delete_candidates = await _load_notice_refs(
        session,
        NoticeSnapshot.notice_type == "notice",
        NoticeSnapshot.keep_forever.is_(False),
        NoticeSnapshot.publish_date.is_not(None),
        NoticeSnapshot.publish_date < deletion_cutoff,
    )

    referenced_ids: set[int] = set()
    for checklist in await session.scalars(select(ProcessChecklist)):
        referenced_ids.update(
            int(value) for value in (checklist.source_notice_ids or [])
        )
    plan.referenced_candidates = [
        notice for notice in delete_candidates if notice.id in referenced_ids
    ]
    plan.delete_candidates = [
        notice for notice in delete_candidates if notice.id not in referenced_ids
    ]

    plan.pinned_candidates = await _load_notice_refs(
        session,
        NoticeSnapshot.notice_type == "notice",
        NoticeSnapshot.keep_forever.is_(True),
        NoticeSnapshot.publish_date.is_not(None),
        NoticeSnapshot.publish_date < current_start,
    )
    plan.protected_count = int(
        await session.scalar(
            select(func.count(NoticeSnapshot.id)).where(
                NoticeSnapshot.notice_type.in_(("guide", "calendar")),
                NoticeSnapshot.publish_date.is_not(None),
                NoticeSnapshot.publish_date < current_start,
            )
        )
        or 0
    )

    delete_ids = [notice.id for notice in plan.delete_candidates]
    if delete_ids:
        plan.deleted_chunk_count = int(
            await session.scalar(
                select(func.count(NoticeChunk.id)).where(
                    NoticeChunk.notice_id.in_(delete_ids)
                )
            )
            or 0
        )
    return plan


def _stats_from_plan(plan: _RolloverPlan, *, dry_run: bool) -> NoticeRolloverStats:
    return NoticeRolloverStats(
        dry_run=dry_run,
        current_semester_start=plan.current_semester_start,
        archive_before=plan.archive_before,
        archive_count=len(plan.archive_candidates),
        delete_count=len(plan.delete_candidates),
        deleted_chunk_count=plan.deleted_chunk_count,
        skipped_pinned_count=len(plan.pinned_candidates),
        skipped_referenced_count=len(plan.referenced_candidates),
        protected_count=plan.protected_count,
        archived_titles=[notice.title for notice in plan.archive_candidates],
        deleted_titles=[notice.title for notice in plan.delete_candidates],
        referenced_titles=[notice.title for notice in plan.referenced_candidates],
        pinned_titles=[notice.title for notice in plan.pinned_candidates],
    )


async def preview_semester_rollover(
    session: AsyncSession,
    *,
    current_semester_start: date | None = None,
    archive_before: date | None = None,
) -> NoticeRolloverStats:
    """预览将归档/删除的通知数量与标题，不修改数据库。"""

    plan = await _build_plan(
        session,
        current_semester_start=current_semester_start,
        archive_before=archive_before,
    )
    return _stats_from_plan(plan, dry_run=True)


async def execute_semester_rollover(
    session: AsyncSession,
    *,
    current_semester_start: date | None = None,
    archive_before: date | None = None,
    blocklist_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> NoticeRolloverStats:
    """执行归档与删除，提交前同步黑名单/清单，提交后自动刷新 BM25 索引。"""

    plan = await _build_plan(
        session,
        current_semester_start=current_semester_start,
        archive_before=archive_before,
    )
    stats = _stats_from_plan(plan, dry_run=False)

    archive_ids = [notice.id for notice in plan.archive_candidates]
    delete_ids = [notice.id for notice in plan.delete_candidates]
    deleted_urls = {notice.source_url for notice in plan.delete_candidates if notice.source_url}
    snapshot: notice_blocklist.GovernanceFileSnapshot | None = None
    try:
        if archive_ids:
            await session.execute(
                update(NoticeSnapshot)
                .where(NoticeSnapshot.id.in_(archive_ids))
                .values(is_expired=True, is_expired_override=True)
            )
        if delete_ids:
            await session.execute(
                delete(NoticeChunk).where(NoticeChunk.notice_id.in_(delete_ids))
            )
            await session.execute(
                delete(NoticeSnapshot).where(NoticeSnapshot.id.in_(delete_ids))
            )
        if deleted_urls:
            snapshot = notice_blocklist.block_and_remove_notice_urls(
                deleted_urls,
                blocklist_path=blocklist_path,
                manifest_path=manifest_path,
            )
        await session.commit()
    except Exception:
        await session.rollback()
        if snapshot is not None:
            snapshot.restore()
        raise

    try:
        await bm25_index.rebuild_from_db(session)
        stats.bm25 = bm25_index.health()
    except Exception as exc:  # 索引刷新失败不回滚已提交的清理结果
        logger.exception("学期清理后重建 BM25 索引失败")
        stats.warnings.append("通知已清理，但 BM25 索引重建失败，请稍后手动重建索引。")
        stats.warnings.append(str(exc))
    return stats
