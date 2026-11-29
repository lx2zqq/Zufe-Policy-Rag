"""问答反馈提交接口。"""

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.errors import AppError
from app.models.feedback import Feedback
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.schemas.feedback import FeedbackCreate, FeedbackResponse

router = APIRouter(prefix="/feedback", tags=["反馈"])


@router.post(
    "",
    response_model=FeedbackResponse,
    status_code=status.HTTP_201_CREATED,
    summary="提交问答反馈",
)
async def create_feedback(
    payload: FeedbackCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FeedbackResponse:
    record = await db.get(QaRecord, payload.qa_record_id)
    if record is None:
        raise AppError(404, "QA_RECORD_NOT_FOUND", "问答记录不存在")
    qa_session = await db.get(QaSession, record.session_id)
    if qa_session is None or qa_session.user_id != current_user.id:
        raise AppError(403, "QA_RECORD_FORBIDDEN", "无权评价该问答记录")

    feedback = Feedback(
        qa_record_id=record.id,
        user_id=current_user.id,
        rating=payload.rating,
        issue_tag=payload.issue_tag,
        comment=payload.comment.strip() if payload.comment else None,
    )
    db.add(feedback)
    await db.commit()
    await db.refresh(feedback)
    return FeedbackResponse(
        id=feedback.id,
        qa_record_id=feedback.qa_record_id,
        user_id=feedback.user_id,
        rating=feedback.rating,
        issue_tag=feedback.issue_tag,
        comment=feedback.comment,
        admin_status=feedback.admin_status,
        admin_note=feedback.admin_note,
        created_at=feedback.created_at,
    )
