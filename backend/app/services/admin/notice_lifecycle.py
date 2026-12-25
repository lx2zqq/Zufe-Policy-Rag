"""通知学年归档与旧通知清理。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeChunk, NoticeSnapshot, ProcessChecklist
from app.services.ingestion import notice_blocklist
from app.services.notice_academic_year import (
    academic_year_for_date,
    academic_year_start_date,
    current_academic_year,
    is_academic_year_past,
    parse_academic_year,
    resolve_notice_academic_year,
)
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)


class NoticeLifecycleError(RuntimeError):
    """学年归档或清理参数不合法。"""


@dataclass(slots=True)
class _NoticeRef:
    id: int
    title: str
    publish_date: date | None
    source_url: str


@dataclass(slots=True)
class _RolloverPlan:
    target_academic_year: str
    current_semester_start: date
    archive_before: date | None
    delete_past: bool = False
    archive_candidates: list[_NoticeRef] = field(default_factory=list)
    delete_candidates: list[_NoticeRef] = field(default_factory=list)
    referenced_candidates: list[_NoticeRef] = field(default_factory=list)
    pinned_candidates: list[_NoticeRef] = field(default_factory=list)
    deleted_chunk_count: int = 0
    protected_count: int = 0


@dataclass(slots=True)
class NoticeRolloverStats:
    """学年归档与清理结果，供 CLI、API 与测试复用。"""

    dry_run: bool
    current_semester_start: date
    archive_before: date | None
    target_academic_year: str = ""
    delete_past: bool = False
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
        if self.archive_before is not None:
            boundary_text = self.archive_before.isoformat()
        elif self.delete_past:
            boundary_text = "未设置（显式删除全部往学年普通通知）"
        else:
            boundary_text = "未设置（仅归档，不删除）"
        lines = [
            "学年通知归档与清理预览（dry-run）" if self.dry_run else "学年通知归档与清理已完成",
            f"- 当前学年：{self.target_academic_year or academic_year_for_date(self.current_semester_start)}",
            f"- 当前学年起始日：{self.current_semester_start.isoformat()}",
            f"- 历史删除截止日：{boundary_text}",
            f"- {'将归档' if self.dry_run else '已归档'}：{self.archive_count} 条",
            f"- {'将删除' if self.dry_run else '已删除'}：{self.delete_count} 条",
            f"- {'将级联清理' if self.dry_run else '已级联清理'}切片：{self.deleted_chunk_count} 条",
            f"- 长期保留跳过：{self.skipped_pinned_count} 条",
            f"- 办事清单引用跳过：{self.skipped_referenced_count} 条",
            f"- 指南/校历保护（不删除）：{self.protected_count} 条",
        ]
        if self.referenced_titles:
            lines.append("- 被办事清单引用而未删除：")
            lines.extend(f"  - {title}" for title in self.referenced_titles[:20])
        if self.pinned_titles:
            lines.append("- 长期保留而未处理：")
            lines.extend(f"  - {title}" for title in self.pinned_titles[:20])
        if self.warnings:
            lines.append("- 警告：")
            lines.extend(f"  - {message}" for message in self.warnings)
        return "\n".join(lines)


def _to_ref(notice: NoticeSnapshot) -> _NoticeRef:
    return _NoticeRef(
        id=int(notice.id),
        title=notice.title,
        publish_date=notice.publish_date,
        source_url=str(notice.source_url or ""),
    )


def _resolve_target_boundary(
    *,
    academic_year: str | None,
    current_semester_start: date | None,
    archive_before: date | None,
) -> tuple[str, date]:
    if academic_year is not None and academic_year.strip():
        normalized = academic_year.strip()
        if parse_academic_year(normalized) is None:
            raise NoticeLifecycleError("academic_year 格式必须为 YYYY-YYYY（如 2026-2027）")
        target_ay = normalized
        current_start = academic_year_start_date(target_ay)
    elif current_semester_start is not None:
        current_start = current_semester_start
        target_ay = academic_year_for_date(current_start)
    else:
        target_ay = current_academic_year()
        current_start = academic_year_start_date(target_ay)

    if archive_before is not None and archive_before >= current_start:
        raise NoticeLifecycleError("archive_before 必须早于当前学年起始日")
    return target_ay, current_start


async def _build_plan(
    session: AsyncSession,
    *,
    current_semester_start: date | None,
    archive_before: date | None,
    academic_year: str | None = None,
    archive_only: bool = False,
    delete_past: bool = False,
) -> _RolloverPlan:
    if archive_only and delete_past:
        raise NoticeLifecycleError("archive_only 与 delete_past 不能同时启用")
    target_ay, current_start = _resolve_target_boundary(
        academic_year=academic_year,
        current_semester_start=current_semester_start,
        archive_before=archive_before,
    )
    plan = _RolloverPlan(
        target_academic_year=target_ay,
        current_semester_start=current_start,
        archive_before=archive_before,
        delete_past=delete_past,
    )
    # 未显式指定删除边界且未开启 delete_past 时默认仅归档，避免误删往学年通知。
    archive_only_effective = archive_only or (
        archive_before is None and not delete_past
    )

    referenced_ids: set[int] = set()
    for checklist in await session.scalars(select(ProcessChecklist)):
        referenced_ids.update(
            int(value) for value in (checklist.source_notice_ids or [])
        )

    notices = list(
        await session.scalars(select(NoticeSnapshot).order_by(NoticeSnapshot.id))
    )
    for notice in notices:
        stored_ay = (notice.academic_year or "").strip()
        notice_ay = (
            stored_ay
            if stored_ay and parse_academic_year(stored_ay) is not None
            else resolve_notice_academic_year(
                title=notice.title,
                content=notice.content,
                publish_date=notice.publish_date,
                notice_type=notice.notice_type,
            )
        )
        # 归属学年不早于当前学年（含暑期提前发布的新学年通知与当学年校历）时一律跳过。
        if not is_academic_year_past(notice_ay, target_ay):
            continue

        notice_type = (notice.notice_type or "notice").strip().lower()
        if notice.keep_forever:
            if notice_type == "notice":
                plan.pinned_candidates.append(_to_ref(notice))
            continue

        if notice_type == "guide":
            plan.protected_count += 1
            continue

        if notice_type == "calendar":
            plan.protected_count += 1
            if not notice.is_expired:
                plan.archive_candidates.append(_to_ref(notice))
            continue

        # notice_type == "notice" 且 keep_forever=False；is_pinned 完全不豁免归档与清理。
        ref = _to_ref(notice)
        if archive_only_effective:
            if not notice.is_expired:
                plan.archive_candidates.append(ref)
        elif archive_before is not None:
            if notice.publish_date is not None and notice.publish_date < archive_before:
                if ref.id in referenced_ids:
                    plan.referenced_candidates.append(ref)
                else:
                    plan.delete_candidates.append(ref)
            elif not notice.is_expired:
                plan.archive_candidates.append(ref)
        else:
            if ref.id in referenced_ids:
                plan.referenced_candidates.append(ref)
            else:
                plan.delete_candidates.append(ref)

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
        target_academic_year=plan.target_academic_year,
        current_semester_start=plan.current_semester_start,
        archive_before=plan.archive_before,
        delete_past=plan.delete_past,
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
    academic_year: str | None = None,
    archive_only: bool = False,
    delete_past: bool = False,
) -> NoticeRolloverStats:
    """预览将归档/删除的通知数量与标题，不修改数据库。

    未显式传入 archive_before 且未开启 delete_past 时默认仅归档不删除。
    """

    plan = await _build_plan(
        session,
        current_semester_start=current_semester_start,
        archive_before=archive_before,
        academic_year=academic_year,
        archive_only=archive_only,
        delete_past=delete_past,
    )
    return _stats_from_plan(plan, dry_run=True)


async def execute_semester_rollover(
    session: AsyncSession,
    *,
    current_semester_start: date | None = None,
    archive_before: date | None = None,
    academic_year: str | None = None,
    archive_only: bool = False,
    delete_past: bool = False,
    blocklist_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> NoticeRolloverStats:
    """执行学年归档与清理，提交前同步黑名单/清单，提交后自动刷新 BM25 索引。

    未显式传入 archive_before 且未开启 delete_past 时默认仅归档不删除。
    """

    plan = await _build_plan(
        session,
        current_semester_start=current_semester_start,
        archive_before=archive_before,
        academic_year=academic_year,
        archive_only=archive_only,
        delete_past=delete_past,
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
                .values(
                    is_expired=True,
                    is_expired_override=True,
                    is_pinned=False,
                )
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
        logger.exception("学年清理后重建 BM25 索引失败")
        stats.warnings.append("通知已清理，但 BM25 索引重建失败，请稍后手动重建索引。")
        stats.warnings.append(str(exc))
    return stats
