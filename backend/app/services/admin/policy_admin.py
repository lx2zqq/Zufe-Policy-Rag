"""管理端政策上传、元数据编辑与版本关系维护。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.errors import AppError
from app.models.policy import (
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.schemas.admin import PolicyUpdateRequest
from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.metadata_extractor import (
    extract_metadata,
    normalize_doc_number,
    normalize_title,
)
from app.services.ingestion.parser import parse_document
from app.services.ingestion.types import PolicyChunkData

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


@dataclass(slots=True)
class PolicyUploadResult:
    document: PolicyDocument
    created: bool
    status: str
    review_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    chunk_count: int = 0
    preview: list[PolicyChunkData] = field(default_factory=list)


async def upload_policy_document(
    session: AsyncSession,
    *,
    data: bytes,
    filename: str,
    content_type: str | None,
    metadata: Any,
) -> PolicyUploadResult:
    if not data:
        raise AppError(422, "EMPTY_FILE", "上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppError(413, "FILE_TOO_LARGE", "上传文件不得超过 20MB")

    parsed = parse_document(
        data,
        filename=filename,
        content_type=content_type,
        source_url=metadata.source_url,
    )
    if not parsed.ok:
        raise AppError(
            422,
            "POLICY_PARSE_FAILED",
            f"政策文件解析失败：{parsed.parse_error or '未知错误'}",
        )

    extracted = extract_metadata(parsed.text, title_hint=metadata.title)
    initial_title = metadata.title or extracted.title or Path(filename).stem or "未命名政策"
    initial_doc_raw = metadata.doc_number or extracted.doc_number
    initial_doc_number = normalize_doc_number(initial_doc_raw) if initial_doc_raw else None
    existing = await _find_upload_target(
        session,
        content_hash=parsed.content_hash,
        doc_number=initial_doc_number,
        title=initial_title,
    )

    title = (
        metadata.title
        or extracted.title
        or (existing.title if existing is not None else None)
        or Path(filename).stem
        or "未命名政策"
    )
    doc_number_raw = (
        metadata.doc_number
        or extracted.doc_number
        or (existing.doc_number if existing is not None else None)
    )
    doc_number = normalize_doc_number(doc_number_raw) if doc_number_raw else None
    title = title[:500]
    if doc_number:
        doc_number = doc_number[:100]

    provided_fields = getattr(metadata, "model_fields_set", set())
    category = (
        metadata.category
        if "category" in provided_fields
        else (existing.category if existing is not None else None)
    )
    source_portal = (
        metadata.source_portal
        if "source_portal" in provided_fields
        else (existing.source_portal if existing is not None else metadata.source_portal)
    )
    source_url = (
        metadata.source_url
        if "source_url" in provided_fields
        else (existing.source_url if existing is not None else None)
    )
    # 网页 source_url 不等于附件地址；仅在上传元数据显式提供时覆盖 attachment_url。
    attachment_url = (
        metadata.attachment_url
        if "attachment_url" in provided_fields and metadata.attachment_url
        else (existing.attachment_url if existing is not None else None)
    )
    issue_date = (
        metadata.issue_date
        or extracted.issue_date
        or (existing.issue_date if existing is not None else None)
    )
    effective_date = (
        metadata.effective_date
        or extracted.effective_date
        or (existing.effective_date if existing is not None else None)
    )
    grades = (
        metadata.applicable_grades
        or extracted.applicable_grades
        or (existing.applicable_grades if existing is not None else None)
        or ["all"]
    )
    student_types = (
        metadata.applicable_student_types
        or extracted.applicable_student_types
        or (existing.applicable_student_types if existing is not None else None)
        or ["本科生"]
    )

    review_reasons: list[str] = []
    if not title:
        review_reasons.append("缺少标题")
    if not doc_number:
        review_reasons.append("缺少发文文号")
    if not issue_date:
        review_reasons.append("缺少正文落款/发文日期")

    existing_override = (
        existing.status_override
        if existing is not None
        and existing.status_override in {"effective", "repealed", "pending_review"}
        else None
    )
    if metadata.status is not None:
        status = metadata.status
        status_override: str | None = metadata.status
    else:
        status = "pending_review" if review_reasons else extracted.status
        if existing is not None:
            if existing_override is not None:
                status = existing_override
            elif existing.status == "repealed":
                status = "repealed"
        status_override = existing_override

    chunks = chunk_document(
        parsed.text,
        doc_number=doc_number,
        source_portal=source_portal,
        status=status,
        applicable_grades=grades,
        source_url=source_url,
    )
    if not chunks:
        review_reasons.append("未生成任何条款片段")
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
        "status_override": status_override,
        "applicable_grades": grades,
        "applicable_student_types": student_types,
        "raw_text": parsed.text,
        "content_hash": parsed.content_hash,
    }

    created = existing is None
    if existing is None:
        document = PolicyDocument(**desired)
        session.add(document)
        await session.flush()
    else:
        document = existing
        for field_name, value in desired.items():
            setattr(document, field_name, value)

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
    await session.flush()
    return PolicyUploadResult(
        document=document,
        created=created,
        status=status,
        review_reasons=review_reasons,
        warnings=list(extracted.warnings),
        chunk_count=len(chunks),
        preview=chunks[:8],
    )


async def update_policy_metadata(
    session: AsyncSession,
    *,
    document: PolicyDocument,
    payload: PolicyUpdateRequest,
) -> int:
    fields = payload.model_fields_set
    if "title" in fields and payload.title is None:
        raise AppError(422, "INVALID_TITLE", "政策标题不能置空")
    if "status" in fields and payload.status is None:
        raise AppError(422, "INVALID_STATUS", "效力状态不能置空")
    if "source_portal" in fields and payload.source_portal is None:
        raise AppError(422, "INVALID_SOURCE_PORTAL", "来源渠道不能置空")
    for list_field in ("applicable_grades", "applicable_student_types"):
        if list_field in fields and getattr(payload, list_field) is None:
            raise AppError(422, "INVALID_POLICY_FIELD", f"{list_field} 不能置空")

    for field_name in fields:
        value = getattr(payload, field_name)
        if field_name == "doc_number" and value:
            value = normalize_doc_number(value)
        setattr(document, field_name, value)
    if "status" in fields:
        # 管理端显式修改效力状态后记录覆盖值，避免同步重放或自动废止改写。
        document.status_override = document.status
    await session.flush()

    chunks = list(
        await session.scalars(
            select(PolicyChunk).where(PolicyChunk.document_id == document.id)
        )
    )
    for chunk in chunks:
        metadata = dict(chunk.metadata_json or {})
        for metadata_key in (
            "doc_number",
            "status",
            "source_portal",
            "applicable_grades",
            "applicable_student_types",
            "source_url",
        ):
            metadata[metadata_key] = getattr(document, metadata_key)
        chunk.metadata_json = metadata
    return int(
        await session.scalar(
            select(func.count(PolicyChunk.id)).where(PolicyChunk.document_id == document.id)
        )
        or 0
    )


async def upsert_policy_relation(
    session: AsyncSession,
    *,
    new_doc_id: int,
    old_doc_id: int,
    relation_type: str,
    evidence_clause: str | None,
) -> tuple[PolicyRelation, PolicyDocument, PolicyDocument]:
    if new_doc_id == old_doc_id:
        raise AppError(422, "INVALID_POLICY_RELATION", "新旧文档不能相同")

    new_document = await session.get(PolicyDocument, new_doc_id)
    old_document = await session.get(PolicyDocument, old_doc_id)
    if new_document is None or old_document is None:
        raise AppError(404, "POLICY_NOT_FOUND", "关联政策文档不存在")

    reverse_relation_id = await session.scalar(
        select(PolicyRelation.id).where(
            PolicyRelation.new_doc_id == old_doc_id,
            PolicyRelation.old_doc_id == new_doc_id,
        )
    )
    if reverse_relation_id is not None:
        raise AppError(
            409,
            "POLICY_RELATION_CONFLICT",
            "已存在方向相反的政策关系，请先修正原关系",
        )

    relation = await session.scalar(
        select(PolicyRelation).where(
            PolicyRelation.new_doc_id == new_doc_id,
            PolicyRelation.old_doc_id == old_doc_id,
            PolicyRelation.relation_type == relation_type,
        )
    )
    # 管理员手工登记/重建同一关系时解除删除墓碑，允许后续同步正常维护。
    await session.execute(
        delete(PolicyRelationTombstone).where(
            PolicyRelationTombstone.new_doc_id == new_doc_id,
            PolicyRelationTombstone.old_doc_id == old_doc_id,
            PolicyRelationTombstone.relation_type == relation_type,
        )
    )
    if relation is None:
        relation = PolicyRelation(
            new_doc_id=new_doc_id,
            old_doc_id=old_doc_id,
            relation_type=relation_type,
            evidence_clause=evidence_clause,
        )
        session.add(relation)
    else:
        relation.evidence_clause = evidence_clause

    if relation_type in {"repeals", "supersedes"} and old_document.status != "repealed":
        old_document.status = "repealed"
        chunks = list(
            await session.scalars(
                select(PolicyChunk).where(PolicyChunk.document_id == old_document.id)
            )
        )
        for chunk in chunks:
            metadata = dict(chunk.metadata_json or {})
            metadata["status"] = "repealed"
            chunk.metadata_json = metadata

    await session.flush()
    return relation, new_document, old_document


async def _find_upload_target(
    session: AsyncSession,
    *,
    content_hash: str,
    doc_number: str | None,
    title: str,
) -> PolicyDocument | None:
    existing = await session.scalar(
        select(PolicyDocument)
        .options(defer(PolicyDocument.raw_text))
        .where(PolicyDocument.content_hash == content_hash)
        .limit(1)
    )
    if existing is not None:
        return existing
    if not doc_number:
        return None
    documents = list(
        await session.scalars(
            select(PolicyDocument).options(defer(PolicyDocument.raw_text))
        )
    )
    normalized_title = normalize_title(title)
    return next(
        (
            document
            for document in documents
            if document.doc_number
            and normalize_doc_number(document.doc_number) == doc_number
            and normalize_title(document.title) == normalized_title
        ),
        None,
    )
