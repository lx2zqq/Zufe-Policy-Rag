"""同步问答、SSE 流式问答与会话历史接口。"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_user,
    get_qa_rate_limiter,
    get_qa_service,
)
from app.core.database import get_db
from app.core.errors import AppError
from app.models.feedback import Feedback
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.schemas.qa import (
    AskRequest,
    AskResponse,
    Citation,
    Clarification,
    QaRecordItem,
    QaSessionDetailResponse,
    QaSessionListResponse,
    QaSessionSummary,
)
from app.services.qa.rate_limit import QaRateLimiter
from app.services.qa.service import QAService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/qa", tags=["问答"])


def _request_mode(
    payload: AskRequest,
    current_user: User,
) -> tuple[str, str | None]:
    """内部评测直接调用 QAService.evaluate，不经过本接口；公开问答仅管理员可自选模式。"""

    if current_user.role == "admin":
        return payload.mode, payload.ablation
    return "AUTO", None


def _to_ask_response(payload: AskRequest, result: object) -> AskResponse:
    return AskResponse(
        question=payload.question,
        answer=result.answer,
        mode=result.mode,
        session_id=result.session_id,
        record_id=result.record_id,
        citations=[Citation.model_validate(item) for item in result.citations],
        has_version_conflict=result.has_version_conflict,
        is_abstained=result.is_abstained,
        degraded=result.degraded,
        latency_ms=result.latency_ms,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        warnings=result.warnings,
        clarification=(
            Clarification.model_validate(result.clarification)
            if result.clarification
            else None
        ),
        trace=result.trace,
    )


@router.post("/ask", response_model=AskResponse, summary="同步政策问答")
async def ask(
    payload: AskRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    service: QAService = Depends(get_qa_service),
    rate_limiter: QaRateLimiter = Depends(get_qa_rate_limiter),
) -> AskResponse:
    await rate_limiter.check(current_user.id, current_user.role)
    mode, ablation = _request_mode(payload, current_user)
    result = await service.ask(
        db,
        question=payload.question,
        mode=mode,
        session_id=payload.session_id,
        grade=payload.grade or current_user.grade,
        student_type=payload.student_type or current_user.student_type,
        student_type_explicit=bool(payload.student_type)
        and payload.student_type_explicit,
        user_id=current_user.id,
        clarification_asked=payload.clarification_asked,
        ablation=ablation,
        persist=True,
    )
    return _to_ask_response(payload, result)


@router.post(
    "/stream",
    summary="SSE 流式政策问答",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": "trace / citations / clarification / token / done 事件流",
        }
    },
)
async def stream(
    payload: AskRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    service: QAService = Depends(get_qa_service),
    rate_limiter: QaRateLimiter = Depends(get_qa_rate_limiter),
) -> StreamingResponse:
    session_id = payload.session_id
    # 先确认会话归属，避免非法 session_id 也消耗用户限流配额。
    await service.validate_session_access(
        db,
        session_id=session_id,
        user_id=current_user.id,
    )
    await rate_limiter.check(current_user.id, current_user.role)
    mode, ablation = _request_mode(payload, current_user)

    async def event_generator():
        try:
            async for event in service.stream_ask(
                db,
                question=payload.question,
                mode=mode,
                session_id=session_id,
                grade=payload.grade or current_user.grade,
                student_type=payload.student_type or current_user.student_type,
                student_type_explicit=bool(payload.student_type)
                and payload.student_type_explicit,
                user_id=current_user.id,
                clarification_asked=payload.clarification_asked,
                ablation=ablation,
                persist=True,
            ):
                if event.event == "__heartbeat__":
                    yield ": ping\n\n"
                    continue
                data = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
                yield f"event: {event.event}\ndata: {data}\n\n"
        except Exception:
            logger.exception("SSE 流式响应异常")
            await db.rollback()
            error = {
                "qa_record_id": None,
                "session_id": session_id,
                "answer": "",
                "has_version_conflict": False,
                "is_abstained": True,
                "latency_ms": 0,
                "tokens": {"prompt_tokens": 0, "completion_tokens": 0},
                "degraded": True,
                "error": {
                    "code": "STREAM_ERROR",
                    "message": "流式回答已中断，请稍后重试",
                },
            }
            yield (
                "event: done\n"
                f"data: {json.dumps(error, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/sessions",
    response_model=QaSessionListResponse,
    summary="获取当前用户历史会话",
)
async def list_sessions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> QaSessionListResponse:
    sessions = list(
        await db.scalars(
            select(QaSession)
            .where(QaSession.user_id == current_user.id)
            .order_by(QaSession.updated_at.desc(), QaSession.id.desc())
        )
    )
    if not sessions:
        return QaSessionListResponse(items=[], total=0)
    counts = dict(
        (
            await db.execute(
                select(QaRecord.session_id, func.count(QaRecord.id))
                .where(QaRecord.session_id.in_([session.id for session in sessions]))
                .group_by(QaRecord.session_id)
            )
        ).all()
    )
    return QaSessionListResponse(
        items=[
            QaSessionSummary(
                id=session.id,
                title=session.title,
                created_at=session.created_at,
                updated_at=session.updated_at,
                record_count=int(counts.get(session.id, 0)),
            )
            for session in sessions
        ],
        total=len(sessions),
    )


@router.get(
    "/sessions/{session_id}",
    response_model=QaSessionDetailResponse,
    summary="获取单个会话及全部问答记录",
)
async def get_session(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> QaSessionDetailResponse:
    qa_session = await _owned_session(db, session_id, current_user.id)
    records = list(
        await db.scalars(
            select(QaRecord)
            .where(QaRecord.session_id == qa_session.id)
            .order_by(QaRecord.created_at, QaRecord.id)
        )
    )
    latest_feedback: dict[int, str] = {}
    if records:
        feedback_rows = list(
            await db.scalars(
                select(Feedback)
                .where(
                    Feedback.qa_record_id.in_([record.id for record in records]),
                    Feedback.user_id == current_user.id,
                )
                .order_by(Feedback.created_at.desc(), Feedback.id.desc())
            )
        )
        for feedback in feedback_rows:
            latest_feedback.setdefault(feedback.qa_record_id, feedback.rating)
    return QaSessionDetailResponse(
        session=QaSessionSummary(
            id=qa_session.id,
            title=qa_session.title,
            created_at=qa_session.created_at,
            updated_at=qa_session.updated_at,
            record_count=len(records),
        ),
        records=[
            QaRecordItem(
                id=record.id,
                question=record.question,
                answer=record.answer,
                mode=record.mode,
                citations=[
                    Citation.model_validate(item)
                    for item in (record.citations_json or [])
                ],
                trace=record.trace_json or {},
                has_version_conflict=record.has_version_conflict,
                is_abstained=record.is_abstained,
                latency_ms=record.latency_ms,
                prompt_tokens=record.prompt_tokens,
                completion_tokens=record.completion_tokens,
                created_at=record.created_at,
                user_feedback=latest_feedback.get(record.id),
            )
            for record in records
        ],
    )


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除指定会话",
)
async def delete_session(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    qa_session = await _owned_session(db, session_id, current_user.id)
    record_ids = select(QaRecord.id).where(QaRecord.session_id == qa_session.id)
    await db.execute(delete(Feedback).where(Feedback.qa_record_id.in_(record_ids)))
    await db.execute(delete(QaRecord).where(QaRecord.session_id == qa_session.id))
    await db.delete(qa_session)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _owned_session(
    db: AsyncSession,
    session_id: int,
    user_id: int,
) -> QaSession:
    qa_session = await db.get(QaSession, session_id)
    if qa_session is None:
        raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
    if qa_session.user_id != user_id:
        raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")
    return qa_session
