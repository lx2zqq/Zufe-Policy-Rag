"""管理端政策上传、元数据编辑与版本关系维护。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.policy import PolicyChunk, PolicyDocument, PolicyRelation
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
    title = metadata.title or extracted.title or Path(filename).stem or "未命名政策"
    doc_number_raw = metadata.doc_number or extracted.doc_number
    doc_number = normalize_doc_number(doc_number_raw) if doc_number_raw else None
    issue_date = metadata.issue_date or extracted.issue_date
    effective_date = metadata.effective_date or extracted.effective_date
    grades = metadata.applicable_grades or extracted.applicable_grades or ["all"]
    student_types = (
        metadata.applicable_student_types
        or extracted.applicable_student_types
        or ["本科生"]
    )
    source_portal = metadata.source_portal
    source_url = metadata.source_url

    review_reasons: list[str] = []
    if not title:
        review_reasons.append("缺少标题")
    if not doc_number:
        review_reasons.append("缺少发文文号")
    if not issue_date:
        review_reasons.append("缺少正文落款/发文日期")

    status = metadata.status or (
        "pending_review" if review_reasons else extracted.status
    )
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

    existing = await _find_upload_target(
        session,
        content_hash=parsed.content_hash,
        doc_number=doc_number,
        title=title,
    )
    if existing is not None and metadata.status is None and existing.status == "repealed":
        status = "repealed"

    desired = {
        "title": title,
        "doc_number": doc_number,
        "source_portal": source_portal,
        "category": metadata.category,
        "source_url": source_url or (existing.source_url if existing else None),
        "attachment_url": source_url or (existing.attachment_url if existing else None),
        "issue_date": issue_date,
        "effective_date": effective_date,
        "status": status,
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
    for list_field in ("applicable_grades", "applicable_student_types"):
        if list_field in fields and getattr(payload, list_field) is None:
            raise AppError(422, "INVALID_POLICY_FIELD", f"{list_field} 不能置空")

    for field_name in fields:
        value = getattr(payload, field_name)
        if field_name == "doc_number" and value:
            value = normalize_doc_number(value)
        setattr(document, field_name, value)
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
    new_document = await session.get(PolicyDocument, new_doc_id)
    old_document = await session.get(PolicyDocument, old_doc_id)
    if new_document is None or old_document is None:
        raise AppError(404, "POLICY_NOT_FOUND", "关联政策文档不存在")

    relation = await session.scalar(
        select(PolicyRelation).where(
            PolicyRelation.new_doc_id == new_doc_id,
            PolicyRelation.old_doc_id == old_doc_id,
            PolicyRelation.relation_type == relation_type,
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

    if relation_type == "repeals" and old_document.status != "repealed":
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
        select(PolicyDocument).where(PolicyDocument.content_hash == content_hash).limit(1)
    )
    if existing is not None:
        return existing
    if not doc_number:
        return None
    documents = list(await session.scalars(select(PolicyDocument)))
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
