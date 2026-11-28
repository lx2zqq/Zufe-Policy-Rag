"""问答反馈表。"""

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ID_TYPE, Base, CreatedAtMixin


class Feedback(Base, CreatedAtMixin):
    __tablename__ = "feedbacks"
    __table_args__ = (
        CheckConstraint("rating IN ('helpful', 'unhelpful')", name="rating"),
        CheckConstraint(
            "issue_tag IS NULL OR issue_tag IN "
            "('wrong_version', 'missing_citation', 'outdated_notice', 'hallucination', 'other')",
            name="issue_tag",
        ),
        CheckConstraint(
            "admin_status IN ('pending', 'reviewed', 'resolved')", name="admin_status"
        ),
        Index("ix_feedbacks_admin_status", "admin_status"),
        Index("ix_feedbacks_qa_record_id", "qa_record_id"),
        Index("ix_feedbacks_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    qa_record_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("qa_records.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    rating: Mapped[str] = mapped_column(String(20), nullable=False)
    issue_tag: Mapped[str | None] = mapped_column(String(30), nullable=True)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    admin_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
