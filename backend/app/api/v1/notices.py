"""时效通知、校历与办事流程查询接口。"""

from __future__ import annotations

import math
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_optional_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyDocument
from app.models.user import User
from app.schemas.notices import (
    NoticeListItem,
    NoticeListResponse,
    ProcessChecklistItem,
    ProcessSourceLink,
    SourcePortal,
)
from app.services.ingestion.process_defaults import normalize_checklist_fields

router = APIRouter(tags=["通知与流程"])

NoticeType = Literal["notice", "guide", "calendar"]


@router.get(
    "/notices",
    response_model=NoticeListResponse,
    summary="查询时效通知、办事指南与校历快照",
)
async def list_notices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    notice_type: NoticeType | None = Query(default=None),
    exclude_calendar: bool = Query(default=False),
    only_active: bool = Query(default=True),
    semester_only: bool = Query(default=True),
    source_portal: SourcePortal | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=200),
    sort_by: Literal["publish_date", "fetched_at"] = Query(default="publish_date"),
    db: AsyncSession = Depends(get_db),
    _current_user: User | None = Depends(get_optional_current_user),
) -> NoticeListResponse:
    conditions = []
    if notice_type:
        conditions.append(NoticeSnapshot.notice_type == notice_type)
    elif exclude_calendar:
        conditions.append(NoticeSnapshot.notice_type != "calendar")
    if only_active:
        conditions.append(NoticeSnapshot.is_expired.is_(False))
    if semester_only:
        # notice 按学期截断；指南与校历属于长期材料，不受发布日期限制。
        conditions.append(
            or_(
                NoticeSnapshot.notice_type.in_(("guide", "calendar")),
                NoticeSnapshot.publish_date.is_(None),
                NoticeSnapshot.publish_date >= settings.notice_semester_start_date,
            )
        )
    if source_portal:
        conditions.append(NoticeSnapshot.source_portal == source_portal)
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        conditions.append(
            or_(
                NoticeSnapshot.title.ilike(pattern),
                NoticeSnapshot.content.ilike(pattern),
            )
        )

    base = select(NoticeSnapshot)
    count_statement = select(func.count(NoticeSnapshot.id))
    if conditions:
        base = base.where(*conditions)
        count_statement = count_statement.where(*conditions)
    total = int(await db.scalar(count_statement) or 0)
    if sort_by == "fetched_at":
        order_by = (NoticeSnapshot.fetched_at.desc(), NoticeSnapshot.id.desc())
    else:
        order_by = (
            NoticeSnapshot.is_expired,
            NoticeSnapshot.publish_date.desc().nulls_last(),
            NoticeSnapshot.id.desc(),
        )
    notices = list(
        await db.scalars(
            base.order_by(*order_by)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return NoticeListResponse(
        items=[
            NoticeListItem(
                id=notice.id,
                title=notice.title,
                source_portal=notice.source_portal,
                notice_type=notice.notice_type,
                source_url=notice.source_url,
                publish_date=notice.publish_date,
                fetched_at=notice.fetched_at,
                content=notice.content,
                attachment_links=list(notice.attachment_links or []),
                is_expired=notice.is_expired,
                is_pinned=notice.is_pinned,
            )
            for notice in notices
        ],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
        semester_start_date=(
            settings.notice_semester_start_date if semester_only else None
        ),
    )


@router.get(
    "/processes",
    response_model=list[ProcessChecklistItem],
    summary="查询结构化办事流程清单",
)
async def list_processes(
    category: str | None = Query(default=None, max_length=100),
    db: AsyncSession = Depends(get_db),
    _current_user: User | None = Depends(get_optional_current_user),
) -> list[ProcessChecklistItem]:
    statement = select(ProcessChecklist).order_by(ProcessChecklist.category, ProcessChecklist.id)
    if category and category.strip():
        statement = statement.where(ProcessChecklist.category == category.strip())
    checklists = list(await db.scalars(statement))
    return await build_process_checklist_items(db, checklists)


async def build_process_checklist_items(
    db: AsyncSession,
    checklists: list[ProcessChecklist],
) -> list[ProcessChecklistItem]:
    """批量补充来源文档与通知标题，避免逐条查询。"""

    doc_ids = sorted(
        {
            int(item)
            for checklist in checklists
            for item in (checklist.source_doc_ids or [])
        }
    )
    notice_ids = sorted(
        {
            int(item)
            for checklist in checklists
            for item in (checklist.source_notice_ids or [])
        }
    )
    doc_titles: dict[int, str] = {}
    if doc_ids:
        rows = await db.execute(
            select(PolicyDocument.id, PolicyDocument.title).where(
                PolicyDocument.id.in_(doc_ids)
            )
        )
        doc_titles = {int(doc_id): title for doc_id, title in rows.all()}
    notice_titles: dict[int, str] = {}
    if notice_ids:
        rows = await db.execute(
            select(NoticeSnapshot.id, NoticeSnapshot.title).where(
                NoticeSnapshot.id.in_(notice_ids)
            )
        )
        notice_titles = {int(notice_id): title for notice_id, title in rows.all()}

    items: list[ProcessChecklistItem] = []
    for checklist in checklists:
        source_doc_ids = [int(item) for item in (checklist.source_doc_ids or [])]
        source_notice_ids = [int(item) for item in (checklist.source_notice_ids or [])]
        items.append(
            ProcessChecklistItem(
                id=checklist.id,
                process_name=checklist.process_name,
                category=checklist.category,
                steps=normalize_checklist_fields(checklist.steps_json),
                source_doc_ids=source_doc_ids,
                source_notice_ids=source_notice_ids,
                source_docs=[
                    ProcessSourceLink(id=doc_id, title=doc_titles[doc_id])
                    for doc_id in source_doc_ids
                    if doc_id in doc_titles
                ],
                source_notices=[
                    ProcessSourceLink(id=notice_id, title=notice_titles[notice_id])
                    for notice_id in source_notice_ids
                    if notice_id in notice_titles
                ],
                updated_at=checklist.updated_at,
            )
        )
    return items
