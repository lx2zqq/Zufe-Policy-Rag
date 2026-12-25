"""时效通知快照与办事流程清单表。"""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import EMBEDDING_TYPE, ID_TYPE, JSON_TYPE, Base, CreatedAtMixin


class NoticeSnapshot(Base):
    __tablename__ = "notice_snapshots"
    __table_args__ = (
        UniqueConstraint("source_url", name="uq_notice_snapshots_source_url"),
        CheckConstraint(
            "source_portal IN ('open', 'zufe', 'xsgl', 'jwc')", name="source_portal"
        ),
        CheckConstraint(
            "notice_type IN ('notice', 'guide', 'calendar')", name="notice_type"
        ),
        Index("ix_notice_snapshots_type_expired", "notice_type", "is_expired"),
        Index("ix_notice_snapshots_academic_year", "academic_year"),
        Index(
            "ix_notice_snapshots_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    source_portal: Mapped[str] = mapped_column(String(10), nullable=False)
    notice_type: Mapped[str] = mapped_column(String(20), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    publish_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 仅由标题、正文与附件链接派生的确定性哈希，用于来源漂移检测。
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attachment_links: Mapped[list[Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    # 归属学年（如 "2026-2027"），由标题/正文显式学年或发布日期推导，作为归档唯一边界。
    academic_year: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_expired: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # 人工调整归档状态时写入；非 None 时同步重放不再按规则自动改写。
    is_expired_override: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    # 列表置顶显示：仅影响通知列表排序与「置顶」标签展示，与生命周期及检索彻底解耦。
    is_pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # 长期保留：仅控制生命周期（跨学年豁免自动归档与清理，常驻活跃与检索库），不影响排序。
    keep_forever: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # 兼容平滑迁移保留；新检索与向量化统一使用 NoticeChunk。
    embedding: Mapped[list[float] | None] = mapped_column(EMBEDDING_TYPE, nullable=True)


class NoticeChunk(Base, CreatedAtMixin):
    """通知正文切片，承载切片级向量与 BM25 召回。"""

    __tablename__ = "notice_chunks"
    __table_args__ = (
        Index("ix_notice_chunks_notice_id", "notice_id"),
        Index(
            "ix_notice_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    notice_id: Mapped[int] = mapped_column(
        ID_TYPE,
        ForeignKey("notice_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(EMBEDDING_TYPE, nullable=True)


class ProcessChecklist(Base):
    __tablename__ = "process_checklists"
    __table_args__ = (UniqueConstraint("process_name", name="uq_process_checklists_process_name"),)

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    process_name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    steps_json: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=dict,
        server_default=text("'{}'"),
    )
    source_doc_ids: Mapped[list[int]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    source_notice_ids: Mapped[list[int]] = mapped_column(
        JSON_TYPE,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProcessChecklistTombstone(Base, CreatedAtMixin):
    """手工删除/改名后的流程名称墓碑，防止同步重放重建默认清单。"""

    __tablename__ = "process_checklist_tombstones"
    __table_args__ = (
        UniqueConstraint(
            "process_name",
            name="uq_process_checklist_tombstones_process_name",
        ),
    )

    id: Mapped[int] = mapped_column(ID_TYPE, primary_key=True, autoincrement=True)
    process_name: Mapped[str] = mapped_column(String(200), nullable=False)
