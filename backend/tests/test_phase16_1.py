"""Phase 16.1：生成预算、思考耗尽重试与检索上下文收敛。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.models.base import Base
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.agent.state import (
    DEFAULT_TOKEN_BUDGET,
    MAX_EVIDENCE_ITEMS,
    AgentState,
)
from app.services.ingestion.chunker import estimate_token_count
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.llm.deepseek import DeepSeekClient
from app.services.retrieval.bm25_index import Bm25Hit, Bm25PolicyEntry
from app.services.retrieval.hybrid_retriever import (
    ANCHOR_MAX_CHUNKS,
    FULL_DOC_MAX_CHUNKS,
    FULL_DOC_MAX_TOKENS,
    HybridRetriever,
)
from app.services.retrieval.types import Evidence, QuerySlots, VersionContext


@pytest_asyncio.fixture
async def policy_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


class FakeBM25:
    def __init__(self, entries: list[Bm25PolicyEntry]) -> None:
        self.entries = entries

    def search_policy(
        self,
        query: str,
        *,
        valid_doc_ids: set[int] | None,
        top_k: int = 20,
    ) -> list[Bm25Hit]:
        hits = [
            Bm25Hit(entry=entry, score=1.0)
            for entry in self.entries
            if valid_doc_ids is None or entry.document_id in valid_doc_ids
        ]
        return hits[:top_k]


async def _seed_document(
    factory: async_sessionmaker[AsyncSession],
    *,
    title: str,
    chunk_count: int,
    content_factory: Any,
    hash_char: str,
) -> tuple[int, list[PolicyChunk]]:
    async with factory() as session:
        document = PolicyDocument(
            title=title,
            doc_number=None,
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/test.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash=hash_char * 64,
        )
        session.add(document)
        await session.flush()
        chunks = [
            PolicyChunk(
                document_id=document.id,
                clause_number=f"第{index + 1}条",
                section_title="第一章 总则",
                content=content_factory(index),
                chunk_index=index,
                metadata_json={},
            )
            for index in range(chunk_count)
        ]
        session.add_all(chunks)
        await session.commit()
        return document.id, chunks


def _policy_entries(
    document_id: int,
    chunks: list[PolicyChunk],
    *,
    title: str,
) -> list[Bm25PolicyEntry]:
    return [
        Bm25PolicyEntry(
            chunk_id=chunk.id,
            document_id=document_id,
            title=title,
            doc_number=None,
            clause_number=chunk.clause_number,
            section_title=chunk.section_title,
            content=chunk.content,
            status="effective",
            source_url="https://open.zufe.edu.cn/info/test.htm",
            source_portal="open",
        )
        for chunk in chunks
    ]


@pytest.mark.asyncio
async def test_chat_retries_with_reasoning_disabled_when_content_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepseek_chat_reasoning_effort", "low")
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        if len(payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "reasoning_content": "长时间思考后耗尽输出预算",
                            },
                            "finish_reason": "length",
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 6144},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "奖学金申请条件[1]。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 20},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = DeepSeekClient(
            api_key="test-key",
            base_url="https://example.invalid",
            model="deepseek-flash",
            max_retries=0,
            client=http_client,
        )
        try:
            result = await client.chat(
                [{"role": "user", "content": "奖学金怎么申请？"}],
                max_tokens=6144,
            )
        finally:
            await client.aclose()

    assert result.content == "奖学金申请条件[1]。"
    assert len(payloads) == 2
    assert payloads[0]["reasoning_effort"] == "low"
    assert payloads[1]["reasoning_effort"] == "none"


_FIRST_REASONING_ONLY_STREAM = (
    'data: {"choices":[{"delta":{"reasoning_content":"先分析政策条款"},'
    '"finish_reason":null}]}\n\n'
    'data: {"choices":[{"delta":{},"finish_reason":"length"}],'
    '"usage":{"prompt_tokens":20,"completion_tokens":2048}}\n\n'
    "data: [DONE]\n\n"
)
_SECOND_CONTENT_STREAM = (
    'data: {"choices":[{"delta":{"content":"满足条件可申请"},"finish_reason":null}]}\n\n'
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
    '"usage":{"prompt_tokens":20,"completion_tokens":8}}\n\n'
    "data: [DONE]\n\n"
)


@pytest.mark.asyncio
async def test_stream_chat_retries_with_reasoning_disabled_when_only_reasoning_arrives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepseek_chat_reasoning_effort", "low")
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        body = (
            _FIRST_REASONING_ONLY_STREAM
            if len(payloads) == 1
            else _SECOND_CONTENT_STREAM
        )
        return httpx.Response(
            200,
            content=body.encode(),
            headers={"Content-Type": "text/event-stream"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = DeepSeekClient(
            api_key="test-key",
            base_url="https://example.invalid",
            model="deepseek-flash",
            max_retries=0,
            client=http_client,
        )
        try:
            chunks = [
                chunk
                async for chunk in client.stream_chat(
                    [{"role": "user", "content": "奖学金怎么申请？"}],
                    max_tokens=6144,
                )
            ]
        finally:
            await client.aclose()

    assert "".join(chunk.delta for chunk in chunks) == "满足条件可申请"
    assert chunks[-1].finish_reason == "stop"
    assert len(payloads) == 2
    assert payloads[0]["reasoning_effort"] == "low"
    assert payloads[1]["reasoning_effort"] == "none"


@pytest.mark.asyncio
async def test_full_document_candidates_respect_chunk_and_token_limits(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    small_id, small_chunks = await _seed_document(
        policy_db,
        title="小文档",
        chunk_count=FULL_DOC_MAX_CHUNKS,
        content_factory=lambda index: f"第{index + 1}条 奖学金评审细则。",
        hash_char="a",
    )
    large_count_id, _ = await _seed_document(
        policy_db,
        title="大文档",
        chunk_count=FULL_DOC_MAX_CHUNKS + 1,
        content_factory=lambda index: f"第{index + 1}条 奖学金评审细则。",
        hash_char="b",
    )
    large_token_id, _ = await _seed_document(
        policy_db,
        title="长文档",
        chunk_count=8,
        content_factory=lambda _index: "评审" * 800,
        hash_char="c",
    )
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeBM25([]),
        include_notices=False,
    )

    async with policy_db() as session:
        retriever.session = session
        small = await retriever._load_full_document_candidates(small_id)
        large_count = await retriever._load_full_document_candidates(large_count_id)
        large_token = await retriever._load_full_document_candidates(large_token_id)

    assert small is not None
    assert [candidate.chunk_id for candidate in small] == [
        chunk.id for chunk in small_chunks
    ]
    assert sum(estimate_token_count(chunk.content) for chunk in small_chunks) <= (
        FULL_DOC_MAX_TOKENS
    )
    assert large_count is None
    assert large_token is None


@pytest.mark.asyncio
async def test_large_anchor_document_uses_sorted_neighbor_expansion(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    title = "浙江财经大学本科生奖学金评定办法"
    document_id, chunks = await _seed_document(
        policy_db,
        title=title,
        chunk_count=24,
        content_factory=lambda index: f"第{index + 1}条 奖学金申请条件与评审流程说明。",
        hash_char="d",
    )
    # 刻意拉大 BM25 命中间隔，让 ±1 邻接合并后触及 16 条上限。
    seed_order = [0, 3, 6, 9, 12, 15, 18, 21]
    remaining = [index for index in range(len(chunks)) if index not in seed_order]
    ordered_chunks = [chunks[index] for index in [*seed_order, *remaining]]
    entries = _policy_entries(document_id, ordered_chunks, title=title)

    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeBM25(entries),
        include_notices=False,
    )
    version_context = VersionContext(
        valid_doc_ids=[document_id],
        anchor_doc_ids=[document_id],
    )

    async with policy_db() as session:
        retriever.session = session
        bundle = await retriever.retrieve_policy_only(
            f"《{title}》的申请条件和评审流程是什么？",
            QuerySlots(student_type="本科生"),
            version_context,
        )

    policy_trace = bundle.trace["policy"]
    assert policy_trace["anchored"] is True
    assert policy_trace["anchor_completion"] == "ranked_with_neighbors"
    evidence = bundle.policy_evidence
    assert len(evidence) == ANCHOR_MAX_CHUNKS
    # 种子优先于邻接条款：16 条名额先保留全部精排命中，再按 chunk_index 升序输出。
    assert [item.clause_number for item in evidence] == [
        *[f"第{index + 1}条" for index in range(13)],
        "第16条",
        "第19条",
        "第22条",
    ]


def test_agent_state_enforces_evidence_count_and_token_budget() -> None:
    assert DEFAULT_TOKEN_BUDGET == 4500
    assert MAX_EVIDENCE_ITEMS == 16

    state = AgentState(
        question="奖学金怎么申请？",
        slots=QuerySlots(student_type="本科生"),
    )
    evidence = [
        Evidence(
            index=0,
            source_type="正式政策",
            content=f"第{index + 1}条 奖学金申请条件。",
            doc_title="测试政策",
            chunk_id=index + 1,
        )
        for index in range(20)
    ]

    added = state.add_evidence(evidence)

    assert added == MAX_EVIDENCE_ITEMS
    assert len(state.evidence_pool) == MAX_EVIDENCE_ITEMS
    assert [item.index for item in state.evidence_pool] == list(
        range(1, MAX_EVIDENCE_ITEMS + 1)
    )

    token_state = AgentState(question="长证据", slots=QuerySlots())
    long_content = "政" * 1200
    token_cost = estimate_token_count(long_content)
    long_evidence = [
        Evidence(
            index=0,
            source_type="正式政策",
            content=long_content,
            doc_title="长政策",
            chunk_id=100 + index,
        )
        for index in range(6)
    ]

    added = token_state.add_evidence(long_evidence)

    assert added == DEFAULT_TOKEN_BUDGET // token_cost
    assert token_state.token_budget_remaining == DEFAULT_TOKEN_BUDGET - added * token_cost
    assert len(token_state.evidence_pool) <= MAX_EVIDENCE_ITEMS
