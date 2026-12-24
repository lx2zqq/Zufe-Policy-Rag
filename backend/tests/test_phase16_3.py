"""Phase 16.3：通知多切片证据保留、首段补全与校历整片召回。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import NoticeChunk, NoticeSnapshot
from app.services.agent.state import AgentState
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.retrieval.bm25_index import Bm25Hit, Bm25NoticeEntry
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.types import Evidence, QuerySlots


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


class DisabledEmbedding:
    is_configured = False


class FakeReranker:
    is_configured = True

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
    ) -> RerankOutcome:
        items = [RerankItem(index=index, score=0.9) for index in range(len(documents))]
        return RerankOutcome(
            items=items[: top_n or len(items)],
            metadata=CallMetadata(provider="fake", model="fake-reranker"),
            fallback_used=False,
        )


class FakeNoticeBM25:
    """只返回指定切片的假 BM25，用于模拟“仅末尾切片命中”。"""

    def __init__(self, entry: Bm25NoticeEntry) -> None:
        self.entry = entry

    def search_notices(
        self,
        query: str,
        *,
        top_k: int = 20,
        include_expired: bool = False,
        only_expired: bool = False,
        notice_type: str | None = None,
    ) -> list[Bm25Hit]:
        archived = self.entry.is_expired and not self.entry.keep_forever
        if only_expired and not archived:
            return []
        if not include_expired and archived:
            return []
        if notice_type is not None and self.entry.notice_type != notice_type:
            return []
        return [Bm25Hit(entry=self.entry, score=1.0)][:top_k]


async def _seed_notice(
    factory: async_sessionmaker[AsyncSession],
    *,
    title: str,
    notice_type: str,
    contents: list[str],
) -> tuple[NoticeSnapshot, list[NoticeChunk]]:
    async with factory() as session:
        notice = NoticeSnapshot(
            title=title,
            source_portal="jwc" if notice_type == "calendar" else "xsgl",
            notice_type=notice_type,
            source_url="https://example.edu/notice",
            content="\n".join(contents),
        )
        session.add(notice)
        await session.flush()
        chunks = [
            NoticeChunk(
                notice_id=notice.id,
                chunk_index=index,
                content=content,
            )
            for index, content in enumerate(contents)
        ]
        session.add_all(chunks)
        await session.commit()
        return notice, chunks


def _notice_entry(notice: NoticeSnapshot, chunk: NoticeChunk) -> Bm25NoticeEntry:
    return Bm25NoticeEntry(
        chunk_id=chunk.id,
        notice_id=notice.id,
        title=notice.title,
        section_title=chunk.section_title,
        source_portal=notice.source_portal,
        notice_type=notice.notice_type,
        content=chunk.content,
        source_url=notice.source_url,
        publish_date=None,
        fetched_at=None,
        is_expired=notice.is_expired,
    )


def test_agent_state_keeps_distinct_notice_chunks() -> None:
    state = AgentState(
        question="第一学期选课时间是什么时候？",
        slots=QuerySlots(intent="notice_query"),
    )
    first_chunk = Evidence(
        index=0,
        source_type="时效通知",
        content="第一段：选课时间为9月1日至9月7日。",
        doc_title="关于第一学期选课工作的通知",
        notice_id=7,
        notice_chunk_id=70,
    )
    last_chunk = Evidence(
        index=0,
        source_type="时效通知",
        content="第三段：咨询电话 0571-12345678。",
        doc_title="关于第一学期选课工作的通知",
        notice_id=7,
        notice_chunk_id=72,
    )
    duplicate_chunk = Evidence(
        index=0,
        source_type="时效通知",
        content="第一段：选课时间为9月1日至9月7日。",
        doc_title="关于第一学期选课工作的通知",
        notice_id=7,
        notice_chunk_id=70,
    )

    added = state.add_evidence([first_chunk, last_chunk, duplicate_chunk])

    assert added == 2
    assert [item.notice_chunk_id for item in state.evidence_pool] == [70, 72]


@pytest.mark.asyncio
async def test_long_notice_last_chunk_hit_backfills_first_chunk(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    notice, chunks = await _seed_notice(
        db_factory,
        title="关于2026-2027学年第一学期选课工作的通知",
        notice_type="notice",
        contents=[
            "选课时间为2026年9月1日至9月7日，逾期不再补选。",
            "选课操作说明与课程容量限制。",
            "咨询电话：0571-12345678。",
        ],
    )
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeNoticeBM25(_notice_entry(notice, chunks[2])),
    )

    async with db_factory() as session:
        retriever.session = session
        candidates, trace = await retriever._retrieve_notices(  # noqa: SLF001
            "选课咨询电话",
            None,
            slots=QuerySlots(intent="notice_query"),
        )

    assert [candidate.notice_chunk_id for candidate in candidates] == [
        chunks[0].id,
        chunks[2].id,
    ]
    assert trace["notice_first_chunk_added"] == 1
    assert trace["notice_first_chunk_notice_ids"] == [notice.id]


@pytest.mark.asyncio
async def test_calendar_second_semester_hit_includes_first_semester(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    notice, chunks = await _seed_notice(
        db_factory,
        title="浙江财经大学2026-2027学年校历",
        notice_type="calendar",
        contents=[
            "第一学期：9月1日开学，1月18日放寒假。",
            "第二学期：2月23日开学，7月6日放暑假。",
        ],
    )
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeNoticeBM25(_notice_entry(notice, chunks[1])),
    )

    async with db_factory() as session:
        retriever.session = session
        candidates, trace = await retriever._retrieve_notices(  # noqa: SLF001
            "第二学期什么时候开学",
            None,
            slots=QuerySlots(intent="notice_query"),
        )

    assert [candidate.notice_chunk_id for candidate in candidates] == [
        chunks[0].id,
        chunks[1].id,
    ]
    assert all(candidate.source_type == "校历" for candidate in candidates)
    assert trace["calendar_expanded_notice_ids"] == [notice.id]
