"""学生反馈 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Rating = Literal["helpful", "unhelpful"]
IssueTag = Literal[
    "wrong_version",
    "missing_citation",
    "outdated_notice",
    "hallucination",
    "other",
]
AdminStatus = Literal["pending", "reviewed", "resolved"]


class FeedbackCreate(BaseModel):
    qa_record_id: int = Field(gt=0)
    rating: Rating
    issue_tag: IssueTag | None = None
    comment: str | None = Field(default=None, max_length=2000)


class FeedbackResponse(BaseModel):
    id: int
    qa_record_id: int
    user_id: int | None = None
    rating: Rating
    issue_tag: IssueTag | None = None
    comment: str | None = None
    admin_status: AdminStatus
    admin_note: str | None = None
    created_at: datetime
