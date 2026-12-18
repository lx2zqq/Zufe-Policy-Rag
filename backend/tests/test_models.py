"""校验业务表、关键约束与 pgvector 索引是否与 SPEC 第 5 节一致。"""

from pgvector.sqlalchemy import Vector

from app.models import Base
from app.models.assistance import PersonalTask, PolicyRule
from app.models.notice import NoticeChunk, NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk
from app.models.user import User

EXPECTED_TABLES = {
    "users",
    "policy_documents",
    "policy_relations",
    "policy_relation_tombstones",
    "policy_chunks",
    "notice_snapshots",
    "notice_chunks",
    "process_checklists",
    "process_checklist_tombstones",
    "qa_sessions",
    "qa_records",
    "feedbacks",
    "policy_rules",
    "policy_evaluations",
    "policy_evaluation_items",
    "personal_tasks",
    "personal_task_items",
}


def test_all_business_tables_exist() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_vector_columns_use_1024_dimensions() -> None:
    chunk_embedding = PolicyChunk.__table__.c.embedding.type
    notice_embedding = NoticeSnapshot.__table__.c.embedding.type
    notice_chunk_embedding = NoticeChunk.__table__.c.embedding.type

    assert isinstance(chunk_embedding, Vector)
    assert chunk_embedding.dim == 1024
    assert isinstance(notice_embedding, Vector)
    assert notice_embedding.dim == 1024
    assert isinstance(notice_chunk_embedding, Vector)
    assert notice_chunk_embedding.dim == 1024


def test_hnsw_indexes_are_declared() -> None:
    chunk_indexes = {index.name: index for index in PolicyChunk.__table__.indexes}
    notice_indexes = {index.name: index for index in NoticeSnapshot.__table__.indexes}
    notice_chunk_indexes = {
        index.name: index for index in NoticeChunk.__table__.indexes
    }

    chunk_hnsw = chunk_indexes["ix_policy_chunks_embedding_hnsw"]
    notice_hnsw = notice_indexes["ix_notice_snapshots_embedding_hnsw"]
    notice_chunk_hnsw = notice_chunk_indexes["ix_notice_chunks_embedding_hnsw"]

    assert chunk_hnsw.dialect_options["postgresql"]["using"] == "hnsw"
    assert notice_hnsw.dialect_options["postgresql"]["using"] == "hnsw"
    assert notice_chunk_hnsw.dialect_options["postgresql"]["using"] == "hnsw"


def test_users_unique_username_and_process_table() -> None:
    usernames = {
        constraint.name for constraint in User.__table__.constraints if constraint.name
    }
    process_unique = {
        constraint.name
        for constraint in ProcessChecklist.__table__.constraints
        if constraint.name
    }

    assert "uq_users_username" in usernames
    assert "uq_process_checklists_process_name" in process_unique
    notice_uniques = {
        constraint.name
        for constraint in NoticeSnapshot.__table__.constraints
        if constraint.name
    }
    assert "uq_notice_snapshots_source_url" in notice_uniques


def test_assistance_partial_unique_indexes_declared() -> None:
    rule_indexes = {index.name: index for index in PolicyRule.__table__.indexes}
    task_indexes = {index.name: index for index in PersonalTask.__table__.indexes}

    active_rule_idx = rule_indexes["uq_policy_rules_active_key"]
    user_eval_idx = task_indexes["uq_personal_tasks_user_evaluation"]

    assert active_rule_idx.unique is True
    assert "where" in active_rule_idx.dialect_options["postgresql"]
    assert "where" in active_rule_idx.dialect_options["sqlite"]
    assert user_eval_idx.unique is True
    assert "where" in user_eval_idx.dialect_options["postgresql"]
    assert "where" in user_eval_idx.dialect_options["sqlite"]
