"""政策库浏览、详情与版本对比接口。"""

from __future__ import annotations

import math
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_optional_current_user
from app.core.database import get_db
from app.core.errors import AppError
from app.models.policy import PolicyChunk, PolicyDocument, PolicyRelation
from app.models.user import User
from app.schemas.policies import (
    ClauseDiffItem,
    PolicyChunkItem,
    PolicyCompareResponse,
    PolicyDetailResponse,
    PolicyListItem,
    PolicyListResponse,
    PolicyMetaResponse,
    PolicyRelationLink,
    SourcePortal,
)
from app.services.policy_diff import (
    PolicyDiffArgumentError,
    PolicyDiffError,
    compare_policy_ids,
)

router = APIRouter(prefix="/policies", tags=["政策库"])

PolicyStatus = Literal["effective", "repealed", "pending_review"]

# 显式状态权重，避免字符串字母序把 repealed 排在 pending_review/effective 之前。
_STATUS_ORDER = case(
    (PolicyDocument.status == "effective", 0),
    (PolicyDocument.status == "pending_review", 1),
    (PolicyDocument.status == "repealed", 2),
    else_=3,
)
_POLICY_LIST_ORDER = (
    _STATUS_ORDER,
    PolicyDocument.issue_date.desc().nulls_last(),
    PolicyDocument.id.desc(),
)


def _is_admin(current_user: User | None) -> bool:
    return current_user is not None and current_user.role == "admin"


def _policy_item(document: PolicyDocument) -> PolicyListItem:
    return PolicyListItem(
        id=document.id,
        title=document.title,
        doc_number=document.doc_number,
        source_portal=document.source_portal,
        category=document.category,
        source_url=document.source_url,
        attachment_url=document.attachment_url,
        issue_date=document.issue_date,
        effective_date=document.effective_date,
        status=document.status,
        applicable_grades=list(document.applicable_grades or []),
        applicable_student_types=list(document.applicable_student_types or []),
        created_at=document.created_at,
    )


@router.get("", response_model=PolicyListResponse, summary="分页浏览与搜索政策")
async def list_policies(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    category: str | None = Query(default=None, max_length=100),
    uncategorized: bool = Query(default=False),
    status: PolicyStatus | None = Query(default=None),
    source_portal: SourcePortal | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=200),
    locate_doc_id: int | None = Query(default=None, gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> PolicyListResponse:
    conditions = []
    if not _is_admin(current_user):
        conditions.append(PolicyDocument.status != "pending_review")
    if uncategorized:
        # 未分类筛选优先于 category，便于管理端集中清理缺失分类的文档。
        conditions.append(
            or_(PolicyDocument.category.is_(None), PolicyDocument.category == "")
        )
    elif category:
        conditions.append(PolicyDocument.category == category.strip())
    if status:
        conditions.append(PolicyDocument.status == status)
    if source_portal:
        conditions.append(PolicyDocument.source_portal == source_portal)
    if keyword and keyword.strip():
        pattern = f"%{keyword.strip()}%"
        conditions.append(
            or_(
                PolicyDocument.title.ilike(pattern),
                PolicyDocument.doc_number.ilike(pattern),
                PolicyDocument.category.ilike(pattern),
            )
        )

    base = select(PolicyDocument)
    count_statement = select(func.count(PolicyDocument.id))
    if conditions:
        base = base.where(*conditions)
        count_statement = count_statement.where(*conditions)
    total = int(await db.scalar(count_statement) or 0)

    if locate_doc_id is not None and total > 0:
        ranked_stmt = select(
            PolicyDocument.id.label("doc_id"),
            func.row_number().over(order_by=_POLICY_LIST_ORDER).label("rn"),
        )
        if conditions:
            ranked_stmt = ranked_stmt.where(*conditions)
        ranked_subq = ranked_stmt.subquery()
        row_num = await db.scalar(
            select(ranked_subq.c.rn).where(ranked_subq.c.doc_id == locate_doc_id)
        )
        if row_num is not None:
            page = (int(row_num) - 1) // page_size + 1

    documents = list(
        await db.scalars(
            base.order_by(*_POLICY_LIST_ORDER)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    return PolicyListResponse(
        items=[_policy_item(document) for document in documents],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.get(
    "/meta",
    response_model=PolicyMetaResponse,
    summary="获取政策库分类全集与版本对比清单",
)
async def get_policy_meta(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> PolicyMetaResponse:
    is_admin = _is_admin(current_user)
    # 分类必须基于全表去重，不能依赖列表接口的分页结果，否则会截断。
    category_stmt = (
        select(PolicyDocument.category)
        .where(
            PolicyDocument.category.is_not(None),
            PolicyDocument.category != "",
        )
        .distinct()
        .order_by(PolicyDocument.category)
    )
    if not is_admin:
        category_stmt = category_stmt.where(PolicyDocument.status != "pending_review")
    category_values = await db.scalars(category_stmt)
    categories = [category for category in category_values if category]

    relations = list(
        await db.scalars(
            select(PolicyRelation).order_by(
                PolicyRelation.new_doc_id.desc(),
                PolicyRelation.id.desc(),
            )
        )
    )
    document_ids = {
        doc_id
        for relation in relations
        for doc_id in (relation.new_doc_id, relation.old_doc_id)
    }
    # 只取元数据字段，避免把整表 raw_text 拉进内存；无关系时跳过查询。
    document_map: dict[int, PolicyDocument] = {}
    if document_ids:
        documents_stmt = (
            select(PolicyDocument)
            .options(defer(PolicyDocument.raw_text))
            .where(PolicyDocument.id.in_(document_ids))
        )
        if not is_admin:
            documents_stmt = documents_stmt.where(PolicyDocument.status != "pending_review")
        documents = list(await db.scalars(documents_stmt))
        document_map = {document.id: document for document in documents}

    return PolicyMetaResponse(
        categories=categories,
        # _relation_links 会自动跳过任一端文档不可见或已不存在的失效关系。
        compare_pairs=_relation_links(relations, document_map),
    )


@router.get(
    "/compare",
    response_model=PolicyCompareResponse,
    summary="条款级对比两份政策版本",
)
async def compare_policies(
    old_doc_id: int = Query(gt=0),
    new_doc_id: int = Query(gt=0),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> PolicyCompareResponse:
    try:
        old_document, new_document, relations, diff = await compare_policy_ids(
            db,
            old_doc_id=old_doc_id,
            new_doc_id=new_doc_id,
            include_pending=_is_admin(current_user),
        )
    except PolicyDiffArgumentError as exc:
        # 参数错误不应伪装成 404，便于前端区分“传参错误”和“文档不存在”。
        raise AppError(422, "INVALID_POLICY_COMPARE", str(exc)) from exc
    except PolicyDiffError as exc:
        raise AppError(404, "POLICY_NOT_FOUND", str(exc)) from exc

    documents = {old_document.id: old_document, new_document.id: new_document}
    return PolicyCompareResponse(
        old_document=_policy_item(old_document),
        new_document=_policy_item(new_document),
        relations=_relation_links(relations, documents),
        added=[ClauseDiffItem.model_validate(item) for item in diff["added"]],
        removed=[ClauseDiffItem.model_validate(item) for item in diff["removed"]],
        changed=[ClauseDiffItem.model_validate(item) for item in diff["changed"]],
        unchanged_count=diff["unchanged_count"],
        old_clause_count=diff["old_clause_count"],
        new_clause_count=diff["new_clause_count"],
    )


@router.get(
    "/{doc_id}",
    response_model=PolicyDetailResponse,
    summary="查看政策详情、条款与版本关系链",
)
async def get_policy(
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
) -> PolicyDetailResponse:
    is_admin = _is_admin(current_user)
    document = await db.get(
        PolicyDocument,
        doc_id,
        options=[defer(PolicyDocument.raw_text)],
    )
    if document is None or (not is_admin and document.status == "pending_review"):
        raise AppError(404, "POLICY_NOT_FOUND", "政策文档不存在")

    chunks = list(
        await db.scalars(
            select(PolicyChunk)
            .where(PolicyChunk.document_id == document.id)
            .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
        )
    )
    all_relations = list(await db.scalars(select(PolicyRelation).order_by(PolicyRelation.id)))
    connected_ids = _connected_document_ids(document.id, all_relations)
    # 只按关系链中的 ID 查询文档，避免把整表 raw_text 拉进内存。
    connected_stmt = (
        select(PolicyDocument)
        .options(defer(PolicyDocument.raw_text))
        .where(PolicyDocument.id.in_(connected_ids))
        .order_by(PolicyDocument.id)
    )
    if not is_admin:
        connected_stmt = connected_stmt.where(PolicyDocument.status != "pending_review")
    connected_documents = list(await db.scalars(connected_stmt))
    document_map = {item.id: item for item in connected_documents}
    document_map.setdefault(document.id, document)
    visible_relations = [
        relation
        for relation in all_relations
        if relation.new_doc_id in document_map and relation.old_doc_id in document_map
    ]
    visible_connected_ids = set(_connected_document_ids(document.id, visible_relations))
    visible_documents = [
        item for item in connected_documents if item.id in visible_connected_ids
    ]
    related_relations = [
        relation
        for relation in visible_relations
        if relation.new_doc_id in visible_connected_ids
        and relation.old_doc_id in visible_connected_ids
    ]
    return PolicyDetailResponse(
        document=_policy_item(document),
        chunks=[
            PolicyChunkItem(
                id=chunk.id,
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                token_count=chunk.token_count,
                chunk_index=chunk.chunk_index,
                metadata=dict(chunk.metadata_json or {}),
            )
            for chunk in chunks
        ],
        relations=_relation_links(related_relations, document_map),
        version_chain=[_policy_item(item) for item in visible_documents],
    )


def _relation_links(
    relations: list[PolicyRelation],
    documents: dict[int, PolicyDocument],
) -> list[PolicyRelationLink]:
    links: list[PolicyRelationLink] = []
    for relation in relations:
        new_document = documents.get(relation.new_doc_id)
        old_document = documents.get(relation.old_doc_id)
        if new_document is None or old_document is None:
            continue
        links.append(
            PolicyRelationLink(
                id=relation.id,
                relation_type=relation.relation_type,
                new_doc_id=new_document.id,
                new_title=new_document.title,
                new_doc_number=new_document.doc_number,
                old_doc_id=old_document.id,
                old_title=old_document.title,
                old_doc_number=old_document.doc_number,
                evidence_clause=relation.evidence_clause,
            )
        )
    return links


def _connected_document_ids(
    start_id: int,
    relations: list[PolicyRelation],
) -> list[int]:
    adjacency: dict[int, set[int]] = {}
    for relation in relations:
        adjacency.setdefault(relation.new_doc_id, set()).add(relation.old_doc_id)
        adjacency.setdefault(relation.old_doc_id, set()).add(relation.new_doc_id)
    visited = {start_id}
    queue = [start_id]
    while queue:
        current = queue.pop(0)
        for neighbor in adjacency.get(current, set()):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    return sorted(visited)
