"""同步问答接口：G0 / G1 / G2。"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_qa_service
from app.core.database import get_db
from app.models.user import User
from app.schemas.qa import AskRequest, AskResponse, Citation
from app.services.qa.service import QAService

router = APIRouter(prefix="/qa", tags=["问答"])


@router.post("/ask", response_model=AskResponse, summary="同步政策问答")
async def ask(
    payload: AskRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    service: QAService = Depends(get_qa_service),
) -> AskResponse:
    result = await service.ask(
        db,
        question=payload.question,
        mode=payload.mode,
        session_id=payload.session_id,
        grade=payload.grade or current_user.grade,
        student_type=payload.student_type or current_user.student_type,
        user_id=current_user.id,
    )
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
        trace=result.trace,
    )
