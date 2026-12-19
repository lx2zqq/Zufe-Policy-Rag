"""问答会话与问答记录表。"""

from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import text

from app.models.base import ID_TYPE, JSON_TYPE, Base, CreatedAtMixin, TimestampMixin


class QaSession(Base, TimestampMixin):
    __tablename__ = "qa_sessions"
    __table_args__ = (Index("ix_qa_sessions_user_updated", "user_id", "updated_at"),)

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        ID_TYPE, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(
        String(200), nullable=False, default="新会话", server_default="新会话"
    )


class QaRecord(Base, CreatedAtMixin):
    __tablename__ = "qa_records"
    __table_args__ = (
        CheckConstraint("mode IN ('G0', 'G1', 'G2', 'G3')", name="mode"),
        CheckConstraint(
            "status IN ('streaming', 'completed', 'aborted', 'failed')",
            name="status",
        ),
        Index("ix_qa_records_session_created", "session_id", "created_at"),
        Index("ix_qa_records_mode", "mode"),
        Index("ix_qa_records_status", "status"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("qa_sessions.id", ondelete="CASCADE"), nullable=False
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(2), nullable=False, default="G3", server_default="G3")
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="completed",
        server_default=text("'completed'"),
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    slots_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, nullable=False, default=dict, server_default=text("'{}'")
    )
    citations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_TYPE, nullable=False, default=list, server_default=text("'[]'")
    )
    trace_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, nullable=False, default=dict, server_default=text("'{}'")
    )
    has_version_conflict: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_abstained: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
