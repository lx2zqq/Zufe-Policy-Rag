"""时效通知、校历与办事流程查询接口。"""

from __future__ import annotations

import math
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.user import User
from app.schemas.notices import (
    NoticeListItem,
    NoticeListResponse,
    ProcessChecklistItem,
)
from app.services.ingestion.process_defaults import normalize_checklist_fields

router = APIRouter(tags=["通知与流程"])

NoticeType = Literal["notice", "guide", "calendar"]
SourcePortal = Literal["xsgl", "jwc"]


@router.get(
    "/notices",
    response_model=NoticeListResponse,
    summary="查询时效通知、办事指南与校历快照",
)
async def list_notices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    notice_type: NoticeType | None = Query(default=None),
    only_active: bool = Query(default=True),
    source_portal: SourcePortal | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=200),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> NoticeListResponse:
    conditions = []
    if notice_type:
        conditions.append(NoticeSnapshot.notice_type == notice_type)
    if only_active:
        conditions.append(NoticeSnapshot.is_expired.is_(False))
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
    notices = list(
        await db.scalars(
            base.order_by(
                NoticeSnapshot.is_expired,
                NoticeSnapshot.publish_date.desc(),
                NoticeSnapshot.id.desc(),
            )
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
            )
            for notice in notices
        ],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.get(
    "/processes",
    response_model=list[ProcessChecklistItem],
    summary="查询结构化办事流程清单",
)
async def list_processes(
    category: str | None = Query(default=None, max_length=100),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
) -> list[ProcessChecklistItem]:
    statement = select(ProcessChecklist).order_by(ProcessChecklist.category, ProcessChecklist.id)
    if category and category.strip():
        statement = statement.where(ProcessChecklist.category == category.strip())
    checklists = list(await db.scalars(statement))
    return [
        ProcessChecklistItem(
            id=checklist.id,
            process_name=checklist.process_name,
            category=checklist.category,
            steps=normalize_checklist_fields(checklist.steps_json),
            source_doc_ids=list(checklist.source_doc_ids or []),
            source_notice_ids=list(checklist.source_notice_ids or []),
            updated_at=checklist.updated_at,
        )
        for checklist in checklists
    ]
