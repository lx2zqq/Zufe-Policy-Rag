"""管理端知识库维护、反馈审核与健康报告接口。"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_llm_clients,
    get_notice_refresh_service,
    require_admin,
)
from app.core.database import get_db
from app.core.errors import AppError
from app.models.feedback import Feedback
from app.models.notice import NoticeSnapshot
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord
from app.models.user import User
from app.schemas.admin import (
    AdminFeedbackItem,
    AdminFeedbackListResponse,
    AdminFeedbackResponse,
    AdminFeedbackUpdate,
    HealthReportResponse,
    IndexRebuildRequest,
    IndexRebuildResponse,
    NoticeRefreshRequest,
    NoticeRefreshResponse,
    NoticeUpdateRequest,
    NoticeUpdateResponse,
    PolicyChunkPreview,
    PolicyMutationResponse,
    PolicyRelationRequest,
    PolicyRelationResponse,
    PolicyUpdateRequest,
    PolicyUploadMetadata,
    PolicyUploadResponse,
)
from app.schemas.notices import NoticeListItem
from app.schemas.policies import PolicyListItem, PolicyRelationLink
from app.services.admin.notice_refresh import NoticeRefreshService
from app.services.admin.policy_admin import (
    update_policy_metadata,
    upload_policy_document,
    upsert_policy_relation,
)
from app.services.embedding.service import embed_missing
from app.services.llm import LLMClients
from app.services.llm.client import LLMError
from app.services.retrieval.bm25_index import bm25_index

router = APIRouter(prefix="/admin", tags=["管理端"])


def _document_item(document: PolicyDocument) -> PolicyListItem:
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


def _notice_item(notice: NoticeSnapshot) -> NoticeListItem:
    return NoticeListItem(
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


def _feedback_item(feedback: Feedback, question: str | None) -> AdminFeedbackItem:
    return AdminFeedbackItem(
        id=feedback.id,
        qa_record_id=feedback.qa_record_id,
        user_id=feedback.user_id,
        rating=feedback.rating,
        issue_tag=feedback.issue_tag,
        comment=feedback.comment,
        admin_status=feedback.admin_status,
        admin_note=feedback.admin_note,
        created_at=feedback.created_at,
        question=question,
    )


@router.post(
    "/policies/upload",
    response_model=PolicyUploadResponse,
    summary="上传或替换政策文档并返回解析预览",
)
async def upload_policy(
    file: UploadFile = File(...),
    metadata: str = Form(default="{}"),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> PolicyUploadResponse:
    try:
        raw_metadata = json.loads(metadata or "{}")
    except json.JSONDecodeError as exc:
        raise AppError(422, "INVALID_METADATA", "metadata 必须是合法 JSON") from exc
    if not isinstance(raw_metadata, dict):
        raise AppError(422, "INVALID_METADATA", "metadata 必须是 JSON 对象")
    try:
        upload_metadata = PolicyUploadMetadata.model_validate(raw_metadata)
    except ValidationError as exc:
        raise AppError(
            422,
            "INVALID_METADATA",
            "政策元数据校验失败",
            detail=_validation_detail(exc),
        ) from exc

    content = await file.read()
    result = await upload_policy_document(
        db,
        data=content,
        filename=file.filename or "upload.txt",
        content_type=file.content_type,
        metadata=upload_metadata,
    )
    await db.commit()
    await db.refresh(result.document)
    await bm25_index.rebuild_from_db(db)
    return PolicyUploadResponse(
        document=_document_item(result.document),
        created=result.created,
        status=result.status,
        review_reasons=result.review_reasons,
        warnings=result.warnings,
        chunk_count=result.chunk_count,
        preview=[
            PolicyChunkPreview(
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                token_count=chunk.token_count,
                chunk_index=chunk.chunk_index,
            )
            for chunk in result.preview
        ],
    )


@router.patch(
    "/policies/{doc_id}",
    response_model=PolicyMutationResponse,
    summary="编辑政策元数据",
)
async def patch_policy(
    doc_id: int,
    payload: PolicyUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> PolicyMutationResponse:
    document = await db.get(PolicyDocument, doc_id)
    if document is None:
        raise AppError(404, "POLICY_NOT_FOUND", "政策文档不存在")
    chunk_count = await update_policy_metadata(db, document=document, payload=payload)
    await db.commit()
    await db.refresh(document)
    await bm25_index.rebuild_from_db(db)
    return PolicyMutationResponse(
        document=_document_item(document),
        chunk_count=chunk_count,
        message="政策元数据已更新",
    )


@router.post(
    "/policy-relations",
    response_model=PolicyRelationResponse,
    summary="登记或修改政策版本关系",
)
async def create_policy_relation(
    payload: PolicyRelationRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> PolicyRelationResponse:
    relation, new_document, old_document = await upsert_policy_relation(
        db,
        new_doc_id=payload.new_doc_id,
        old_doc_id=payload.old_doc_id,
        relation_type=payload.relation_type,
        evidence_clause=payload.evidence_clause,
    )
    await db.commit()
    await db.refresh(relation)
    await db.refresh(old_document)
    await db.refresh(new_document)
    await bm25_index.rebuild_from_db(db)
    return PolicyRelationResponse(
        relation=PolicyRelationLink(
            id=relation.id,
            relation_type=relation.relation_type,
            new_doc_id=new_document.id,
            new_title=new_document.title,
            new_doc_number=new_document.doc_number,
            old_doc_id=old_document.id,
            old_title=old_document.title,
            old_doc_number=old_document.doc_number,
            evidence_clause=relation.evidence_clause,
        ),
        old_status=old_document.status,
        new_status=new_document.status,
        message="版本关系已保存",
    )


@router.post(
    "/index/rebuild",
    response_model=IndexRebuildResponse,
    summary="补全缺失向量并热重建 BM25 索引",
)
async def rebuild_index(
    payload: IndexRebuildRequest,
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    _: User = Depends(require_admin),
) -> IndexRebuildResponse:
    if not getattr(clients.embedding, "is_configured", False):
        raise AppError(503, "EMBEDDING_UNAVAILABLE", "智谱 Embedding 尚未配置")
    try:
        stats = await embed_missing(
            db,
            client=clients.embedding,
            batch_size=payload.batch_size,
            force=payload.force,
        )
        await db.commit()
    except LLMError as exc:
        await db.rollback()
        raise AppError(503, "EMBEDDING_FAILED", str(exc)) from exc
    await bm25_index.rebuild_from_db(db)
    return IndexRebuildResponse(
        embedded_policy_chunks=stats.policy_embedded,
        embedded_notices=stats.notice_embedded,
        skipped_empty=stats.skipped_empty,
        failed=stats.failed,
        prompt_tokens=stats.prompt_tokens,
        elapsed_seconds=round(stats.elapsed_seconds, 3),
        bm25=bm25_index.health(),
        errors=stats.errors,
    )


@router.post(
    "/notices/refresh",
    response_model=NoticeRefreshResponse,
    summary="触发白名单通知与校历快照刷新",
)
async def refresh_notices(
    payload: NoticeRefreshRequest,
    db: AsyncSession = Depends(get_db),
    service: NoticeRefreshService = Depends(get_notice_refresh_service),
    _: User = Depends(require_admin),
) -> NoticeRefreshResponse:
    result = await service.refresh(db, mode=payload.mode)
    return NoticeRefreshResponse(
        mode=result.mode,
        notices_new=result.notices_new,
        notices_updated=result.notices_updated,
        notices_skipped=result.notices_skipped,
        notices_failed=result.notices_failed,
        total_notices=result.total_notices,
        elapsed_seconds=result.elapsed_seconds,
        bm25=result.bm25,
        log_tail=result.log_tail,
    )


@router.patch(
    "/notices/{notice_id}",
    response_model=NoticeUpdateResponse,
    summary="标记通知过期或修正通知元数据",
)
async def patch_notice(
    notice_id: int,
    payload: NoticeUpdateRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> NoticeUpdateResponse:
    notice = await db.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(404, "NOTICE_NOT_FOUND", "通知快照不存在")

    embedding_cleared = False
    for field_name in payload.model_fields_set:
        value = getattr(payload, field_name)
        if field_name in {"title", "notice_type", "attachment_links", "is_expired"}:
            if value is None:
                raise AppError(422, "INVALID_NOTICE_FIELD", f"{field_name} 不能置空")
        if field_name == "content" and value != notice.content:
            notice.embedding = None
            embedding_cleared = True
        setattr(notice, field_name, value)
    await db.commit()
    await db.refresh(notice)
    await bm25_index.rebuild_from_db(db)
    return NoticeUpdateResponse(
        notice=_notice_item(notice),
        embedding_cleared=embedding_cleared,
        message="通知快照已更新",
    )


@router.get(
    "/feedbacks",
    response_model=AdminFeedbackListResponse,
    summary="分页查看学生反馈",
)
async def list_feedbacks(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    admin_status: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminFeedbackListResponse:
    conditions = []
    if admin_status:
        if admin_status not in {"pending", "reviewed", "resolved"}:
            raise AppError(422, "INVALID_ADMIN_STATUS", "反馈处理状态不合法")
        conditions.append(Feedback.admin_status == admin_status)
    count_statement = select(func.count(Feedback.id))
    if conditions:
        count_statement = count_statement.where(*conditions)
    total = int(await db.scalar(count_statement) or 0)
    statement = select(Feedback, QaRecord.question).join(
        QaRecord,
        QaRecord.id == Feedback.qa_record_id,
    )
    if conditions:
        statement = statement.where(*conditions)
    statement = (
        statement.order_by(Feedback.created_at.desc(), Feedback.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(statement)).all()
    return AdminFeedbackListResponse(
        items=[_feedback_item(feedback, question) for feedback, question in rows],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.patch(
    "/feedbacks/{id}",
    response_model=AdminFeedbackResponse,
    summary="处理学生反馈",
)
async def update_feedback(
    id: int,
    payload: AdminFeedbackUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminFeedbackResponse:
    feedback = await db.get(Feedback, id)
    if feedback is None:
        raise AppError(404, "FEEDBACK_NOT_FOUND", "反馈记录不存在")
    if "admin_status" in payload.model_fields_set and payload.admin_status is None:
        raise AppError(422, "INVALID_ADMIN_STATUS", "反馈处理状态不能置空")
    for field_name in payload.model_fields_set:
        setattr(feedback, field_name, getattr(payload, field_name))
    await db.commit()
    await db.refresh(feedback)
    record = await db.get(QaRecord, feedback.qa_record_id)
    return AdminFeedbackResponse(
        feedback=_feedback_item(feedback, record.question if record else None),
        message="反馈处理状态已更新",
    )


@router.get(
    "/health-report",
    response_model=HealthReportResponse,
    summary="知识库健康检查报告",
)
async def health_report(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> HealthReportResponse:
    pending_documents = await _count(db, PolicyDocument, PolicyDocument.status == "pending_review")
    repealed_documents = await _count(db, PolicyDocument, PolicyDocument.status == "repealed")
    expired_notices = await _count(db, NoticeSnapshot, NoticeSnapshot.is_expired.is_(True))
    missing_policy_embeddings = await _count(
        db,
        PolicyChunk,
        PolicyChunk.embedding.is_(None),
    )
    missing_notice_embeddings = await _count(
        db,
        NoticeSnapshot,
        NoticeSnapshot.embedding.is_(None),
    )
    pending_feedbacks = await _count(db, Feedback, Feedback.admin_status == "pending")
    total_chunks = await _count(db, PolicyChunk)
    total_notices = await _count(db, NoticeSnapshot)
    bm25 = bm25_index.health()
    bm25_synced = bool(
        bm25.get("status") == "ready"
        and int(bm25.get("policy_chunks", -1)) == total_chunks
        and int(bm25.get("notices", -1)) == total_notices
    )
    return HealthReportResponse(
        generated_at=datetime.now(UTC),
        pending_review_documents=pending_documents,
        repealed_documents=repealed_documents,
        expired_notices=expired_notices,
        missing_policy_embeddings=missing_policy_embeddings,
        missing_notice_embeddings=missing_notice_embeddings,
        pending_feedbacks=pending_feedbacks,
        total_policy_chunks=total_chunks,
        total_notices=total_notices,
        bm25=bm25,
        bm25_synced=bm25_synced,
    )


async def _count(db: AsyncSession, model: type, *conditions: object) -> int:
    statement = select(func.count(model.id))
    if conditions:
        statement = statement.where(*conditions)
    return int(await db.scalar(statement) or 0)


def _validation_detail(exc: ValidationError) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "metadata"
        details.append({"field": location, "message": str(error.get("msg", "取值不合法"))})
    return details
