"""新增通知内容哈希并回填现有快照。

Revision ID: 0009_notice_content_hash
Revises: 0008_policy_evaluation_draft
Create Date: 2026-12-18
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0009_notice_content_hash"
down_revision: str | None = "0008_policy_evaluation_draft"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _normalize_links(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return list(raw)


def _content_hash(title: str | None, content: str | None, links: Any) -> str:
    payload = {
        "title": title or "",
        "content": content or "",
        "attachment_links": _normalize_links(links),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "notice_snapshots",
        sa.Column("content_hash", sa.String(length=64), nullable=True),
    )
    rows = bind.execute(
        sa.text(
            "SELECT id, title, content, attachment_links FROM notice_snapshots"
        )
    ).all()
    for row in rows:
        digest = _content_hash(row.title, row.content, row.attachment_links)
        bind.execute(
            sa.text(
                "UPDATE notice_snapshots SET content_hash = :digest WHERE id = :row_id"
            ),
            {"digest": digest, "row_id": int(row.id)},
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("notice_snapshots", recreate="always") as batch_op:
            batch_op.drop_column("content_hash")
    else:
        op.drop_column("notice_snapshots", "content_hash")
