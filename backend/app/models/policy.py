"""政策文档、版本关系与条款片段表。"""

from datetime import date
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    EMBEDDING_TYPE,
    ID_TYPE,
    JSON_TYPE,
    Base,
    CreatedAtMixin,
    TimestampMixin,
)

STUDENT_QA_EXCLUDED_CATEGORY = "学生问答隔离"


class PolicyDocument(Base, TimestampMixin):
    __tablename__ = "policy_documents"
    __table_args__ = (
        UniqueConstraint("content_hash", name="uq_policy_documents_content_hash"),
        CheckConstraint(
            "source_portal IN ('open', 'zufe', 'xsgl', 'jwc')", name="source_portal"
        ),
        CheckConstraint(
            "status IN ('effective', 'repealed', 'pending_review')", name="status"
        ),
        Index("ix_policy_documents_status", "status"),
        Index("ix_policy_documents_doc_number", "doc_number"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    doc_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    source_portal: Mapped[str] = mapped_column(String(10), nullable=False)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    attachment_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending_review", server_default="pending_review"
    )
    # 管理端显式设置效力状态时写入，同步重放与自动废止不得覆盖。
    status_override: Mapped[str | None] = mapped_column(String(20), nullable=True)
    applicable_grades: Mapped[list[str]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=lambda: ["all"],
        server_default=text("'[\"all\"]'"),
    )
    applicable_student_types: Mapped[list[str]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=lambda: ["all"],
        server_default=text("'[\"all\"]'"),
    )
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class PolicyRelation(Base, CreatedAtMixin):
    __tablename__ = "policy_relations"
    __table_args__ = (
        UniqueConstraint(
            "new_doc_id",
            "old_doc_id",
            "relation_type",
            name="uq_policy_relations_new_old_type",
        ),
        CheckConstraint(
            "relation_type IN ('repeals', 'amends', 'supersedes')", name="relation_type"
        ),
        CheckConstraint("new_doc_id <> old_doc_id", name="different_documents"),
        Index("ix_policy_relations_new_doc_id", "new_doc_id"),
        Index("ix_policy_relations_old_doc_id", "old_doc_id"),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    new_doc_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    old_doc_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    relation_type: Mapped[str] = mapped_column(String(20), nullable=False)
    evidence_clause: Mapped[str | None] = mapped_column(Text, nullable=True)


class PolicyRelationTombstone(Base, CreatedAtMixin):
    """手工删除的关系墓碑，防止同步重放依据正文重新抽出同一关系。"""

    __tablename__ = "policy_relation_tombstones"
    __table_args__ = (
        UniqueConstraint(
            "new_doc_id",
            "old_doc_id",
            "relation_type",
            name="uq_policy_relation_tombstones_new_old_type",
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    new_doc_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    old_doc_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    relation_type: Mapped[str] = mapped_column(String(20), nullable=False)


class PolicyChunk(Base, CreatedAtMixin):
    __tablename__ = "policy_chunks"
    __table_args__ = (
        Index("ix_policy_chunks_document_id", "document_id"),
        Index(
            "ix_policy_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ID_TYPE, ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    clause_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    section_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(EMBEDDING_TYPE, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
