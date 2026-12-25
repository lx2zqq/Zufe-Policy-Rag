"""时效通知、校历与办事流程查询接口。"""

from __future__ import annotations

import math
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_optional_current_user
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
from app.services.ingestion.process_defaults import (
    is_complete_checklist,
    normalize_checklist_fields,
)
from app.services.notice_academic_year import (
    academic_year_start_date,
    current_academic_year,
)
from app.services.student_audience import (
    crop_process_fields,
    document_applies_to_audience,
    notice_title_applies_to_audience,
    resolve_student_audience,
)

router = APIRouter(tags=["通知与流程"])

NoticeType = Literal["notice", "guide", "calendar"]


@router.get(
    "/notices",
    response_model=NoticeListResponse,
    summary="查询时效通知与校历快照",
)
async def list_notices(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    notice_type: NoticeType | None = Query(default=None),
    exclude_calendar: bool = Query(default=False),
    only_active: bool = Query(default=True),
    semester_only: bool | None = Query(
        default=None,
        description="兼容旧调用方保留；归档口径已统一为学年边界 + keep_forever。",
    ),
    expired_only: bool = Query(default=False),
    academic_year: str | None = Query(default=None, max_length=20),
    source_portal: SourcePortal | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=200),
    locate_notice_id: int | None = Query(default=None, ge=1),
    sort_by: Literal["publish_date", "fetched_at"] = Query(default="publish_date"),
    db: AsyncSession = Depends(get_db),
    _current_user: User | None = Depends(get_optional_current_user),
) -> NoticeListResponse:
    del semester_only  # 彻底移除学期二次截断与 is_pinned 绕过过滤的历史逻辑。
    active_condition = or_(
        NoticeSnapshot.is_expired.is_(False),
        NoticeSnapshot.keep_forever.is_(True),
    )
    archived_condition = and_(
        NoticeSnapshot.is_expired.is_(True),
        NoticeSnapshot.keep_forever.is_(False),
    )
    conditions = []
    if notice_type:
        conditions.append(NoticeSnapshot.notice_type == notice_type)
    elif exclude_calendar:
        conditions.append(NoticeSnapshot.notice_type != "calendar")
    if expired_only:
        # 往期归档视图与检索归档口径完全合一：仅含已归档且非长期保留的通知。
        conditions.append(archived_condition)
    elif only_active:
        # 活跃视图与 BM25 / 向量检索完全合一：未归档 ∪ 长期保留。
        conditions.append(active_condition)
    if academic_year and academic_year.strip():
        conditions.append(NoticeSnapshot.academic_year == academic_year.strip())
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
            case((archived_condition, 1), else_=0),
            NoticeSnapshot.is_pinned.desc(),
            NoticeSnapshot.publish_date.desc().nulls_last(),
            NoticeSnapshot.id.desc(),
        )
    if locate_notice_id is not None and total > 0:
        ranked_stmt = select(
            NoticeSnapshot.id.label("notice_id"),
            func.row_number().over(order_by=order_by).label("rn"),
        )
        if conditions:
            ranked_stmt = ranked_stmt.where(*conditions)
        ranked_subq = ranked_stmt.subquery()
        row_num = await db.scalar(
            select(ranked_subq.c.rn).where(ranked_subq.c.notice_id == locate_notice_id)
        )
        if row_num is not None:
            page = (int(row_num) - 1) // page_size + 1
    notices = list(
        await db.scalars(
            base.order_by(*order_by)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    active_ay = current_academic_year()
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
                academic_year=notice.academic_year,
                is_expired=notice.is_expired,
                is_pinned=notice.is_pinned,
                keep_forever=notice.keep_forever,
            )
            for notice in notices
        ],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
        semester_start_date=(
            academic_year_start_date(active_ay)
            if only_active and not expired_only
            else None
        ),
        current_academic_year=(
            active_ay if only_active and not expired_only else None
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
    is_admin = _current_user is not None and _current_user.role == "admin"
    if not is_admin:
        # 与政策库隔离策略一致：学生与游客只看到已核验完整的办事清单。
        checklists = [
            checklist
            for checklist in checklists
            if is_complete_checklist(checklist.steps_json)
        ]
    student_audience = (
        None
        if is_admin or _current_user is None
        else resolve_student_audience(_current_user.student_type)
    )
    return await build_process_checklist_items(
        db,
        checklists,
        student_audience=student_audience,
    )


def _filter_doc_links(
    source_doc_ids: list[int],
    doc_titles: dict[int, str],
    doc_meta: dict[int, tuple[list[str], str | None]],
    audience: str,
) -> tuple[list[int], list[ProcessSourceLink]]:
    links = [
        ProcessSourceLink(id=doc_id, title=doc_titles[doc_id])
        for doc_id in source_doc_ids
        if doc_id in doc_titles
    ]
    kept_links = [
        link
        for link in links
        if document_applies_to_audience(
            link.title,
            doc_meta.get(link.id, ([], None))[0],
            doc_meta.get(link.id, ([], None))[1],
            audience,
        )
    ]
    # 过滤后若来源被裁空，回退保留原值，避免事项丢失政策依据。
    if links and not kept_links:
        kept_links = links
    kept_ids = {link.id for link in kept_links}
    known_ids = set(doc_titles)
    kept_source_ids = [
        doc_id
        for doc_id in source_doc_ids
        if doc_id in kept_ids or doc_id not in known_ids
    ]
    return kept_source_ids, kept_links


def _filter_notice_links(
    source_notice_ids: list[int],
    notice_titles: dict[int, str],
    audience: str,
) -> tuple[list[int], list[ProcessSourceLink]]:
    links = [
        ProcessSourceLink(id=notice_id, title=notice_titles[notice_id])
        for notice_id in source_notice_ids
        if notice_id in notice_titles
    ]
    kept_links = [
        link
        for link in links
        if notice_title_applies_to_audience(link.title, audience)
    ]
    if links and not kept_links:
        kept_links = links
    kept_ids = {link.id for link in kept_links}
    known_ids = set(notice_titles)
    kept_source_ids = [
        notice_id
        for notice_id in source_notice_ids
        if notice_id in kept_ids or notice_id not in known_ids
    ]
    return kept_source_ids, kept_links


async def build_process_checklist_items(
    db: AsyncSession,
    checklists: list[ProcessChecklist],
    *,
    student_audience: str | None = None,
) -> list[ProcessChecklistItem]:
    """批量补充来源文档与通知标题，并可选用学生身份裁剪内容。"""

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
    doc_meta: dict[int, tuple[list[str], str | None]] = {}
    if doc_ids:
        rows = await db.execute(
            select(
                PolicyDocument.id,
                PolicyDocument.title,
                PolicyDocument.applicable_student_types,
                PolicyDocument.category,
            ).where(PolicyDocument.id.in_(doc_ids))
        )
        for doc_id, title, student_types, category in rows.all():
            doc_titles[int(doc_id)] = title
            doc_meta[int(doc_id)] = (list(student_types or []), category)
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
        fields = normalize_checklist_fields(checklist.steps_json)
        source_docs = [
            ProcessSourceLink(id=doc_id, title=doc_titles[doc_id])
            for doc_id in source_doc_ids
            if doc_id in doc_titles
        ]
        source_notices = [
            ProcessSourceLink(id=notice_id, title=notice_titles[notice_id])
            for notice_id in source_notice_ids
            if notice_id in notice_titles
        ]
        if student_audience is not None:
            fields = crop_process_fields(fields, student_audience)
            source_doc_ids, source_docs = _filter_doc_links(
                source_doc_ids,
                doc_titles,
                doc_meta,
                student_audience,
            )
            source_notice_ids, source_notices = _filter_notice_links(
                source_notice_ids,
                notice_titles,
                student_audience,
            )
        items.append(
            ProcessChecklistItem(
                id=checklist.id,
                process_name=checklist.process_name,
                category=checklist.category,
                steps=fields,
                source_doc_ids=source_doc_ids,
                source_notice_ids=source_notice_ids,
                source_docs=source_docs,
                source_notices=source_notices,
                updated_at=checklist.updated_at,
            )
        )
    return items
