"""初始化 9 张业务表、向量列与索引。

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # ---------- users ----------
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=50), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=20), server_default="student", nullable=False),
        sa.Column("grade", sa.String(length=10), nullable=True),
        sa.Column(
            "student_type",
            sa.String(length=20),
            server_default="本科生",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('student', 'admin')", name="role"),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("username", name="uq_users_username"),
    )

    # ---------- policy_documents ----------
    op.create_table(
        "policy_documents",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("doc_number", sa.String(length=100), nullable=True),
        sa.Column("source_portal", sa.String(length=10), nullable=False),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("attachment_url", sa.Text(), nullable=True),
        sa.Column("issue_date", sa.Date(), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending_review",
            nullable=False,
        ),
        sa.Column(
            "applicable_grades",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"all\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "applicable_student_types",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"all\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_portal IN ('open', 'xsgl', 'jwc')",
            name="source_portal",
        ),
        sa.CheckConstraint(
            "status IN ('effective', 'repealed', 'pending_review')",
            name="status",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_documents"),
        sa.UniqueConstraint("content_hash", name="uq_policy_documents_content_hash"),
    )
    op.create_index("ix_policy_documents_status", "policy_documents", ["status"])
    op.create_index("ix_policy_documents_doc_number", "policy_documents", ["doc_number"])

    # ---------- policy_relations ----------
    op.create_table(
        "policy_relations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("new_doc_id", sa.BigInteger(), nullable=False),
        sa.Column("old_doc_id", sa.BigInteger(), nullable=False),
        sa.Column("relation_type", sa.String(length=20), nullable=False),
        sa.Column("evidence_clause", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "relation_type IN ('repeals', 'amends', 'supersedes')",
            name="relation_type",
        ),
        sa.CheckConstraint(
            "new_doc_id <> old_doc_id",
            name="different_documents",
        ),
        sa.ForeignKeyConstraint(
            ["new_doc_id"],
            ["policy_documents.id"],
            name="fk_policy_relations_new_doc_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["old_doc_id"],
            ["policy_documents.id"],
            name="fk_policy_relations_old_doc_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_relations"),
        sa.UniqueConstraint(
            "new_doc_id",
            "old_doc_id",
            "relation_type",
            name="uq_policy_relations_new_old_type",
        ),
    )
    op.create_index("ix_policy_relations_new_doc_id", "policy_relations", ["new_doc_id"])
    op.create_index("ix_policy_relations_old_doc_id", "policy_relations", ["old_doc_id"])

    # ---------- policy_chunks ----------
    op.create_table(
        "policy_chunks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("clause_number", sa.String(length=50), nullable=True),
        sa.Column("section_title", sa.String(length=255), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("embedding", Vector(dim=1024), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["policy_documents.id"],
            name="fk_policy_chunks_document_id_policy_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_policy_chunks"),
    )
    op.create_index("ix_policy_chunks_document_id", "policy_chunks", ["document_id"])
    op.create_index(
        "ix_policy_chunks_embedding_hnsw",
        "policy_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # ---------- notice_snapshots ----------
    op.create_table(
        "notice_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("source_portal", sa.String(length=10), nullable=False),
        sa.Column("notice_type", sa.String(length=20), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("publish_date", sa.Date(), nullable=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column(
            "attachment_links",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "is_expired",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("embedding", Vector(dim=1024), nullable=True),
        sa.CheckConstraint(
            "source_portal IN ('xsgl', 'jwc')",
            name="source_portal",
        ),
        sa.CheckConstraint(
            "notice_type IN ('notice', 'guide', 'calendar')",
            name="notice_type",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notice_snapshots"),
    )
    op.create_index(
        "ix_notice_snapshots_type_expired",
        "notice_snapshots",
        ["notice_type", "is_expired"],
    )
    op.create_index(
        "ix_notice_snapshots_embedding_hnsw",
        "notice_snapshots",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # ---------- process_checklists ----------
    op.create_table(
        "process_checklists",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("process_name", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column(
            "steps_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "source_doc_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "source_notice_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_process_checklists"),
        sa.UniqueConstraint("process_name", name="uq_process_checklists_process_name"),
    )

    # ---------- qa_sessions ----------
    op.create_table(
        "qa_sessions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "title",
            sa.String(length=200),
            server_default="新会话",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_qa_sessions_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_qa_sessions"),
    )
    op.create_index(
        "ix_qa_sessions_user_updated",
        "qa_sessions",
        ["user_id", "updated_at"],
    )

    # ---------- qa_records ----------
    op.create_table(
        "qa_records",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.BigInteger(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(length=2), server_default="G3", nullable=False),
        sa.Column(
            "slots_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "citations_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "trace_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "has_version_conflict",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_abstained",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("mode IN ('G0', 'G1', 'G2', 'G3')", name="mode"),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["qa_sessions.id"],
            name="fk_qa_records_session_id_qa_sessions",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_qa_records"),
    )
    op.create_index(
        "ix_qa_records_session_created",
        "qa_records",
        ["session_id", "created_at"],
    )
    op.create_index("ix_qa_records_mode", "qa_records", ["mode"])

    # ---------- feedbacks ----------
    op.create_table(
        "feedbacks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("qa_record_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("rating", sa.String(length=20), nullable=False),
        sa.Column("issue_tag", sa.String(length=30), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "admin_status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "rating IN ('helpful', 'unhelpful')",
            name="rating",
        ),
        sa.CheckConstraint(
            "issue_tag IS NULL OR issue_tag IN "
            "('wrong_version', 'missing_citation', 'outdated_notice', 'hallucination', 'other')",
            name="issue_tag",
        ),
        sa.CheckConstraint(
            "admin_status IN ('pending', 'reviewed', 'resolved')",
            name="admin_status",
        ),
        sa.ForeignKeyConstraint(
            ["qa_record_id"],
            ["qa_records.id"],
            name="fk_feedbacks_qa_record_id_qa_records",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_feedbacks_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_feedbacks"),
    )
    op.create_index("ix_feedbacks_admin_status", "feedbacks", ["admin_status"])
    op.create_index("ix_feedbacks_qa_record_id", "feedbacks", ["qa_record_id"])
    op.create_index("ix_feedbacks_user_id", "feedbacks", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_feedbacks_user_id", table_name="feedbacks")
    op.drop_index("ix_feedbacks_qa_record_id", table_name="feedbacks")
    op.drop_index("ix_feedbacks_admin_status", table_name="feedbacks")
    op.drop_table("feedbacks")

    op.drop_index("ix_qa_records_mode", table_name="qa_records")
    op.drop_index("ix_qa_records_session_created", table_name="qa_records")
    op.drop_table("qa_records")

    op.drop_index("ix_qa_sessions_user_updated", table_name="qa_sessions")
    op.drop_table("qa_sessions")

    op.drop_table("process_checklists")

    op.drop_index("ix_notice_snapshots_embedding_hnsw", table_name="notice_snapshots")
    op.drop_index("ix_notice_snapshots_type_expired", table_name="notice_snapshots")
    op.drop_table("notice_snapshots")

    op.drop_index("ix_policy_chunks_embedding_hnsw", table_name="policy_chunks")
    op.drop_index("ix_policy_chunks_document_id", table_name="policy_chunks")
    op.drop_table("policy_chunks")

    op.drop_index("ix_policy_relations_old_doc_id", table_name="policy_relations")
    op.drop_index("ix_policy_relations_new_doc_id", table_name="policy_relations")
    op.drop_table("policy_relations")

    op.drop_index("ix_policy_documents_doc_number", table_name="policy_documents")
    op.drop_index("ix_policy_documents_status", table_name="policy_documents")
    op.drop_table("policy_documents")

    op.drop_table("users")
