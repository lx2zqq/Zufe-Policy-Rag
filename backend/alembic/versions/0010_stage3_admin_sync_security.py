"""阶段 3：通知覆盖标记、URL 唯一约束、墓碑表与用户令牌版本。

Revision ID: 0010_stage3_admin_sync_security
Revises: 0009_notice_content_hash
Create Date: 2026-12-18
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from alembic import op

revision: str = "0010_stage3_admin_sync_security"
down_revision: str | None = "0009_notice_content_hash"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ID_TYPE = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
NOTICE_URL_UNIQUE = "uq_notice_snapshots_source_url"


def _as_timestamp(value: Any) -> float:
    if isinstance(value, datetime):
        parsed = value if value.tzinfo else value.replace(tzinfo=UTC)
        return parsed.timestamp()
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return 0.0
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    return 0.0


def _decode_ids(raw: Any) -> list[int]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for value in raw:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def _dedupe_notice_snapshots(bind: sa.Connection) -> None:
    """按 source_url 安全去重：保留最新快照并迁移切片/流程引用。"""

    rows = (
        bind.execute(
            sa.text(
                "SELECT id, source_url, content, content_hash, fetched_at "
                "FROM notice_snapshots ORDER BY id"
            )
        )
        .mappings()
        .all()
    )
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row["source_url"]), []).append(row)

    replace_map: dict[int, int] = {}
    for group in groups.values():
        if len(group) <= 1:
            continue
        keeper = max(
            group,
            key=lambda row: (_as_timestamp(row["fetched_at"]), int(row["id"])),
        )
        keeper_id = int(keeper["id"])
        duplicates = [row for row in group if int(row["id"]) != keeper_id]

        if not (keeper["content"] or "").strip():
            donor = next(
                (row for row in duplicates if (row["content"] or "").strip()),
                None,
            )
            if donor is not None:
                bind.execute(
                    sa.text(
                        "UPDATE notice_snapshots "
                        "SET content = :content, content_hash = :content_hash "
                        "WHERE id = :keeper_id"
                    ),
                    {
                        "content": donor["content"],
                        "content_hash": donor["content_hash"] or keeper["content_hash"],
                        "keeper_id": keeper_id,
                    },
                )

        keeper_chunks = int(
            bind.execute(
                sa.text(
                    "SELECT COUNT(*) FROM notice_chunks WHERE notice_id = :notice_id"
                ),
                {"notice_id": keeper_id},
            ).scalar()
            or 0
        )
        for duplicate in duplicates:
            duplicate_id = int(duplicate["id"])
            replace_map[duplicate_id] = keeper_id
            duplicate_chunks = int(
                bind.execute(
                    sa.text(
                        "SELECT COUNT(*) FROM notice_chunks WHERE notice_id = :notice_id"
                    ),
                    {"notice_id": duplicate_id},
                ).scalar()
                or 0
            )
            if keeper_chunks == 0 and duplicate_chunks > 0:
                bind.execute(
                    sa.text(
                        "UPDATE notice_chunks SET notice_id = :keeper_id "
                        "WHERE notice_id = :duplicate_id"
                    ),
                    {"keeper_id": keeper_id, "duplicate_id": duplicate_id},
                )
                keeper_chunks = duplicate_chunks
            else:
                bind.execute(
                    sa.text("DELETE FROM notice_chunks WHERE notice_id = :notice_id"),
                    {"notice_id": duplicate_id},
                )
            bind.execute(
                sa.text("DELETE FROM notice_snapshots WHERE id = :notice_id"),
                {"notice_id": duplicate_id},
            )

    if not replace_map:
        return

    checklists = (
        bind.execute(
            sa.text("SELECT id, source_notice_ids FROM process_checklists")
        )
        .mappings()
        .all()
    )
    for checklist in checklists:
        original_ids = _decode_ids(checklist["source_notice_ids"])
        migrated: list[int] = []
        changed = False
        for notice_id in original_ids:
            mapped = replace_map.get(notice_id, notice_id)
            if mapped != notice_id:
                changed = True
            if mapped not in migrated:
                migrated.append(mapped)
        if not changed and len(migrated) == len(original_ids):
            continue
        payload = json.dumps(migrated, ensure_ascii=False)
        if bind.dialect.name == "postgresql":
            bind.execute(
                sa.text(
                    "UPDATE process_checklists "
                    "SET source_notice_ids = CAST(:ids AS jsonb) WHERE id = :id"
                ),
                {"ids": payload, "id": int(checklist["id"])},
            )
        else:
            bind.execute(
                sa.text(
                    "UPDATE process_checklists "
                    "SET source_notice_ids = :ids WHERE id = :id"
                ),
                {"ids": payload, "id": int(checklist["id"])},
            )


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column(
        "notice_snapshots",
        sa.Column("is_expired_override", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "policy_documents",
        sa.Column("status_override", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )

    op.create_table(
        "policy_relation_tombstones",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("new_doc_id", ID_TYPE, nullable=False),
        sa.Column("old_doc_id", ID_TYPE, nullable=False),
        sa.Column("relation_type", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["new_doc_id"],
            ["policy_documents.id"],
            name="fk_policy_relation_tombstones_new_doc_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["old_doc_id"],
            ["policy_documents.id"],
            name="fk_policy_relation_tombstones_old_doc_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_relation_tombstones"),
        sa.UniqueConstraint(
            "new_doc_id",
            "old_doc_id",
            "relation_type",
            name="uq_policy_relation_tombstones_new_old_type",
        ),
    )

    op.create_table(
        "process_checklist_tombstones",
        sa.Column("id", ID_TYPE, autoincrement=True, nullable=False),
        sa.Column("process_name", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_process_checklist_tombstones"),
        sa.UniqueConstraint(
            "process_name",
            name="uq_process_checklist_tombstones_process_name",
        ),
    )

    _dedupe_notice_snapshots(bind)
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("notice_snapshots", recreate="always") as batch_op:
            batch_op.create_unique_constraint(
                NOTICE_URL_UNIQUE,
                ["source_url"],
            )
    else:
        op.create_unique_constraint(
            NOTICE_URL_UNIQUE,
            "notice_snapshots",
            ["source_url"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("notice_snapshots", recreate="always") as batch_op:
            batch_op.drop_constraint(NOTICE_URL_UNIQUE, type_="unique")
    else:
        op.drop_constraint(NOTICE_URL_UNIQUE, "notice_snapshots", type_="unique")
    op.drop_table("process_checklist_tombstones")
    op.drop_table("policy_relation_tombstones")
    op.drop_column("users", "token_version")
    op.drop_column("policy_documents", "status_override")
    op.drop_column("notice_snapshots", "is_expired_override")
