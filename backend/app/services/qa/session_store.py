"""问答会话归属校验、历史消息读取与问答记录落库。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.core.errors import AppError
from app.models.qa import QaRecord, QaSession

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.qa.pipelines import PipelineOutcome
    from app.services.retrieval.types import QuerySlots


async def resolve_qa_session(
    db: AsyncSession,
    *,
    session_id: int | None,
    user_id: int | None,
    question: str,
) -> QaSession:
    if session_id is not None:
        qa_session = await db.get(QaSession, session_id)
        if qa_session is None:
            raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
        if qa_session.user_id != user_id:
            raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")
        return qa_session

    qa_session = QaSession(
        user_id=user_id,
        title=question[:50] or "新会话",
    )
    db.add(qa_session)
    await db.flush()
    return qa_session


async def check_session_access(
    db: AsyncSession,
    *,
    session_id: int | None,
    user_id: int | None,
) -> None:
    """流式响应开始前完成会话归属校验，保证错误可按统一 JSON 返回。"""

    if session_id is None:
        return
    qa_session = await db.get(QaSession, session_id)
    if qa_session is None:
        raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
    if qa_session.user_id != user_id:
        raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")


async def read_prior_context(
    db: AsyncSession,
    session_id: int,
) -> list[dict[str, str]]:
    records = list(
        await db.scalars(
            select(QaRecord)
            .where(QaRecord.session_id == session_id)
            .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
            .limit(2)
        )
    )
    return [
        {
            "question": record.question,
            "answer": record.answer[:800],
            "mode": record.mode,
        }
        for record in reversed(records)
    ]


async def check_prior_clarification(
    db: AsyncSession,
    session_id: int,
) -> bool:
    latest = await db.scalar(
        select(QaRecord)
        .where(QaRecord.session_id == session_id)
        .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
        .limit(1)
    )
    if latest is None:
        return False
    return bool((latest.trace_json or {}).get("clarification"))


async def persist_qa_record(
    db: AsyncSession,
    *,
    qa_session: QaSession,
    question: str,
    mode: str,
    slots: QuerySlots,
    outcome: PipelineOutcome,
    trace: dict,
    latency_ms: int,
    prompt_tokens: int,
    completion_tokens: int,
) -> QaRecord:
    record = QaRecord(
        session_id=qa_session.id,
        question=question,
        answer=outcome.answer,
        mode=mode,
        slots_json=slots.to_dict(),
        citations_json=outcome.citations,
        trace_json=trace,
        has_version_conflict=outcome.has_version_conflict,
        is_abstained=outcome.is_abstained,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    db.add(record)
    qa_session.updated_at = datetime.now(UTC)
    if qa_session.title == "新会话":
        qa_session.title = question[:50] or "新会话"
    await db.commit()
    await db.refresh(record)
    return record
