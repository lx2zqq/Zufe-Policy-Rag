"""Phase 13.1：槽位纠偏、文档锚定补全与生成截断检测。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, settings
from app.models.base import Base
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.agent.planner_executor import AgentRunResult, PlannerExecutor
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.llm.deepseek import ChatResult, ChatStreamChunk, DeepSeekClient
from app.services.qa.pipelines import (
    TRUNCATED_ANSWER_NOTE,
    execute_g3,
    generate_and_finalize,
    generate_text,
)
from app.services.qa.prompts import G2_SYSTEM_PROMPT
from app.services.retrieval.bm25_index import Bm25Hit, Bm25PolicyEntry
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)
from app.services.retrieval.version_resolver import VersionResolver

ANCHOR_TITLE = "浙江财经大学本科生奖学金评定办法"
OTHER_TITLE = "浙江财经大学综合测评办法"
ANCHOR_DOC_NUMBER = "浙财大〔2025〕10号"
_CLAUSE_NAMES = [
    "第一条",
    "第二条",
    "第三条",
    "第四条",
    "第五条",
    "第六条",
    "第七条",
    "第八条",
]


def _metadata() -> CallMetadata:
    return CallMetadata(
        provider="deepseek",
        model="deepseek-chat",
        latency_ms=10,
        prompt_tokens=20,
        completion_tokens=10,
    )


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


async def _seed_documents(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int, list[Bm25PolicyEntry]]:
    async with factory() as session:
        anchor = PolicyDocument(
            title=ANCHOR_TITLE,
            doc_number=ANCHOR_DOC_NUMBER,
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/scholarship.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="a" * 64,
        )
        other = PolicyDocument(
            title=OTHER_TITLE,
            doc_number="浙财大〔2025〕11号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/evaluation.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="b" * 64,
        )
        session.add_all([anchor, other])
        await session.flush()

        anchor_sections = [
            "第一章 总则",
            "第一章 总则",
            "第二章 申请条件",
            "第二章 申请条件",
            "第二章 申请条件",
            "第三章 评审与公示",
            "第三章 评审与公示",
            "第三章 评审与公示",
        ]
        anchor_chunks = [
            PolicyChunk(
                document_id=anchor.id,
                clause_number=clause,
                section_title=anchor_sections[index],
                content=(
                    f"{clause} 本科生奖学金申请、评审与公示的规定，"
                    "包含申请材料、成绩要求与办理时间节点。"
                ),
                chunk_index=index,
                metadata_json={},
            )
            for index, clause in enumerate(_CLAUSE_NAMES)
        ]
        other_chunks = [
            PolicyChunk(
                document_id=other.id,
                clause_number=f"第{name}条",
                section_title="第一章 总则",
                content=f"第{name}条 综合测评的成绩计算与排名规则说明。",
                chunk_index=index,
                metadata_json={},
            )
            for index, name in enumerate("一二三")
        ]
        session.add_all([*anchor_chunks, *other_chunks])
        await session.commit()

        entries = [
            Bm25PolicyEntry(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                title=anchor.title if chunk.document_id == anchor.id else other.title,
                doc_number=(
                    anchor.doc_number if chunk.document_id == anchor.id else other.doc_number
                ),
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                status="effective",
                source_url=(
                    anchor.source_url if chunk.document_id == anchor.id else other.source_url
                ),
                source_portal="open",
            )
            for chunk in [*anchor_chunks, *other_chunks]
        ]
        return anchor.id, other.id, entries


class FakeBM25:
    def __init__(self, entries: list[Bm25PolicyEntry]) -> None:
        self.entries = entries
        self.calls: list[set[int] | None] = []

    def search_policy(
        self,
        query: str,
        *,
        valid_doc_ids: set[int] | None,
        top_k: int = 20,
    ) -> list[Bm25Hit]:
        self.calls.append(valid_doc_ids)
        hits = [
            Bm25Hit(entry=entry, score=1.0)
            for entry in self.entries
            if valid_doc_ids is None or entry.document_id in valid_doc_ids
        ]
        return hits[:top_k]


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


class DisabledEmbedding:
    is_configured = False


def test_graduate_target_in_title_does_not_override_student_hint() -> None:
    question = (
        "《浙江财经大学推荐优秀应届本科毕业生免试攻读研究生工作实施办法》"
        "（浙财大〔2026〕5号）怎么申请？"
    )
    slots = extract_slots(question, student_type_hint="本科生")

    assert slots.student_type == "本科生"
    assert slots.grade is None


def test_grade_in_policy_title_is_not_user_grade() -> None:
    slots = extract_slots(
        "《浙江财经大学2026级新生奖学金评定办法》有什么条件？",
        student_type_hint="本科生",
    )

    assert slots.grade is None
    assert slots.student_type == "本科生"


def test_explicit_identity_overrides_hint_but_target_expression_does_not() -> None:
    explicit = extract_slots(
        "我是研究生，奖学金有什么条件？",
        student_type_hint="本科生",
    )
    target = extract_slots(
        "免试攻读研究生需要什么条件？",
        student_type_hint="本科生",
    )
    institution = extract_slots(
        "研究生院要求各学院提交国家奖学金材料吗？",
        student_type_hint="本科生",
    )

    assert explicit.student_type == "研究生"
    assert target.student_type == "本科生"
    assert institution.student_type == "本科生"


def test_g2_prompt_covers_structured_answering_rules() -> None:
    assert "核心结论" in G2_SYSTEM_PROMPT
    assert "不得给出“符合/不符合”的个人资格判定" in G2_SYSTEM_PROMPT
    assert "只在开头用一句话简要提醒" in G2_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_quoted_title_and_doc_number_anchor_the_named_document(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    anchor_id, _other_id, _entries = await _seed_documents(policy_db)
    resolver = VersionResolver()

    async with policy_db() as session:
        by_title = await resolver.resolve(
            session,
            QuerySlots(intent="policy_qa", student_type="本科生"),
            question=f"《{ANCHOR_TITLE}》怎么样可以申请？",
        )
        by_number = await resolver.resolve(
            session,
            QuerySlots(intent="process_query", student_type="本科生"),
            question=f"{ANCHOR_DOC_NUMBER}规定的申请条件是什么？",
        )

    assert by_title.anchor_doc_ids == [anchor_id]
    assert by_number.anchor_doc_ids == [anchor_id]


@pytest.mark.asyncio
async def test_anchor_falls_back_to_doc_number_when_quoted_title_misses(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    anchor_id, _other_id, _entries = await _seed_documents(policy_db)
    question = f"《不存在的奖学金管理办法》（{ANCHOR_DOC_NUMBER}）怎么申请？"

    async with policy_db() as session:
        context = await VersionResolver().resolve(
            session,
            QuerySlots(intent="policy_qa", student_type="本科生"),
            question=question,
        )

    assert context.anchor_doc_ids == [anchor_id]


@pytest.mark.asyncio
async def test_g3_search_policy_reuses_initial_anchor_after_query_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_context = VersionContext(valid_doc_ids=[1], anchor_doc_ids=[1])
    rewritten_context = VersionContext(valid_doc_ids=[1, 2], anchor_doc_ids=[])
    resolve_calls = {"count": 0}

    class FakeResolver:
        async def resolve(self, *_args: Any, **_kwargs: Any) -> VersionContext:
            resolve_calls["count"] += 1
            return (
                initial_context if resolve_calls["count"] == 1 else rewritten_context
            )

    captured: dict[str, Any] = {}

    class CapturingRetriever:
        async def retrieve_policy_only(
            self,
            _question: str,
            _slots: QuerySlots,
            version_context: VersionContext,
            *,
            top_k: int | None = None,
            original_question: str | None = None,
        ) -> RetrievalBundle:
            captured["anchor_doc_ids"] = list(version_context.anchor_doc_ids)
            captured["original_question"] = original_question
            captured["top_k"] = top_k
            return RetrievalBundle(trace={"mode": "fake_policy_only"})

    async def fake_run(
        self: PlannerExecutor,
        state: AgentState,
        *,
        context: ToolContext,
        prior_context: list[dict[str, str]] | None = None,
        trace_emitter: Any = None,
    ) -> AgentRunResult:
        captured["state_version_context"] = state.version_context
        await self.registry.execute(
            "search_policy",
            {"query": "奖学金申请条件"},
            state=state,
            context=context,
        )
        return AgentRunResult(
            state=state,
            trace={},
            evidence=state.evidence_pool,
            version_context=state.version_context,
            process_context=[],
            clarification=None,
            fallback_to_g2=False,
            fallback_reason=None,
        )

    monkeypatch.setattr(PlannerExecutor, "run", fake_run)
    host = SimpleNamespace(
        deepseek=None,
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=lambda *_args, **_kwargs: CapturingRetriever(),
        version_resolver=FakeResolver(),
        registry_factory=build_default_registry,
        agent_max_steps=2,
    )
    question = (
        f"《{ANCHOR_TITLE}》（{ANCHOR_DOC_NUMBER}）的申请条件是什么？"
    )

    outcome = await execute_g3(
        host,
        SimpleNamespace(),  # type: ignore[arg-type]
        question=question,
        slots=extract_slots(question),
        clarification_asked=False,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert captured["state_version_context"] is initial_context
    assert captured["anchor_doc_ids"] == [1]
    assert captured["original_question"] == question
    assert outcome.is_abstained is True


@pytest.mark.asyncio
async def test_anchored_comprehensive_question_loads_full_clauses_and_limits_cross_docs(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    anchor_id, other_id, entries = await _seed_documents(policy_db)
    bm25 = FakeBM25(entries)
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=bm25,
        include_notices=False,
    )
    version_context = VersionContext(
        valid_doc_ids=[anchor_id, other_id],
        anchor_doc_ids=[anchor_id],
    )

    slots = QuerySlots(intent="policy_qa", student_type="本科生")
    async with policy_db() as session:
        retriever.session = session
        bundle = await retriever.retrieve_policy_only(
            f"《{ANCHOR_TITLE}》怎么样可以申请？",
            slots,
            version_context,
            top_k=10,
        )
        rewritten_baseline = await retriever.retrieve_policy_only(
            "本科生奖学金",
            slots,
            version_context,
            top_k=10,
        )
        rewritten_with_original = await retriever.retrieve_policy_only(
            "本科生奖学金",
            slots,
            version_context,
            top_k=10,
            original_question=f"《{ANCHOR_TITLE}》怎么样可以申请？",
        )

    evidence = bundle.policy_evidence
    anchor_evidence = [item for item in evidence if item.doc_id == anchor_id]
    other_evidence = [item for item in evidence if item.doc_id == other_id]

    assert bundle.trace["policy"]["anchored"] is True
    assert bundle.trace["policy"]["anchor_completion"] == "full_document"
    assert [item.clause_number for item in anchor_evidence] == _CLAUSE_NAMES
    assert len(other_evidence) <= 2
    assert len(other_evidence) == bundle.trace["policy"]["cross_document_evidence_count"]
    # Planner 改写成非综述 query 时，透传原问题仍应触发整篇条款补全。
    assert (
        rewritten_baseline.trace["policy"].get("anchor_completion") != "full_document"
    )
    assert (
        rewritten_with_original.trace["policy"]["anchor_completion"]
        == "full_document"
    )


@pytest.mark.asyncio
async def test_get_policy_clauses_accepts_range_and_chapter(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    anchor_id, _other_id, _entries = await _seed_documents(policy_db)
    registry = build_default_registry()

    async with policy_db() as session:
        context = ToolContext(
            db=session,
            retriever=None,
            version_resolver=None,
        )
        range_state = AgentState(
            question="第六至八条",
            slots=QuerySlots(),
        )
        range_result = await registry.execute(
            "get_policy_clauses",
            {
                "doc_id": anchor_id,
                "clause_numbers": ["第六条至第八条"],
                "context_window": 0,
            },
            state=range_state,
            context=context,
        )
        chapter_state = AgentState(
            question="第二章",
            slots=QuerySlots(),
        )
        chapter_result = await registry.execute(
            "get_policy_clauses",
            {
                "doc_id": anchor_id,
                "clause_numbers": ["第二章"],
                "context_window": 0,
            },
            state=chapter_state,
            context=context,
        )

    assert range_result.ok is True
    assert [item.clause_number for item in range_result.evidence] == [
        "第六条",
        "第七条",
        "第八条",
    ]
    assert chapter_result.ok is True
    assert [item.clause_number for item in chapter_result.evidence] == [
        "第三条",
        "第四条",
        "第五条",
    ]


class TruncatingDeepSeek:
    is_configured = True

    def __init__(self) -> None:
        self.max_tokens_seen: list[int | None] = []

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        **_: Any,
    ) -> ChatResult:
        self.max_tokens_seen.append(max_tokens)
        return ChatResult(
            content="政策回答[1]",
            metadata=_metadata(),
            finish_reason="length",
        )


class StreamingTruncatingDeepSeek:
    is_configured = True

    def __init__(self) -> None:
        self.max_tokens_seen: list[int | None] = []

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> AsyncIterator[ChatStreamChunk]:
        self.max_tokens_seen.append(max_tokens)
        yield ChatStreamChunk(delta="政策回答[1]")
        yield ChatStreamChunk(finish_reason="length", metadata=_metadata())


def test_deepseek_chat_max_tokens_is_configurable() -> None:
    assert settings.deepseek_chat_max_tokens == 6144
    assert Settings(deepseek_chat_max_tokens=2048).deepseek_chat_max_tokens == 2048
    assert Settings().deepseek_chat_reasoning_effort == "none"


@pytest.mark.asyncio
async def test_finish_reason_length_marks_trace_and_appends_warning() -> None:
    deepseek = TruncatingDeepSeek()
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="奖学金申请条件与办理流程[1]。",
            doc_title=ANCHOR_TITLE,
            clause_number="第一条",
        )
    ]
    generated = await generate_and_finalize(
        SimpleNamespace(deepseek=deepseek),
        [{"role": "user", "content": "奖学金怎么申请？"}],
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        verify_citations_enabled=True,
        degraded_warning="生成服务不可用",
        log_label="G2",
        fallback_label="返回原文",
        version_context=None,
        process_context=[],
    )

    assert deepseek.max_tokens_seen == [settings.deepseek_chat_max_tokens]
    assert generated.truncated_by_max_tokens is True
    assert generated.citation_trace["truncated_by_max_tokens"] is True
    assert any("未完整呈现" in warning for warning in generated.warnings)
    assert not any("max_tokens" in warning for warning in generated.warnings)
    assert generated.answer.endswith(TRUNCATED_ANSWER_NOTE.strip())


@pytest.mark.asyncio
async def test_stream_finish_reason_length_is_propagated() -> None:
    deepseek = StreamingTruncatingDeepSeek()
    result = await generate_text(
        deepseek,
        [{"role": "user", "content": "奖学金怎么申请？"}],
        hooks=None,
        stream_tokens=True,
    )

    assert deepseek.max_tokens_seen == [settings.deepseek_chat_max_tokens]
    assert result.finish_reason == "length"
    assert result.answer == "政策回答[1]"


_SSE_CHAT_RESPONSE = (
    'data: {"choices":[{"delta":{"content":"政策"},"finish_reason":null}]}\n\n'
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
    '"usage":{"prompt_tokens":5,"completion_tokens":2}}\n\n'
    "data: [DONE]\n\n"
)


async def _collect_stream_chunks(
    handler: Any,
    *,
    messages: list[dict[str, str]],
) -> list[ChatStreamChunk]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = DeepSeekClient(
            api_key="test-key",
            base_url="https://example.invalid",
            model="deepseek-flash",
            max_retries=0,
            client=http_client,
        )
        try:
            return [chunk async for chunk in client.stream_chat(messages)]
        finally:
            await client.aclose()


@pytest.mark.asyncio
async def test_deepseek_stream_chat_injects_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepseek_chat_reasoning_effort", "low")
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_SSE_CHAT_RESPONSE.encode(),
            headers={"Content-Type": "text/event-stream"},
        )

    chunks = await _collect_stream_chunks(
        handler,
        messages=[{"role": "user", "content": "奖学金怎么申请？"}],
    )

    assert payloads[0]["reasoning_effort"] == "low"
    assert "".join(chunk.delta for chunk in chunks) == "政策"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 422])
async def test_deepseek_stream_chat_retries_without_reasoning_effort(
    status_code: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepseek_chat_reasoning_effort", "low")
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        if len(payloads) == 1:
            return httpx.Response(
                status_code,
                json={"error": "unsupported reasoning_effort"},
            )
        return httpx.Response(
            200,
            content=_SSE_CHAT_RESPONSE.encode(),
            headers={"Content-Type": "text/event-stream"},
        )

    chunks = await _collect_stream_chunks(
        handler,
        messages=[{"role": "user", "content": "奖学金怎么申请？"}],
    )

    assert len(payloads) == 2
    assert payloads[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in payloads[1]
    assert "".join(chunk.delta for chunk in chunks) == "政策"


@pytest.mark.asyncio
async def test_deepseek_stream_chat_skips_empty_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "deepseek_chat_reasoning_effort", "")
    payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(
            200,
            content=_SSE_CHAT_RESPONSE.encode(),
            headers={"Content-Type": "text/event-stream"},
        )

    await _collect_stream_chunks(
        handler,
        messages=[{"role": "user", "content": "奖学金怎么申请？"}],
    )

    assert "reasoning_effort" not in payloads[0]
