"""Phase 16.4：大文档邻接扩展优先级与流程清单双群体范围判定。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.qa.process_matcher import (
    _checklist_matches_student_type,
    _checklist_student_scope,
    match_process_checklists,
)
from app.services.retrieval.hybrid_retriever import (
    ANCHOR_MAX_CHUNKS,
    HybridRetriever,
)
from app.services.retrieval.types import RetrievalCandidate


@pytest_asyncio.fixture
async def db_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _chunk_content(index: int) -> str:
    """每条约 300 Token，保证 16 条候选会超出 4000 Token 预算。"""

    return (
        f"第{index}条：本条为长文档邻接扩展测试条款，编号{index:02d}。"
        + "学校相关管理工作应当按照本办法规定的条件和程序办理。" * 12
    )


async def _seed_long_document(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[PolicyDocument, dict[int, PolicyChunk]]:
    async with factory() as session:
        document = PolicyDocument(
            title="浙江财经大学长文档邻接扩展测试办法",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/phase16-4.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["all"],
            content_hash="e" * 64,
        )
        session.add(document)
        await session.flush()
        chunks = [
            PolicyChunk(
                document_id=document.id,
                chunk_index=index,
                clause_number=f"第{index}条",
                content=_chunk_content(index),
            )
            for index in range(45)
        ]
        session.add_all(chunks)
        await session.commit()
        return document, {chunk.chunk_index: chunk for chunk in chunks}


@pytest.mark.asyncio
async def test_long_document_neighbor_expansion_keeps_late_seeds(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    document, chunks_by_index = await _seed_long_document(db_factory)
    # 精排顺序故意打乱：靠后的 28、42 必须与靠前的 4 一同保留。
    seed_indexes = [42, 4, 0, 28, 36, 12, 8]
    seeds = [
        RetrievalCandidate(
            key=f"policy:{chunks_by_index[index].id}",
            source_type="正式政策",
            content=chunks_by_index[index].content,
            doc_title=document.title,
            doc_id=document.id,
            chunk_id=chunks_by_index[index].id,
        )
        for index in seed_indexes
    ]
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=None,
        deepseek=None,
    )

    async with db_factory() as session:
        retriever.session = session
        candidates = await retriever._load_anchor_neighbor_candidates(  # noqa: SLF001
            document.id,
            seeds,
        )

    assert candidates is not None
    index_by_chunk_id = {
        chunk.id: index for index, chunk in chunks_by_index.items()
    }
    result_indexes = [
        index_by_chunk_id[candidate.chunk_id] for candidate in candidates
    ]
    assert result_indexes == sorted(result_indexes)
    assert {4, 28, 42} <= set(result_indexes)
    # 邻接候选超预算后确实发生裁剪，但裁剪不能命中高分种子。
    assert len(candidates) < ANCHOR_MAX_CHUNKS
    retained_by_index = {
        index_by_chunk_id[candidate.chunk_id]: candidate.content
        for candidate in candidates
    }
    assert retained_by_index[28] == chunks_by_index[28].content
    assert retained_by_index[42] == chunks_by_index[42].content


def _checklist(process_name: str, basis_clauses: object) -> ProcessChecklist:
    return ProcessChecklist(
        process_name=process_name,
        category="学籍",
        steps_json={"steps": ["提交申请"], "basis_clauses": basis_clauses},
    )


def test_checklist_shared_by_undergraduate_and_graduate_is_common_scope() -> None:
    checklist = _checklist(
        "休学办理",
        [
            "《浙江财经大学本科生学籍管理规定》",
            "《浙江财经大学研究生学籍管理规定》",
        ],
    )

    assert _checklist_student_scope(checklist) is None
    assert _checklist_matches_student_type(checklist, "本科生") is True
    assert _checklist_matches_student_type(checklist, "硕士研究生") is True

    for student_type in ("本科生", "研究生"):
        matched = match_process_checklists(
            [checklist],
            question="休学怎么办理",
            policy_topic="休学",
            student_type=student_type,
        )
        assert matched == [checklist]
