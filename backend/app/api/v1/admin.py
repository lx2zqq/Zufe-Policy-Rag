"""管理端知识库维护、反馈审核与健康报告接口。"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.api.deps import (
    get_llm_clients,
    get_notice_blocklist_path,
    get_notice_manifest_path,
    get_notice_refresh_service,
    get_notice_sync_service,
    require_admin,
)
from app.api.v1.notices import build_process_checklist_items
from app.core.config import PROJECT_ROOT, settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import hash_password
from app.models.feedback import Feedback
from app.models.notice import (
    NoticeChunk,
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
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.schemas.admin import (
    AdminFeedbackItem,
    AdminFeedbackListResponse,
    AdminFeedbackResponse,
    AdminFeedbackUpdate,
    AdminPasswordResetRequest,
    AdminPasswordResetResponse,
    AdminUserItem,
    AdminUserListResponse,
    AdminUserResponse,
    AdminUserUpdateRequest,
    ContentConversionResponse,
    HealthReportResponse,
    ImportPreviewResponse,
    ImportPreviewUrlRequest,
    IndexRebuildRequest,
    IndexRebuildResponse,
    NoticeAuthSessionRequest,
    NoticeCreateRequest,
    NoticeImageParseResponse,
    NoticeRefreshRequest,
    NoticeRefreshResponse,
    NoticeSemesterRolloverRequest,
    NoticeSemesterRolloverResponse,
    NoticeSyncRequest,
    NoticeSyncSourcesRequest,
    NoticeSyncStatusResponse,
    NoticeToPolicyRequest,
    NoticeUpdateRequest,
    NoticeUpdateResponse,
    PolicyChunkPreview,
    PolicyMutationResponse,
    PolicyRechunkRequest,
    PolicyRechunkResponse,
    PolicyRelationAdminItem,
    PolicyRelationListResponse,
    PolicyRelationRequest,
    PolicyRelationResponse,
    PolicyToNoticeRequest,
    PolicyUpdateRequest,
    PolicyUploadMetadata,
    PolicyUploadResponse,
    ProcessChecklistCreate,
    ProcessChecklistUpdate,
)
from app.schemas.notices import (
    NoticeAttachmentInput,
    NoticeListItem,
    ProcessChecklistItem,
)
from app.schemas.policies import PolicyListItem, PolicyRelationLink
from app.services.admin.content_conversion import (
    convert_notice_to_policy,
    convert_policy_to_notice,
    rechunk_policy_document,
)
from app.services.admin.notice_lifecycle import (
    NoticeLifecycleError,
    execute_semester_rollover,
    preview_semester_rollover,
)
from app.services.admin.notice_refresh import NoticeRefreshService
from app.services.admin.policy_admin import (
    MAX_UPLOAD_BYTES,
    update_policy_metadata,
    upload_policy_document,
    upsert_policy_relation,
)
from app.services.admin.url_import import (
    ImportTarget,
    preview_file_import,
    preview_url_import,
)
from app.services.embedding.service import (
    embed_document_chunks,
    embed_missing,
    embed_notice_snapshots,
)
from app.services.ingestion import notice_blocklist
from app.services.ingestion.image_notices import parse_image_notices
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.ingestion.notice_sync import (
    NoticeSyncError,
    NoticeSyncInProgressError,
    NoticeSyncService,
    NoticeSyncState,
    next_scheduled_at,
)
from app.services.ingestion.process_defaults import (
    CHECKLIST_KEYS,
    STEP_MODE_KEY,
    normalize_checklist_fields,
)
from app.services.ingestion.zufe_auth import (
    ZufeAuthError,
    parse_auth_session_input,
    resolve_auth_state_path,
    verify_zufe_cookies,
)
from app.services.llm import LLMClients
from app.services.llm.client import LLMError
from app.services.notice_academic_year import (
    current_academic_year,
    resolve_notice_academic_year,
)
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["管理端"])


async def _read_upload_limited(file: UploadFile, *, limit: int) -> bytes:
    """按 1MB 分块读取，超限立即中止，避免整文件进内存。"""

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise AppError(413, "FILE_TOO_LARGE", "上传文件超过大小限制")
        chunks.append(chunk)
    return b"".join(chunks)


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
        academic_year=notice.academic_year,
        is_expired=notice.is_expired,
        is_pinned=notice.is_pinned,
        keep_forever=notice.keep_forever,
    )


_NOTICE_UPDATE_FIELD_LABELS = {
    "title": "通知标题",
    "notice_type": "通知类型",
    "source_portal": "来源渠道",
    "source_url": "来源链接",
    "attachment_links": "附件链接",
    "is_expired": "归档状态",
    "is_pinned": "置顶状态",
    "keep_forever": "长期有效标记",
}


def _admin_user_item(
    user: User,
    *,
    session_count: int = 0,
    qa_count: int = 0,
) -> AdminUserItem:
    return AdminUserItem(
        id=user.id,
        username=user.username,
        role=user.role,
        grade=user.grade,
        student_type=user.student_type,
        is_active=user.is_active,
        created_at=user.created_at,
        session_count=int(session_count),
        qa_count=int(qa_count),
    )


async def _user_activity_counts(
    db: AsyncSession,
    user_ids: list[int],
) -> tuple[dict[int, int], dict[int, int]]:
    if not user_ids:
        return {}, {}
    session_rows = (
        await db.execute(
            select(QaSession.user_id, func.count(QaSession.id))
            .where(QaSession.user_id.in_(user_ids))
            .group_by(QaSession.user_id)
        )
    ).all()
    qa_rows = (
        await db.execute(
            select(QaSession.user_id, func.count(QaRecord.id))
            .join(QaRecord, QaRecord.session_id == QaSession.id)
            .where(QaSession.user_id.in_(user_ids))
            .group_by(QaSession.user_id)
        )
    ).all()
    return (
        {int(user_id): int(count) for user_id, count in session_rows},
        {int(user_id): int(count) for user_id, count in qa_rows},
    )


def _feedback_item(
    feedback: Feedback,
    question: str | None,
    *,
    answer: str | None = None,
    username: str | None = None,
) -> AdminFeedbackItem:
    return AdminFeedbackItem(
        id=feedback.id,
        qa_record_id=feedback.qa_record_id,
        user_id=feedback.user_id,
        username=username,
        rating=feedback.rating,
        issue_tag=feedback.issue_tag,
        comment=feedback.comment,
        admin_status=feedback.admin_status,
        admin_note=feedback.admin_note,
        created_at=feedback.created_at,
        question=question,
        answer=answer,
    )


@router.post(
    "/import/preview-url",
    response_model=ImportPreviewResponse,
    summary="抓取官方网页并自动提取政策/通知预填信息",
)
async def preview_import_from_url(
    payload: ImportPreviewUrlRequest,
    _: User = Depends(require_admin),
) -> ImportPreviewResponse:
    result = await preview_url_import(payload.url, target=payload.target)
    return ImportPreviewResponse(**asdict(result))


@router.post(
    "/import/preview-file",
    response_model=ImportPreviewResponse,
    summary="解析上传文件并返回政策/通知预填信息（不落库）",
)
async def preview_import_from_file(
    file: UploadFile = File(...),
    target: ImportTarget = Form(default="notice"),
    _: User = Depends(require_admin),
) -> ImportPreviewResponse:
    content = await _read_upload_limited(file, limit=MAX_UPLOAD_BYTES)
    result = preview_file_import(
        content,
        filename=file.filename or "upload.txt",
        content_type=file.content_type,
        target=target,
    )
    return ImportPreviewResponse(**asdict(result))


@router.post(
    "/policies/upload",
    response_model=PolicyUploadResponse,
    summary="上传或替换政策文档并返回解析预览",
)
async def upload_policy(
    file: UploadFile = File(...),
    metadata: str = Form(default="{}"),
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    _: User = Depends(require_admin),
) -> PolicyUploadResponse:
    try:
        raw_metadata = json.loads(metadata or "{}")
    except json.JSONDecodeError as exc:
        raise AppError(
            422,
            "INVALID_METADATA",
            "元数据格式不正确，请检查后重试",
        ) from exc
    if not isinstance(raw_metadata, dict):
        raise AppError(422, "INVALID_METADATA", "元数据格式不正确，应为对象结构")
    try:
        upload_metadata = PolicyUploadMetadata.model_validate(raw_metadata)
    except ValidationError as exc:
        raise AppError(
            422,
            "INVALID_METADATA",
            "政策元数据校验失败",
            detail=_validation_detail(exc),
        ) from exc

    content = await _read_upload_limited(file, limit=MAX_UPLOAD_BYTES)
    try:
        result = await upload_policy_document(
            db,
            data=content,
            filename=file.filename or "upload.txt",
            content_type=file.content_type,
            metadata=upload_metadata,
        )
        await db.commit()
    except IntegrityError as exc:
        # 并发上传同一 content_hash/doc_number 时由数据库唯一约束兜底。
        await db.rollback()
        logger.warning("政策上传触发唯一约束冲突 filename=%s", file.filename)
        raise AppError(
            409,
            "POLICY_CONFLICT",
            "政策文档与现有记录冲突，请检查文号或内容是否重复",
        ) from exc
    document_id = result.document.id
    document = await db.get(PolicyDocument, document_id)
    if document is None:
        raise AppError(500, "POLICY_UPLOAD_FAILED", "政策文档入库后读取失败")

    warnings = list(result.warnings)
    embedded_chunks = 0
    if getattr(clients.embedding, "is_configured", False):
        try:
            embedding_stats = await embed_document_chunks(
                db,
                client=clients.embedding,
                document_id=document_id,
            )
            embedded_chunks = embedding_stats.policy_embedded
            if embedding_stats.failed:
                warnings.append(
                    f"自动向量化部分失败：{embedding_stats.failed} 个条款未写入向量。"
                )
        except Exception:
            await db.rollback()
            logger.exception("政策上传后自动向量化失败 document_id=%s", document_id)
            warnings.append(
                "政策已入库，但自动向量化失败；请稍后通过索引重建重试。"
            )
        document = await db.get(PolicyDocument, document_id)
        if document is None:
            raise AppError(500, "POLICY_UPLOAD_FAILED", "政策文档入库后读取失败")

    await bm25_index.rebuild_from_db(db)
    return PolicyUploadResponse(
        document=_document_item(document),
        created=result.created,
        status=result.status,
        review_reasons=result.review_reasons,
        warnings=warnings,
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
        embedded_chunks=embedded_chunks,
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


@router.delete(
    "/policies/{doc_id}",
    status_code=204,
    summary="删除政策文档并级联清理条款与版本关系",
)
async def delete_policy(
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    document = await db.get(PolicyDocument, doc_id)
    if document is None:
        raise AppError(404, "POLICY_NOT_FOUND", "政策文档不存在")
    await db.execute(delete(PolicyChunk).where(PolicyChunk.document_id == doc_id))
    await db.execute(
        delete(PolicyRelation).where(
            or_(
                PolicyRelation.new_doc_id == doc_id,
                PolicyRelation.old_doc_id == doc_id,
            )
        )
    )
    await db.execute(
        delete(PolicyRelationTombstone).where(
            or_(
                PolicyRelationTombstone.new_doc_id == doc_id,
                PolicyRelationTombstone.old_doc_id == doc_id,
            )
        )
    )
    checklists = list(await db.scalars(select(ProcessChecklist)))
    for checklist in checklists:
        current_ids = list(checklist.source_doc_ids or [])
        filtered_ids = [
            value
            for value in current_ids
            if _as_int(value) != doc_id
        ]
        if len(filtered_ids) != len(current_ids):
            # 重新赋值以触发 JSON 列变更追踪，避免留下悬空引用。
            checklist.source_doc_ids = filtered_ids
    await db.delete(document)
    await db.commit()
    await bm25_index.rebuild_from_db(db)
    return Response(status_code=204)


@router.post(
    "/policies/{policy_id}/convert-to-notice",
    response_model=ContentConversionResponse,
    summary="将政策文档一键转为通知快照",
)
async def convert_policy_to_notice_endpoint(
    policy_id: int,
    payload: PolicyToNoticeRequest,
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    _: User = Depends(require_admin),
) -> ContentConversionResponse:
    result = await convert_policy_to_notice(
        db,
        policy_id,
        notice_type=payload.notice_type,
        source_portal=payload.source_portal,
        source_url=payload.source_url,
        is_pinned=payload.is_pinned,
        keep_forever=payload.keep_forever,
    )
    notice_id = result.notice.id if result.notice is not None else None
    if notice_id is None:
        raise AppError(500, "POLICY_CONVERSION_FAILED", "政策转换后未生成通知快照")
    await db.commit()

    warnings: list[str] = []
    if getattr(clients.embedding, "is_configured", False):
        try:
            stats = await embed_notice_snapshots(
                db,
                client=clients.embedding,
                notice_ids=[notice_id],
            )
            if stats.failed:
                warnings.append(
                    f"通知已生成，但 {stats.failed} 条切片向量化失败。"
                )
        except Exception:
            await db.rollback()
            logger.exception("政策转通知后向量化失败 notice_id=%s", notice_id)
            warnings.append(
                "通知已生成，但自动向量化失败；请稍后通过索引重建重试。"
            )

    await bm25_index.rebuild_from_db(db)
    notice = await db.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(500, "POLICY_CONVERSION_FAILED", "转换后的通知读取失败")
    await db.refresh(notice)
    return ContentConversionResponse(
        source_kind="policy",
        target_kind="notice",
        notice=_notice_item(notice),
        document=None,
        chunk_count=result.chunk_count,
        source_portal=result.source_portal,
        migrated_checklists=result.migrated_checklists,
        message="政策已转为通知快照",
        warnings=warnings,
    )


@router.post(
    "/notices/{notice_id}/convert-to-policy",
    response_model=ContentConversionResponse,
    summary="将通知快照一键转为政策文档",
)
async def convert_notice_to_policy_endpoint(
    notice_id: int,
    payload: NoticeToPolicyRequest,
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    blocklist_path: Path = Depends(get_notice_blocklist_path),
    manifest_path: Path = Depends(get_notice_manifest_path),
    _: User = Depends(require_admin),
) -> ContentConversionResponse:
    result = await convert_notice_to_policy(
        db,
        notice_id,
        source_portal=payload.source_portal,
        category=payload.category,
        status=payload.status,
        applicable_grades=payload.applicable_grades,
        blocklist_path=blocklist_path,
        manifest_path=manifest_path,
    )
    document_id = result.document.id if result.document is not None else None
    if document_id is None:
        if result.governance_snapshot is not None:
            result.governance_snapshot.restore()
        raise AppError(500, "NOTICE_CONVERSION_FAILED", "通知转换后未生成政策文档")
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        if result.governance_snapshot is not None:
            result.governance_snapshot.restore()
        raise

    warnings: list[str] = []
    if getattr(clients.embedding, "is_configured", False):
        try:
            stats = await embed_document_chunks(
                db,
                client=clients.embedding,
                document_id=document_id,
            )
            if stats.failed:
                warnings.append(
                    f"政策已生成，但 {stats.failed} 条条款向量化失败。"
                )
        except Exception:
            await db.rollback()
            logger.exception("通知转政策后向量化失败 document_id=%s", document_id)
            warnings.append(
                "政策已生成，但自动向量化失败；请稍后通过索引重建重试。"
            )

    await bm25_index.rebuild_from_db(db)
    document = await db.get(PolicyDocument, document_id)
    if document is None:
        raise AppError(500, "NOTICE_CONVERSION_FAILED", "转换后的政策读取失败")
    await db.refresh(document)
    return ContentConversionResponse(
        source_kind="notice",
        target_kind="policy",
        notice=None,
        document=_document_item(document),
        chunk_count=result.chunk_count,
        source_portal=result.source_portal,
        migrated_checklists=result.migrated_checklists,
        message="通知已转为政策文档",
        warnings=warnings,
    )


@router.post(
    "/policies/rechunk",
    response_model=PolicyRechunkResponse,
    summary="对存量政策重新清洗正文并重建条款切片",
)
async def rechunk_policies(
    payload: PolicyRechunkRequest,
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    _: User = Depends(require_admin),
) -> PolicyRechunkResponse:
    if payload.policy_id is not None:
        exists = await db.scalar(
            select(PolicyDocument.id).where(PolicyDocument.id == payload.policy_id)
        )
        if exists is None:
            raise AppError(404, "POLICY_NOT_FOUND", "政策文档不存在")
        candidate_ids = [int(exists)]
    else:
        candidate_ids = [
            int(doc_id)
            for doc_id in await db.scalars(
                select(PolicyDocument.id).order_by(PolicyDocument.id)
            )
        ]

    warnings: list[str] = []
    targets: list[tuple[int, int]] = []
    skipped = 0
    for doc_id in candidate_ids:
        document = await db.get(PolicyDocument, doc_id)
        if document is None:
            continue
        if not (document.raw_text or "").strip():
            skipped += 1
            continue
        try:
            chunk_count = await rechunk_policy_document(db, document)
            # 按篇提交，防止全量重切中途异常丢弃已完成文档的切分成果。
            await db.commit()
            targets.append((doc_id, chunk_count))
        except Exception:
            await db.rollback()
            logger.exception("政策重切失败 policy_id=%s", doc_id)
            warnings.append(f"政策 #{doc_id} 重切失败，已保留原切片。")

    if skipped:
        warnings.append(f"已跳过 {skipped} 篇没有正文的政策。")
    if not targets:
        return PolicyRechunkResponse(
            policy_ids=[],
            chunk_count=0,
            embedded_chunks=0,
            message="没有可重新切分的政策正文",
            warnings=warnings,
        )

    policy_ids = [policy_id for policy_id, _ in targets]
    chunk_count = sum(count for _, count in targets)

    embedded_chunks = 0
    if getattr(clients.embedding, "is_configured", False):
        for policy_id in policy_ids:
            try:
                stats = await embed_document_chunks(
                    db,
                    client=clients.embedding,
                    document_id=policy_id,
                )
                embedded_chunks += stats.policy_embedded
                if stats.failed:
                    warnings.append(
                        f"政策 #{policy_id} 有 {stats.failed} 条切片向量化失败。"
                    )
            except Exception:
                await db.rollback()
                logger.exception("政策重切后向量化失败 policy_id=%s", policy_id)
                warnings.append(
                    f"政策 #{policy_id} 向量化失败；请稍后通过索引重建重试。"
                )

    await bm25_index.rebuild_from_db(db)
    message = (
        "政策正文已重新清洗并切分"
        if payload.policy_id is not None
        else f"已重新切分 {len(policy_ids)} 篇政策"
    )
    return PolicyRechunkResponse(
        policy_ids=policy_ids,
        chunk_count=chunk_count,
        embedded_chunks=embedded_chunks,
        message=message,
        warnings=warnings,
    )


@router.post(
    "/processes",
    response_model=ProcessChecklistItem,
    summary="新增办事流程清单",
)
async def create_process(
    payload: ProcessChecklistCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProcessChecklistItem:
    await _ensure_process_name_available(db, payload.process_name)
    fields = normalize_checklist_fields(
        {
            **{key: getattr(payload, key) for key in CHECKLIST_KEYS},
            STEP_MODE_KEY: payload.steps_mode,
        }
    )
    checklist = ProcessChecklist(
        process_name=payload.process_name,
        category=payload.category,
        steps_json=fields,
        source_doc_ids=_unique_ids(payload.source_doc_ids),
        source_notice_ids=_unique_ids(payload.source_notice_ids),
    )
    db.add(checklist)
    # 管理员手工重新创建同名流程时解除此前的删除墓碑。
    await _clear_process_tombstone(db, payload.process_name)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(409, "PROCESS_EXISTS", "该流程名称已存在") from exc
    await db.refresh(checklist)
    return (await build_process_checklist_items(db, [checklist]))[0]


@router.patch(
    "/processes/{process_id}",
    response_model=ProcessChecklistItem,
    summary="编辑办事流程清单",
)
async def update_process(
    process_id: int,
    payload: ProcessChecklistUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> ProcessChecklistItem:
    checklist = await db.get(ProcessChecklist, process_id)
    if checklist is None:
        raise AppError(404, "PROCESS_NOT_FOUND", "办事流程清单不存在")

    fields_set = payload.model_fields_set
    if "process_name" in fields_set:
        if payload.process_name is None:
            raise AppError(422, "INVALID_PROCESS_NAME", "流程名称不能置空")
        await _ensure_process_name_available(
            db,
            payload.process_name,
            exclude_id=process_id,
        )
        previous_name = checklist.process_name
        if payload.process_name != previous_name:
            # 改名后保留旧名墓碑，避免同步重放把默认清单的旧名称重建出来。
            await _add_process_tombstone(db, previous_name)
            await _clear_process_tombstone(db, payload.process_name)
        checklist.process_name = payload.process_name
    if "category" in fields_set:
        checklist.category = payload.category
    if any(key in fields_set for key in (*CHECKLIST_KEYS, STEP_MODE_KEY)):
        fields = normalize_checklist_fields(checklist.steps_json)
        for key in CHECKLIST_KEYS:
            if key in fields_set:
                fields[key] = getattr(payload, key)
        if STEP_MODE_KEY in fields_set:
            if payload.steps_mode is None:
                fields.pop(STEP_MODE_KEY, None)
            else:
                fields[STEP_MODE_KEY] = payload.steps_mode
        checklist.steps_json = normalize_checklist_fields(fields)
    if "source_doc_ids" in fields_set:
        checklist.source_doc_ids = _unique_ids(payload.source_doc_ids or [])
    if "source_notice_ids" in fields_set:
        checklist.source_notice_ids = _unique_ids(payload.source_notice_ids or [])

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(409, "PROCESS_EXISTS", "该流程名称已存在") from exc
    await db.refresh(checklist)
    return (await build_process_checklist_items(db, [checklist]))[0]


@router.delete(
    "/processes/{process_id}",
    status_code=204,
    summary="删除办事流程清单",
)
async def delete_process(
    process_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    checklist = await db.get(ProcessChecklist, process_id)
    if checklist is None:
        raise AppError(404, "PROCESS_NOT_FOUND", "办事流程清单不存在")
    await _add_process_tombstone(db, checklist.process_name)
    await db.delete(checklist)
    await db.commit()
    return Response(status_code=204)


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


@router.get(
    "/policy-relations",
    response_model=PolicyRelationListResponse,
    summary="分页搜索政策版本关系",
)
async def list_policy_relations(
    keyword: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> PolicyRelationListResponse:
    new_document = aliased(PolicyDocument)
    old_document = aliased(PolicyDocument)
    conditions = []
    search_text = (keyword or "").strip()
    if search_text:
        pattern = f"%{search_text}%"
        conditions.append(
            or_(
                new_document.title.ilike(pattern),
                old_document.title.ilike(pattern),
                PolicyRelation.evidence_clause.ilike(pattern),
            )
        )
    count_statement = (
        select(func.count(PolicyRelation.id))
        .select_from(PolicyRelation)
        .join(new_document, PolicyRelation.new_doc_id == new_document.id)
        .join(old_document, PolicyRelation.old_doc_id == old_document.id)
    )
    statement = (
        select(PolicyRelation, new_document, old_document)
        .join(new_document, PolicyRelation.new_doc_id == new_document.id)
        .join(old_document, PolicyRelation.old_doc_id == old_document.id)
    )
    if conditions:
        count_statement = count_statement.where(*conditions)
        statement = statement.where(*conditions)
    total = int(await db.scalar(count_statement) or 0)
    rows = (
        await db.execute(
            statement.order_by(PolicyRelation.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [
        PolicyRelationAdminItem(
            id=relation.id,
            relation_type=relation.relation_type,
            evidence_clause=relation.evidence_clause,
            new_doc_id=new.id,
            new_title=new.title,
            new_doc_number=new.doc_number,
            new_status=new.status,
            new_issue_date=new.issue_date,
            old_doc_id=old.id,
            old_title=old.title,
            old_doc_number=old.doc_number,
            old_status=old.status,
            old_issue_date=old.issue_date,
            created_at=relation.created_at,
        )
        for relation, new, old in rows
    ]
    return PolicyRelationListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.delete(
    "/policy-relations/{relation_id}",
    status_code=204,
    summary="删除政策版本关系并重建索引",
)
async def delete_policy_relation(
    relation_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    relation = await db.get(PolicyRelation, relation_id)
    if relation is None:
        raise AppError(404, "POLICY_RELATION_NOT_FOUND", "政策版本关系不存在")
    exists = await db.scalar(
        select(PolicyRelationTombstone.id)
        .where(
            PolicyRelationTombstone.new_doc_id == relation.new_doc_id,
            PolicyRelationTombstone.old_doc_id == relation.old_doc_id,
            PolicyRelationTombstone.relation_type == relation.relation_type,
        )
        .limit(1)
    )
    if exists is None:
        db.add(
            PolicyRelationTombstone(
                new_doc_id=relation.new_doc_id,
                old_doc_id=relation.old_doc_id,
                relation_type=relation.relation_type,
            )
        )
    await db.delete(relation)
    await db.commit()
    await bm25_index.rebuild_from_db(db)
    return Response(status_code=204)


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
        logger.exception("管理端索引重建向量化失败")
        raise AppError(
            503,
            "EMBEDDING_FAILED",
            "向量化服务暂时不可用，请稍后重试",
        ) from exc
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


@router.get(
    "/notices/sync-status",
    response_model=NoticeSyncStatusResponse,
    summary="查看通知增量同步状态与登录会话提醒",
)
async def notice_sync_status(
    service: NoticeSyncService = Depends(get_notice_sync_service),
    _: User = Depends(require_admin),
) -> NoticeSyncStatusResponse:
    return _sync_status_response(service, service.read_state())


@router.post(
    "/notices/sync",
    response_model=NoticeSyncStatusResponse,
    summary="立即执行通知增量同步",
)
async def sync_notices(
    payload: NoticeSyncRequest,
    db: AsyncSession = Depends(get_db),
    service: NoticeSyncService = Depends(get_notice_sync_service),
    _: User = Depends(require_admin),
) -> NoticeSyncStatusResponse:
    try:
        result = await service.run(
            db,
            mode=payload.mode,
            since_days=payload.since_days,
            since_date=payload.since_date,
            trigger="manual",
        )
    except NoticeSyncInProgressError as exc:
        raise AppError(409, "NOTICE_SYNC_IN_PROGRESS", str(exc)) from exc
    except NoticeSyncError as exc:
        await db.rollback()
        raise AppError(502, "NOTICE_SYNC_FAILED", str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        logger.exception("通知同步异常")
        raise AppError(
            502,
            "NOTICE_SYNC_FAILED",
            "通知同步失败，请稍后重试",
        ) from exc

    return _sync_status_response(
        service,
        result.state,
        message=f"同步完成：新增 {result.added_count} 条，更新 {result.updated_count} 条",
        warnings=result.warnings,
    )


def _sync_status_response(
    service: NoticeSyncService,
    state: NoticeSyncState,
    *,
    message: str | None = None,
    warnings: list[str] | None = None,
) -> NoticeSyncStatusResponse:
    return NoticeSyncStatusResponse(
        **state.to_payload(),
        sync_hour=settings.notice_sync_hour,
        next_scheduled_at=next_scheduled_at() if state.enabled_portals else None,
        running=service.is_running,
        auth_state_exists=service.auth_state_exists(),
        semester_start_date=settings.notice_semester_start_date,
        current_academic_year=current_academic_year(),
        sync_enabled=settings.notice_sync_enabled,
        message=message,
        warnings=warnings or [],
    )


_PORTAL_SYNC_MESSAGES = {
    ("jwc",): "已启用教务处通知同步",
    ("xsgl",): "已启用学生处通知同步",
    ("jwc", "xsgl"): "已启用教务处与学生处通知同步",
}


def _sync_sources_message(portals: list[str]) -> str:
    if not portals:
        return "已暂停通知同步：未启用任何同步来源"
    return _PORTAL_SYNC_MESSAGES.get(tuple(portals), "通知同步来源已更新")


@router.patch(
    "/notices/sync-sources",
    response_model=NoticeSyncStatusResponse,
    summary="切换通知同步来源（教务处/学生处）",
)
async def update_notice_sync_sources(
    payload: NoticeSyncSourcesRequest,
    service: NoticeSyncService = Depends(get_notice_sync_service),
    _: User = Depends(require_admin),
) -> NoticeSyncStatusResponse:
    state = service.update_sync_sources(enabled_portals=list(payload.enabled_portals))
    message = _sync_sources_message(state.enabled_portals)
    return _sync_status_response(service, state, message=message)


@router.post(
    "/notices/auth-session",
    response_model=NoticeSyncStatusResponse,
    summary="上传并校验教务处登录会话",
)
async def update_notice_auth_session(
    payload: NoticeAuthSessionRequest,
    service: NoticeSyncService = Depends(get_notice_sync_service),
    _: User = Depends(require_admin),
) -> NoticeSyncStatusResponse:
    try:
        storage_state = parse_auth_session_input(
            cookie_header=payload.cookie_header,
            storage_state=payload.storage_state,
        )
        refreshed_cookies = await verify_zufe_cookies(storage_state["cookies"])
        if refreshed_cookies:
            storage_state["cookies"] = refreshed_cookies
    except ZufeAuthError as exc:
        # 探活失败时保持原会话文件不变，避免把可用会话覆盖成无效内容。
        raise AppError(
            422,
            "INVALID_AUTH_SESSION",
            f"登录凭证验证未通过：{exc}",
        ) from exc

    target = resolve_auth_state_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_text(
            json.dumps(storage_state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(target)
    except OSError as exc:
        logger.exception("保存教务处登录会话失败")
        raise AppError(
            500,
            "AUTH_SESSION_SAVE_FAILED",
            "教务处登录凭证保存失败，请稍后重试",
        ) from exc

    state = service.mark_auth_session_refreshed()
    return _sync_status_response(
        service,
        state,
        message="教务处登录凭证已保存",
    )


async def _refresh_notice_search_data(
    db: AsyncSession,
    request: Request,
    notice_id: int,
) -> list[str]:
    """通知写入后自动补齐新内容搜索向量；失败时保留已保存内容并返回提示。"""

    clients = getattr(request.app.state, "llm_clients", None)
    embedding = getattr(clients, "embedding", None)
    if embedding is None or not getattr(embedding, "is_configured", False):
        return ["通知已保存，但搜索数据暂未更新；请稍后在管理中心修复搜索索引。"]
    try:
        stats = await embed_notice_snapshots(
            db,
            client=embedding,
            notice_ids=[notice_id],
        )
    except Exception:
        await db.rollback()
        logger.exception("通知保存后自动更新搜索数据失败 notice_id=%s", notice_id)
        return ["通知已保存，但搜索数据暂未更新；请稍后在管理中心修复搜索索引。"]
    if stats.failed:
        return [
            "通知已保存，但部分内容的搜索数据未能更新；"
            "请稍后在管理中心修复搜索索引。"
        ]
    return []


@router.post(
    "/notices",
    response_model=NoticeUpdateResponse,
    summary="新建通知快照并自动更新搜索索引",
)
async def create_notice(
    payload: NoticeCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> NoticeUpdateResponse:
    if payload.keep_forever and payload.is_expired:
        raise AppError(
            422,
            "CONFLICTING_NOTICE_FLAGS",
            "长期保留通知不能同时标记为往期归档",
        )
    if payload.is_expired and payload.is_pinned:
        raise AppError(
            422,
            "CONFLICTING_NOTICE_FLAGS",
            "往期归档通知不能同时设为置顶",
        )
    conflict = await db.scalar(
        select(NoticeSnapshot.id)
        .where(NoticeSnapshot.source_url == payload.source_url)
        .limit(1)
    )
    if conflict is not None:
        raise AppError(409, "NOTICE_URL_CONFLICT", "该来源 URL 已被其他通知使用")

    attachment_links = [
        link.model_dump() if isinstance(link, NoticeAttachmentInput) else link
        for link in payload.attachment_links
    ]
    content = payload.content.strip() if payload.content else None
    academic_year = resolve_notice_academic_year(
        title=payload.title,
        content=content,
        publish_date=payload.publish_date,
        notice_type=payload.notice_type,
    )
    notice = NoticeSnapshot(
        title=payload.title,
        source_portal=payload.source_portal,
        notice_type=payload.notice_type,
        source_url=payload.source_url,
        publish_date=payload.publish_date,
        fetched_at=datetime.now(UTC),
        content=content,
        content_hash=compute_notice_content_hash(
            payload.title,
            content,
            attachment_links,
        ),
        attachment_links=attachment_links,
        academic_year=academic_year,
        is_expired=False if payload.keep_forever else payload.is_expired,
        is_expired_override=(
            None
            if payload.keep_forever
            else (True if payload.is_expired else None)
        ),
        is_pinned=payload.is_pinned,
        keep_forever=payload.keep_forever,
    )
    db.add(notice)
    await db.flush()
    notice_id = notice.id
    await replace_notice_chunks(db, notice)
    await db.commit()

    warnings = await _refresh_notice_search_data(db, request, notice_id)
    await bm25_index.rebuild_from_db(db)
    refreshed = await db.get(NoticeSnapshot, notice_id, populate_existing=True)
    if refreshed is None:
        raise AppError(500, "NOTICE_CREATE_FAILED", "通知保存后读取失败")
    return NoticeUpdateResponse(
        notice=_notice_item(refreshed),
        embedding_cleared=False,
        message="通知已新建",
        warnings=warnings,
    )


@router.patch(
    "/notices/{notice_id}",
    response_model=NoticeUpdateResponse,
    summary="修改通知归档状态或修正通知元数据",
)
async def patch_notice(
    notice_id: int,
    payload: NoticeUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> NoticeUpdateResponse:
    notice = await db.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(404, "NOTICE_NOT_FOUND", "通知快照不存在")

    if "source_url" in payload.model_fields_set:
        source_url = payload.source_url
        if source_url is None:
            raise AppError(422, "INVALID_NOTICE_FIELD", "来源链接不能置空")
        conflict = await db.scalar(
            select(NoticeSnapshot.id)
            .where(
                NoticeSnapshot.source_url == source_url,
                NoticeSnapshot.id != notice_id,
            )
            .limit(1)
        )
        if conflict is not None:
            raise AppError(
                409,
                "NOTICE_URL_CONFLICT",
                "该来源 URL 已被其他通知使用",
            )

    embedding_cleared = False
    chunks_need_rebuild = False
    for field_name in payload.model_fields_set:
        value = getattr(payload, field_name)
        if field_name in {
            "title",
            "notice_type",
            "source_portal",
            "source_url",
            "attachment_links",
            "is_expired",
            "is_pinned",
            "keep_forever",
        }:
            if value is None:
                field_label = _NOTICE_UPDATE_FIELD_LABELS.get(field_name, "该字段")
                raise AppError(
                    422,
                    "INVALID_NOTICE_FIELD",
                    f"{field_label}不能置空",
                )
        if field_name == "attachment_links":
            # JSON 列只接受原生 dict/list，不能直接写入 Pydantic 模型对象。
            value = [
                link.model_dump() if isinstance(link, NoticeAttachmentInput) else link
                for link in value
            ]
        if field_name == "is_expired":
            # 手工调整归档状态时写覆盖值，避免后续同步按规则自动改写。
            notice.is_expired_override = value
        if field_name in {"title", "content", "attachment_links"}:
            if value != getattr(notice, field_name):
                chunks_need_rebuild = True
        setattr(notice, field_name, value)
    if (
        "keep_forever" in payload.model_fields_set
        and payload.keep_forever is True
        and "is_expired" in payload.model_fields_set
        and payload.is_expired is True
    ):
        raise AppError(
            422,
            "CONFLICTING_NOTICE_FLAGS",
            "长期保留通知不能同时标记为往期归档",
        )
    if (
        "is_expired" in payload.model_fields_set
        and payload.is_expired is True
        and "is_pinned" in payload.model_fields_set
        and payload.is_pinned is True
    ):
        raise AppError(
            422,
            "CONFLICTING_NOTICE_FLAGS",
            "往期归档通知不能同时设为置顶",
        )
    if (
        "keep_forever" in payload.model_fields_set
        and payload.keep_forever is True
        and "is_expired" not in payload.model_fields_set
    ):
        # 将往期归档通知设为长期保留时，自动恢复为活跃态以便即时参与检索与展示。
        notice.is_expired = False
        notice.is_expired_override = False
    if (
        "is_expired" in payload.model_fields_set
        and payload.is_expired is True
        and "keep_forever" not in payload.model_fields_set
    ):
        # 将通知归入往期归档时自动解除长期保留，确保即时退出活跃列表与检索范围。
        notice.keep_forever = False
    if (
        "is_expired" in payload.model_fields_set
        and payload.is_expired is True
        and "is_pinned" not in payload.model_fields_set
    ):
        # 归入往期归档时自动解除置顶，避免归档通知仍占据置顶展示位。
        notice.is_pinned = False
    if any(
        field_name in payload.model_fields_set
        for field_name in ("title", "content", "publish_date", "notice_type")
    ):
        notice.academic_year = resolve_notice_academic_year(
            title=notice.title,
            content=notice.content,
            publish_date=notice.publish_date,
            notice_type=notice.notice_type,
        )
    if any(
        field_name in payload.model_fields_set
        for field_name in ("title", "content", "attachment_links")
    ):
        notice.content_hash = compute_notice_content_hash(
            notice.title,
            notice.content,
            notice.attachment_links,
        )
    if chunks_need_rebuild:
        # 标题、正文或附件变化后旧切片与向量必然失配，立即重建切片。
        notice.embedding = None
        await replace_notice_chunks(db, notice)
        embedding_cleared = True
    await db.commit()

    warnings: list[str] = []
    if chunks_need_rebuild:
        # 先提交编辑结果，再同步搜索数据，避免外部服务失败导致管理员修改丢失。
        warnings = await _refresh_notice_search_data(db, request, notice_id)
    await bm25_index.rebuild_from_db(db)
    refreshed = await db.get(NoticeSnapshot, notice_id, populate_existing=True)
    if refreshed is None:
        raise AppError(500, "NOTICE_UPDATE_FAILED", "通知保存后读取失败")
    success_message = "通知快照已更新" if not warnings else "通知已保存，搜索索引待更新"
    return NoticeUpdateResponse(
        notice=_notice_item(refreshed),
        embedding_cleared=embedding_cleared,
        message=success_message,
        warnings=warnings,
    )


@router.delete(
    "/notices/{notice_id}",
    status_code=204,
    summary="删除通知快照并将来源 URL 永久拉黑",
)
async def delete_notice(
    notice_id: int,
    db: AsyncSession = Depends(get_db),
    blocklist_path: Path = Depends(get_notice_blocklist_path),
    manifest_path: Path = Depends(get_notice_manifest_path),
    _: User = Depends(require_admin),
) -> Response:
    notice = await db.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(404, "NOTICE_NOT_FOUND", "通知快照不存在")
    source_url = (notice.source_url or "").strip()

    await db.execute(delete(NoticeChunk).where(NoticeChunk.notice_id == notice_id))
    checklists = list(await db.scalars(select(ProcessChecklist)))
    for checklist in checklists:
        current_ids = list(checklist.source_notice_ids or [])
        filtered_ids = [
            value
            for value in current_ids
            if _as_int(value) != notice_id
        ]
        if len(filtered_ids) != len(current_ids):
            # 重新赋值以触发 JSON 列变更追踪，避免留下悬空引用。
            checklist.source_notice_ids = filtered_ids
    await db.delete(notice)

    snapshot: notice_blocklist.GovernanceFileSnapshot | None = None
    try:
        # 先完成黑名单与清单写入，再提交数据库；文件失败时回滚数据库删除。
        if source_url:
            snapshot = notice_blocklist.block_and_remove_notice_urls(
                {source_url},
                blocklist_path=blocklist_path,
                manifest_path=manifest_path,
            )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        if snapshot is not None:
            snapshot.restore()
        logger.exception("删除通知失败 notice_id=%s", notice_id)
        raise AppError(
            500,
            "NOTICE_DELETE_FAILED",
            "通知删除失败，请稍后重试",
        ) from exc
    await bm25_index.rebuild_from_db(db)
    return Response(status_code=204)


@router.post(
    "/notices/{notice_id}/parse-image",
    response_model=NoticeImageParseResponse,
    summary="强制转写指定通知的图片正文并刷新索引",
)
async def parse_notice_image(
    notice_id: int,
    db: AsyncSession = Depends(get_db),
    clients: LLMClients = Depends(get_llm_clients),
    _: User = Depends(require_admin),
) -> NoticeImageParseResponse:
    notice = await db.get(NoticeSnapshot, notice_id)
    if notice is None:
        raise AppError(404, "NOTICE_NOT_FOUND", "通知快照不存在")
    if not getattr(clients.deepseek, "is_configured", False):
        raise AppError(503, "DEEPSEEK_UNAVAILABLE", "DeepSeek 多模态模型尚未配置")

    try:
        stats = await parse_image_notices(
            db,
            client=clients.deepseek,
            notice_ids=[notice_id],
            force=True,
            base_dir=PROJECT_ROOT,
            allow_local=False,
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.exception("通知图片转写失败 notice_id=%s", notice_id)
        raise AppError(
            502,
            "NOTICE_IMAGE_PARSE_FAILED",
            "图片转写失败，请稍后重试",
        ) from exc

    if stats.updated == 0:
        await db.rollback()
        if stats.candidates == 0:
            raise AppError(
                422,
                "NOTICE_IMAGE_UNAVAILABLE",
                "该通知不包含可识别的图片附件",
            )
        detail = "；".join(stats.errors[:3]) or "模型未返回有效内容"
        raise AppError(
            502,
            "NOTICE_IMAGE_PARSE_FAILED",
            f"图片转写失败：{detail}",
        )

    warnings: list[str] = []
    if getattr(clients.embedding, "is_configured", False):
        try:
            embedding_stats = await embed_notice_snapshots(
                db,
                client=clients.embedding,
                notice_ids=[notice_id],
            )
            if embedding_stats.failed:
                warnings.append(
                    f"正文已更新，但 {embedding_stats.failed} 条通知切片向量化失败。"
                )
            await db.commit()
        except Exception:
            await db.rollback()
            logger.exception("通知图片转写后向量补算失败 notice_id=%s", notice_id)
            warnings.append("正文已更新，但向量补算失败；请稍后通过索引重建重试。")
    else:
        warnings.append("未配置 ZHIPU_API_KEY，已跳过通知切片向量补算。")

    await db.refresh(notice)
    await bm25_index.rebuild_from_db(db)
    return NoticeImageParseResponse(
        notice=_notice_item(notice),
        updated=True,
        message="图片转写完成，通知正文与索引已更新",
        warnings=warnings,
    )


@router.post(
    "/notices/semester-rollover",
    response_model=NoticeSemesterRolloverResponse,
    summary="预览或执行学年通知归档（默认仅归档，显式指定删除才清理旧通知）",
)
async def semester_rollover(
    payload: NoticeSemesterRolloverRequest,
    db: AsyncSession = Depends(get_db),
    blocklist_path: Path = Depends(get_notice_blocklist_path),
    manifest_path: Path = Depends(get_notice_manifest_path),
    _: User = Depends(require_admin),
) -> NoticeSemesterRolloverResponse:
    try:
        if payload.dry_run:
            stats = await preview_semester_rollover(
                db,
                current_semester_start=payload.current_semester_start,
                archive_before=payload.archive_before,
                academic_year=payload.academic_year,
                archive_only=payload.archive_only,
                delete_past=payload.delete_past,
            )
        else:
            stats = await execute_semester_rollover(
                db,
                current_semester_start=payload.current_semester_start,
                archive_before=payload.archive_before,
                academic_year=payload.academic_year,
                archive_only=payload.archive_only,
                delete_past=payload.delete_past,
                blocklist_path=blocklist_path,
                manifest_path=manifest_path,
            )
    except NoticeLifecycleError as exc:
        raise AppError(422, "INVALID_ROLLOVER_RANGE", str(exc)) from exc
    except Exception as exc:
        await db.rollback()
        logger.exception("学年通知归档与清理失败")
        raise AppError(
            500,
            "NOTICE_ROLLOVER_FAILED",
            "学年归档与清理失败，请稍后重试",
        ) from exc

    action = "预览完成" if stats.dry_run else "学年归档与清理完成"
    counts = f"归档 {stats.archive_count} 条，删除 {stats.delete_count} 条"
    archive_only_effective = payload.archive_only or (
        payload.archive_before is None and not payload.delete_past
    )
    message = (
        f"{action}：{counts}（仅归档模式，未执行物理删除）"
        if archive_only_effective
        else f"{action}：{counts}"
    )
    return NoticeSemesterRolloverResponse(**asdict(stats), message=message)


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
    statement = (
        select(
            Feedback,
            QaRecord.question,
            QaRecord.answer,
            User.username,
        )
        .outerjoin(QaRecord, QaRecord.id == Feedback.qa_record_id)
        .outerjoin(User, User.id == Feedback.user_id)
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
        items=[
            _feedback_item(
                feedback,
                question,
                answer=answer,
                username=username,
            )
            for feedback, question, answer, username in rows
        ],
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
    username = (
        await db.scalar(select(User.username).where(User.id == feedback.user_id))
        if feedback.user_id is not None
        else None
    )
    return AdminFeedbackResponse(
        feedback=_feedback_item(
            feedback,
            record.question if record else None,
            answer=record.answer if record else None,
            username=username,
        ),
        message="反馈处理状态已更新",
    )


@router.get(
    "/users",
    response_model=AdminUserListResponse,
    summary="分页查看用户",
)
async def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    q: str | None = Query(default=None, max_length=50),
    role: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminUserListResponse:
    conditions = []
    keyword = (q or "").strip()
    if keyword:
        conditions.append(User.username.ilike(f"%{keyword}%"))
    if role is not None:
        if role not in {"student", "admin"}:
            raise AppError(422, "INVALID_USER_ROLE", "用户角色筛选不合法")
        conditions.append(User.role == role)

    count_statement = select(func.count(User.id))
    if conditions:
        count_statement = count_statement.where(*conditions)
    total = int(await db.scalar(count_statement) or 0)

    statement = select(User)
    if conditions:
        statement = statement.where(*conditions)
    users = list(
        await db.scalars(
            statement.order_by(User.created_at.desc(), User.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    session_counts, qa_counts = await _user_activity_counts(
        db,
        [user.id for user in users],
    )
    return AdminUserListResponse(
        items=[
            _admin_user_item(
                user,
                session_count=session_counts.get(user.id, 0),
                qa_count=qa_counts.get(user.id, 0),
            )
            for user in users
        ],
        page=page,
        page_size=page_size,
        total=total,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserResponse,
    summary="编辑用户资料与启用状态",
)
async def update_user(
    user_id: int,
    payload: AdminUserUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_admin: User = Depends(require_admin),
) -> AdminUserResponse:
    user = await db.get(User, user_id)
    if user is None:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")

    fields = payload.model_fields_set
    if user.id == current_admin.id:
        if "role" in fields and payload.role != user.role:
            raise AppError(
                400,
                "CANNOT_MODIFY_SELF_ROLE",
                "不能修改自己的管理员角色",
            )
        if "is_active" in fields and payload.is_active is False:
            raise AppError(400, "CANNOT_DISABLE_SELF", "不能停用自己的账号")

    demoting = "role" in fields and payload.role != "admin"
    disabling = "is_active" in fields and payload.is_active is False
    if user.role == "admin" and user.is_active and (demoting or disabling):
        active_admins = int(
            await db.scalar(
                select(func.count(User.id)).where(
                    User.role == "admin",
                    User.is_active.is_(True),
                )
            )
            or 0
        )
        if active_admins <= 1:
            raise AppError(
                400,
                "LAST_ADMIN_REQUIRED",
                "系统必须保留至少一个启用状态的管理员",
            )

    for field_name in fields:
        setattr(user, field_name, getattr(payload, field_name))
    await db.commit()
    await db.refresh(user)
    session_counts, qa_counts = await _user_activity_counts(db, [user.id])
    return AdminUserResponse(
        user=_admin_user_item(
            user,
            session_count=session_counts.get(user.id, 0),
            qa_count=qa_counts.get(user.id, 0),
        ),
        message="用户信息已更新",
    )


@router.post(
    "/users/{user_id}/reset-password",
    response_model=AdminPasswordResetResponse,
    summary="管理员重置用户密码",
)
async def reset_user_password(
    user_id: int,
    payload: AdminPasswordResetRequest,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminPasswordResetResponse:
    user = await db.get(User, user_id)
    if user is None:
        raise AppError(404, "USER_NOT_FOUND", "用户不存在")
    user.password_hash = hash_password(payload.new_password)
    user.token_version = int(user.token_version or 1) + 1
    await db.commit()
    return AdminPasswordResetResponse(user_id=user.id, message="密码已重置")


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
    expired_notices = await _count(
        db,
        NoticeSnapshot,
        NoticeSnapshot.is_expired.is_(True),
        NoticeSnapshot.keep_forever.is_(False),
    )
    missing_policy_embeddings = await _count(
        db,
        PolicyChunk,
        PolicyChunk.embedding.is_(None),
    )
    missing_notice_embeddings = await _count(
        db,
        NoticeChunk,
        NoticeChunk.embedding.is_(None),
    )
    pending_feedbacks = await _count(db, Feedback, Feedback.admin_status == "pending")
    total_users = await _count(db, User)
    active_users = await _count(db, User, User.is_active.is_(True))
    total_chunks = await _count(db, PolicyChunk)
    total_notices = await _count(db, NoticeSnapshot)
    total_notice_chunks = await _count(db, NoticeChunk)
    bm25 = bm25_index.health()
    bm25_synced = bool(
        bm25.get("status") == "ready"
        and int(bm25.get("policy_chunks", -1)) == total_chunks
        and int(bm25.get("notices", -1)) == total_notice_chunks
    )
    return HealthReportResponse(
        generated_at=datetime.now(UTC),
        pending_review_documents=pending_documents,
        repealed_documents=repealed_documents,
        expired_notices=expired_notices,
        missing_policy_embeddings=missing_policy_embeddings,
        missing_notice_embeddings=missing_notice_embeddings,
        pending_feedbacks=pending_feedbacks,
        total_users=total_users,
        active_users=active_users,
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


async def _ensure_process_name_available(
    db: AsyncSession,
    process_name: str,
    *,
    exclude_id: int | None = None,
) -> None:
    statement = select(ProcessChecklist.id).where(
        ProcessChecklist.process_name == process_name
    )
    if exclude_id is not None:
        statement = statement.where(ProcessChecklist.id != exclude_id)
    if await db.scalar(statement) is not None:
        raise AppError(409, "PROCESS_EXISTS", "该流程名称已存在")


def _unique_ids(values: list[int]) -> list[int]:
    return list(dict.fromkeys(int(value) for value in values if int(value) > 0))


def _as_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


async def _add_process_tombstone(db: AsyncSession, process_name: str) -> None:
    normalized = (process_name or "").strip()
    if not normalized:
        return
    exists = await db.scalar(
        select(ProcessChecklistTombstone.id)
        .where(ProcessChecklistTombstone.process_name == normalized)
        .limit(1)
    )
    if exists is None:
        db.add(ProcessChecklistTombstone(process_name=normalized))


async def _clear_process_tombstone(db: AsyncSession, process_name: str) -> None:
    normalized = (process_name or "").strip()
    if not normalized:
        return
    await db.execute(
        delete(ProcessChecklistTombstone).where(
            ProcessChecklistTombstone.process_name == normalized
        )
    )


def _validation_detail(exc: ValidationError) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "metadata"
        details.append({"field": location, "message": str(error.get("msg", "取值不合法"))})
    return details
