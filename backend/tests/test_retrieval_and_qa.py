"""Phase 3 离线测试：检索、版本过滤、重排降级、引用校验与 G0/G1/G2。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_optional_current_user, get_qa_service
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import ProcessChecklist
from app.models.policy import PolicyDocument, PolicyRelation
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.grounding.citation_verifier import verify_citations
from app.services.llm.client import (
    CallMetadata,
    LLMError,
    RerankItem,
    RerankOutcome,
)
from app.services.llm.deepseek import ChatResult, DeepSeekClient
from app.services.qa.service import QAService
from app.services.retrieval.bm25_index import (
    Bm25Hit,
    BM25Index,
    Bm25NoticeEntry,
    Bm25PolicyEntry,
)
from app.services.retrieval.hybrid_retriever import HybridRetriever, rerank_candidates
from app.services.retrieval.ranking import (
    reciprocal_rank_fusion,
    select_mmr,
    trim_by_token_budget,
)
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    RetrievalCandidate,
    VersionContext,
)
from app.services.retrieval.version_resolver import VersionResolver

TITLE = "浙江财经大学本科学生勤工助学管理办法"
ACTIVE_TITLE = "浙江财经大学本科学生奖学金评审办法"


@pytest_asyncio.fixture
async def qa_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
) -> dict[str, int]:
    async with factory() as session:
        active = PolicyDocument(
            title=ACTIVE_TITLE,
            doc_number="浙财大〔2025〕302号",
            source_portal="open",
            category="本科生管理类",
            source_url="https://open.zufe.edu.cn/info/scholarship.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="a" * 64,
        )
        grade_limited = PolicyDocument(
            title="浙江财经大学2022级专项奖学金办法",
            doc_number="浙财大〔2022〕100号",
            source_portal="open",
            category="本科生管理类",
            source_url="https://open.zufe.edu.cn/info/grade-limit.htm",
            status="effective",
            applicable_grades=["2022"],
            applicable_student_types=["本科生"],
            content_hash="b" * 64,
        )
        new_version = PolicyDocument(
            title=TITLE,
            source_portal="xsgl",
            category="学校规章",
            source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?new",
            status="pending_review",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="c" * 64,
        )
        old_version = PolicyDocument(
            title=TITLE,
            source_portal="xsgl",
            category="学校规章",
            source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?old",
            status="repealed",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="d" * 64,
        )
        session.add_all([active, grade_limited, new_version, old_version])
        await session.flush()
        session.add(
            PolicyRelation(
                new_doc_id=new_version.id,
                old_doc_id=old_version.id,
                relation_type="repeals",
                evidence_clause=(
                    "第十八条 本办法自发文之日起执行，"
                    "原《浙江财经大学本科学生勤工助学管理办法》"
                    "（浙财大学〔2020〕6号）同时废止。"
                ),
            )
        )
        session.add(
            ProcessChecklist(
                process_name="勤工助学申请",
                category="学生资助",
                steps_json={
                    "steps": ["未在公开材料中找到"],
                    "materials": "未在公开材料中找到",
                    "location": "未在公开材料中找到",
                    "deadline": "未在公开材料中找到",
                    "basis_clauses": "未在公开材料中找到",
                },
            )
        )
        await session.commit()
        return {
            "active": active.id,
            "grade_limited": grade_limited.id,
            "new": new_version.id,
            "old": old_version.id,
        }


def _version_evidence(old_doc_id: int) -> Evidence:
    return Evidence(
        index=1,
        source_type="正式政策",
        content=(
            "第十八条 本办法自发文之日起执行，"
            "原《浙江财经大学本科学生勤工助学管理办法》"
            "（浙财大学〔2020〕6号）同时废止。"
        ),
        doc_title=TITLE,
        clause_number="第十八条",
        section_title="第六章 附则",
        status="repealed",
        source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?old",
        doc_id=old_doc_id,
        chunk_id=1,
    )


def _notice_evidence() -> Evidence:
    return Evidence(
        index=2,
        source_type="时效通知",
        content="2026-2027学年勤工助学岗位招聘通知，请按规定时间提交申请。",
        doc_title="关于2026-2027学年勤工助学岗位招聘的通知",
        status="active",
        source_url="https://xsgl.zufe.edu.cn/WebSite/notice.htm",
        fetched_at="2026-11-29T01:02:03+00:00",
        notice_id=1,
    )


class FakeDeepSeek:
    is_configured = True

    def __init__(self) -> None:
        self.chat_calls = 0

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        self.chat_calls += 1
        system = messages[0]["content"]
        content = (
            "这是 G0 纯模型回答，不引用检索证据。"
            if "没有提供任何检索证据" in system
            else "2020 版已经废止，不能作为现行依据[1]。"
        )
        return ChatResult(
            content=content,
            metadata=CallMetadata(
                provider="deepseek",
                model="deepseek-chat",
                latency_ms=12,
                prompt_tokens=20,
                completion_tokens=8,
            ),
        )

    async def rerank_documents(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
        fallback_used: bool = True,
    ) -> RerankOutcome:
        items = [RerankItem(index=index, score=1.0 - index / 10) for index in range(len(documents))]
        return RerankOutcome(
            items=items[:top_n],
            metadata=CallMetadata(
                provider="deepseek",
                model="deepseek-chat",
                fallback_used=fallback_used,
            ),
            fallback_used=fallback_used,
        )


class FailingDeepSeek:
    is_configured = True

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        raise LLMError("模拟 DeepSeek 不可用", provider="deepseek")


class FakeRetriever:
    def __init__(
        self,
        policy_evidence: list[Evidence],
        notice_evidence: list[Evidence],
        calls: list[dict[str, Any]],
    ) -> None:
        self.policy_evidence = policy_evidence
        self.notice_evidence = notice_evidence
        self.calls = calls

    async def retrieve(
        self,
        question: str,
        slots: QuerySlots,
        version_context: Any,
    ) -> RetrievalBundle:
        self.calls.append(
            {
                "mode": "G2",
                "question": question,
                "included_history": version_context.included_history,
                "valid_doc_ids": version_context.valid_doc_ids,
                "targets": [
                    document.version_year
                    for document in version_context.matched_documents
                    if document.is_target
                ],
            }
        )
        return RetrievalBundle(
            policy_evidence=self.policy_evidence,
            notice_evidence=self.notice_evidence,
            trace={
                "mode": "G2_fixed_pipeline",
                "include_notices": True,
                "policy_evidence_count": len(self.policy_evidence),
                "notice_evidence_count": len(self.notice_evidence),
            },
        )

    async def retrieve_vector_only(self, question: str, *, top_k: int = 15) -> RetrievalBundle:
        self.calls.append({"mode": "G1", "question": question, "top_k": top_k})
        return RetrievalBundle(
            policy_evidence=self.policy_evidence,
            trace={
                "mode": "G1_vector_only",
                "include_notices": False,
                "version_filter": False,
            },
        )


def _retriever_factory(
    policy_evidence: list[Evidence],
    notice_evidence: list[Evidence],
    calls: list[dict[str, Any]],
):
    def factory(session: AsyncSession, **_: Any) -> FakeRetriever:
        return FakeRetriever(policy_evidence, notice_evidence, calls)

    return factory


def test_slot_extractor_only_uses_explicit_slots() -> None:
    slots = extract_slots(
        "勤工助学管理办法 2020 版还能用吗？我是大三学生。",
        student_type_hint="本科生",
    )
    assert slots.grade is None
    assert slots.student_type == "本科生"
    assert slots.policy_topic == "勤工助学"
    assert slots.time_ref == "2020"
    assert slots.intent == "version_check"

    explicit = extract_slots("2023级研究生申请奖学金需要哪些材料？")
    assert explicit.grade == "2023"
    assert explicit.student_type == "研究生"
    assert explicit.policy_topic == "奖学金"


@pytest.mark.asyncio
async def test_http_client_retries_429_then_succeeds() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] <= 2:
            return httpx.Response(429, json={"error": "rate limited"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "重试成功"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    async def no_sleep(_: float) -> None:
        return None

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model="test-model",
        max_retries=2,
        backoff_base_seconds=0,
        client=http_client,
        sleep=no_sleep,
    )
    result = await client.chat([{"role": "user", "content": "你好"}])
    await http_client.aclose()

    assert calls["count"] == 3
    assert result.content == "重试成功"
    assert result.metadata.prompt_tokens == 3
    assert result.metadata.completion_tokens == 2


@pytest.mark.asyncio
async def test_prefilter_excludes_repealed_pending_and_wrong_grade(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_documents(qa_db)
    async with qa_db() as session:
        context = await VersionResolver().resolve(
            session,
            QuerySlots(grade="2024", student_type="本科生"),
            question="奖学金评审有什么规定？",
        )

    assert ids["active"] in context.valid_doc_ids
    assert ids["grade_limited"] not in context.valid_doc_ids
    assert ids["new"] not in context.valid_doc_ids
    assert ids["old"] not in context.valid_doc_ids
    assert context.included_history is False


@pytest.mark.asyncio
async def test_version_question_routes_history_and_infers_2020(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_documents(qa_db)
    question = "勤工助学管理办法 2020 版还能用吗？"
    slots = extract_slots(question, student_type_hint="本科生")
    async with qa_db() as session:
        context = await VersionResolver().resolve(session, slots, question=question)

    assert context.included_history is True
    assert set(context.valid_doc_ids) == {ids["new"], ids["old"]}
    target = next(document for document in context.matched_documents if document.is_target)
    assert target.id == ids["old"]
    assert target.version_year == "2020"
    assert context.relations[0].relation_type == "repeals"
    assert any("已废止" in warning for warning in context.warnings)


@pytest.mark.asyncio
async def test_conflicting_effective_versions_are_flagged(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_documents(qa_db)
    async with qa_db() as session:
        session.add(
            PolicyDocument(
                title=ACTIVE_TITLE,
                doc_number="浙财大〔2026〕999号",
                source_portal="open",
                source_url="https://open.zufe.edu.cn/info/scholarship-duplicate.htm",
                status="effective",
                applicable_grades=["all"],
                applicable_student_types=["本科生"],
                content_hash="e" * 64,
            )
        )
        await session.commit()

        context = await VersionResolver().resolve(
            session,
            QuerySlots(student_type="本科生"),
            question="奖学金评审有什么规定？",
        )

    assert context.version_conflict is True
    assert ACTIVE_TITLE in context.conflict_titles
    assert any("多个现行有效版本" in warning for warning in context.warnings)


def test_bm25_retrieval_and_rrf_fusion() -> None:
    index = BM25Index()
    policy_entries = [
        Bm25PolicyEntry(
            chunk_id=1,
            document_id=1,
            title="勤工助学管理办法",
            doc_number=None,
            clause_number="第一条",
            section_title=None,
            content="勤工助学岗位申请需要提交材料。",
            status="effective",
            source_url="https://example.edu/1",
            source_portal="xsgl",
        ),
        Bm25PolicyEntry(
            chunk_id=2,
            document_id=2,
            title="奖学金评审办法",
            doc_number="浙财大〔2025〕302号",
            clause_number="第二条",
            section_title=None,
            content="奖学金评审结果应当公示。",
            status="effective",
            source_url="https://example.edu/2",
            source_portal="open",
        ),
        Bm25PolicyEntry(
            chunk_id=3,
            document_id=3,
            title="校历",
            doc_number=None,
            clause_number=None,
            section_title=None,
            content="第一学期教学安排。",
            status="effective",
            source_url="https://example.edu/3",
            source_portal="jwc",
        ),
    ]
    notice_entries = [
        Bm25NoticeEntry(
            chunk_id=1,
            notice_id=1,
            title="勤工助学通知",
            section_title=None,
            source_portal="xsgl",
            notice_type="notice",
            content="勤工助学岗位招聘。",
            source_url="https://example.edu/notice",
            publish_date="2026-09-01",
            fetched_at="2026-09-02T00:00:00+00:00",
            is_expired=False,
        )
    ]
    index.load_entries(policy_entries, notice_entries)

    hits = index.search_policy("勤工助学申请", valid_doc_ids={1, 2}, top_k=5)
    assert hits
    assert hits[0].entry.document_id == 1

    scores = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], k=60)
    assert scores["b"] > scores["a"] > scores["c"]
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)


@pytest.mark.asyncio
async def test_rerank_falls_back_to_deepseek() -> None:
    class BrokenReranker:
        is_configured = True

        async def rerank(self, *_: Any, **__: Any) -> RerankOutcome:
            raise LLMError("bge-reranker-v2-m3 超时", provider="rerank")

    candidates = [
        RetrievalCandidate(
            key=f"policy:{index}",
            source_type="正式政策",
            content=f"候选条款 {index}",
            doc_title=f"政策 {index}",
            rrf_score=1.0 / (60 + index),
        )
        for index in range(1, 4)
    ]
    reranked, trace = await rerank_candidates(
        "勤工助学",
        candidates,
        primary=BrokenReranker(),
        fallback=FakeDeepSeek(),
        top_n=3,
    )

    assert trace["rerank_fallback"] is True
    assert trace["rerank_status"] == "fallback_ok"
    assert trace["rerank_provider"] == "deepseek"
    assert reranked[0].key == "policy:1"
    assert all(candidate.rerank_score is not None for candidate in reranked)


def test_mmr_deduplicates_and_token_budget_trims() -> None:
    candidates = [
        RetrievalCandidate(
            key="a",
            source_type="正式政策",
            content="勤工助学" * 10,
            doc_title="A",
            embedding=[1.0, 0.0],
        ),
        RetrievalCandidate(
            key="b",
            source_type="正式政策",
            content="勤工助学" * 9 + "岗位",
            doc_title="B",
            embedding=[0.99, 0.01],
        ),
        RetrievalCandidate(
            key="c",
            source_type="正式政策",
            content="奖学金评审结果公示",
            doc_title="C",
            embedding=[0.0, 1.0],
        ),
    ]
    selected = select_mmr(candidates, [1.0, 0.8, 0.75], lambda_=0.7)
    assert selected[0].key == "a"
    assert selected[1].key == "c"

    long_candidates = [
        RetrievalCandidate(
            key=str(index),
            source_type="正式政策",
            content="勤工助学" * 150,
            doc_title=f"文档 {index}",
        )
        for index in range(3)
    ]
    trimmed = trim_by_token_budget(long_candidates, budget=1000)
    assert len(trimmed) == 1


@pytest.mark.asyncio
async def test_bm25_only_candidates_hydrate_vectors_before_mmr() -> None:
    entries = [
        Bm25PolicyEntry(
            chunk_id=101,
            document_id=1,
            title="勤工助学管理办法",
            doc_number=None,
            clause_number="第一条",
            section_title=None,
            content="勤工助学岗位申请需要提交材料。",
            status="effective",
            source_url="https://example.edu/1",
            source_portal="xsgl",
        ),
        Bm25PolicyEntry(
            chunk_id=102,
            document_id=2,
            title="奖学金评审办法",
            doc_number=None,
            clause_number="第二条",
            section_title=None,
            content="奖学金评审结果应当公示。",
            status="effective",
            source_url="https://example.edu/2",
            source_portal="open",
        ),
    ]

    class FakeBM25:
        def search_policy(self, *_: Any, **__: Any) -> list[Bm25Hit]:
            return [Bm25Hit(entry=entries[0], score=1.0), Bm25Hit(entry=entries[1], score=0.9)]

    class FakeReranker:
        is_configured = True

        async def rerank(
            self,
            query: str,
            documents: list[str],
            *,
            top_n: int,
        ) -> RerankOutcome:
            return RerankOutcome(
                items=[
                    RerankItem(index=index, score=1.0 - index * 0.1)
                    for index in range(len(documents))
                ],
                metadata=CallMetadata(provider="fake", model="fake-reranker"),
                fallback_used=False,
            )

    class FakeResult:
        def all(self) -> list[tuple[int, Any]]:
            return [
                (101, np.array([1.0, 0.0])),
                (102, np.array([0.0, 1.0])),
            ]

    class FakeSession:
        def __init__(self) -> None:
            self.statements: list[Any] = []

        async def execute(self, statement: Any) -> FakeResult:
            self.statements.append(statement)
            return FakeResult()

    session = FakeSession()
    retriever = HybridRetriever(
        session,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeBM25(),
    )
    candidates, trace = await retriever._retrieve_policy(  # noqa: SLF001
        "勤工助学",
        None,
        VersionContext(valid_doc_ids=[1, 2]),
    )

    assert len(session.statements) == 1
    assert trace["mmr_embedding_hydrated"] == 2
    assert candidates
    assert all(candidate.embedding == expected for candidate, expected in zip(
        candidates,
        ([1.0, 0.0], [0.0, 1.0]),
        strict=False,
    ))


@pytest.mark.asyncio
async def test_bm25_rebuild_does_not_select_embedding_columns() -> None:
    class EmptyResult:
        def all(self) -> list[Any]:
            return []

    class RecordingSession:
        def __init__(self) -> None:
            self.statements: list[str] = []

        async def execute(self, statement: Any) -> EmptyResult:
            self.statements.append(str(statement))
            return EmptyResult()

    session = RecordingSession()
    index = BM25Index()
    await index.rebuild_from_db(session)  # type: ignore[arg-type]

    assert len(session.statements) == 2
    assert all("embedding" not in statement for statement in session.statements)


def test_bm25_rebuild_lock_is_rebound_per_event_loop() -> None:
    index = BM25Index()

    async def get_lock() -> asyncio.Lock:
        return index._get_rebuild_lock()  # noqa: SLF001

    first = asyncio.run(get_lock())
    second = asyncio.run(get_lock())

    assert first is not second


def test_citation_verifier_rejects_out_of_range_index() -> None:
    evidence = [_version_evidence(old_doc_id=1), _notice_evidence()]
    result = verify_citations("根据规定，2020版已经废止[1]，通知也已发布[99]。", evidence)

    assert result.invalid_indices == [99]
    assert "[99]" not in result.answer
    assert len(result.citations) == 1
    assert result.citations[0]["status"] == "repealed"
    assert result.has_valid_citation is True
    assert any("无效引用编号" in warning for warning in result.warnings)


@pytest.mark.asyncio
async def test_qa_api_g0_g1_g2_end_to_end_differences(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_documents(qa_db)
    policy_evidence = [_version_evidence(ids["old"])]
    notice_evidence = [_notice_evidence()]
    retriever_calls: list[dict[str, Any]] = []
    fake_deepseek = FakeDeepSeek()
    service = QAService(
        deepseek=fake_deepseek,
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            policy_evidence,
            notice_evidence,
            retriever_calls,
        ),
    )

    app = create_app()
    current_user = User(
        id=1,
        username="student",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
    )

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with qa_db() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def override_user() -> User:
        return current_user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_optional_current_user] = override_user
    app.dependency_overrides[get_qa_service] = lambda: service

    question = "勤工助学管理办法 2020 版还能用吗？"
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        responses = {}
        for mode in ("G0", "G1", "G2"):
            response = await client.post(
                "/api/v1/qa/ask",
                json={
                    "question": question,
                    "mode": mode,
                    "student_type": "本科生",
                },
            )
            assert response.status_code == 200, response.text
            responses[mode] = response.json()

    assert responses["G0"]["citations"] == []
    assert responses["G0"]["trace"]["retrieval"]["enabled"] is False
    assert responses["G1"]["trace"]["version"]["enabled"] is False
    assert responses["G1"]["trace"]["retrieval"]["mode"] == "G1_vector_only"
    assert len(responses["G1"]["citations"]) == 1
    assert responses["G2"]["trace"]["version"]["included_history"] is True
    assert responses["G2"]["trace"]["retrieval"]["include_notices"] is True
    assert len(responses["G2"]["citations"]) == 1
    assert responses["G2"]["has_version_conflict"] is False
    assert len(responses["G0"]["answer"]) > 0

    assert [call["mode"] for call in retriever_calls] == ["G1", "G2"]
    assert retriever_calls[1]["targets"] == ["2020"]
    assert set(retriever_calls[1]["valid_doc_ids"]) == {ids["new"], ids["old"]}

    async with qa_db() as session:
        assert len(list(await session.scalars(select(QaRecord)))) == 3
        assert len(list(await session.scalars(select(QaSession)))) == 3


@pytest.mark.asyncio
async def test_deepseek_failure_returns_original_clauses_and_process(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_documents(qa_db)
    policy_evidence = [_version_evidence(ids["old"])]
    notice_evidence = [_notice_evidence()]
    service = QAService(
        deepseek=FailingDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            policy_evidence,
            notice_evidence,
            [],
        ),
    )

    async with qa_db() as session:
        result = await service.ask(
            session,
            question="勤工助学申请流程和材料是什么？",
            mode="G2",
            student_type="本科生",
            user_id=1,
        )

    assert result.degraded is True
    assert result.is_abstained is False
    assert "当前生成模型暂时不可用" in result.answer
    assert "原《浙江财经大学本科学生勤工助学管理办法》" in result.answer
    assert "勤工助学申请" in result.answer
    assert len(result.citations) == 2
    assert result.trace["degraded_mode"] == "retrieval_only"


@pytest.mark.asyncio
async def test_no_evidence_abstains_without_calling_generation(
    qa_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_documents(qa_db)
    fake_deepseek = FakeDeepSeek()
    service = QAService(
        deepseek=fake_deepseek,
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory([], [], []),
    )

    async with qa_db() as session:
        result = await service.ask(
            session,
            question="奖学金评审有什么规定？",
            mode="G2",
            student_type="本科生",
            user_id=1,
        )

    assert result.is_abstained is True
    assert result.citations == []
    assert fake_deepseek.chat_calls == 0
    assert result.trace["citation_check"]["mode"] == "no_evidence"


@pytest.mark.asyncio
async def test_policy_rerank_rescues_long_same_doc_clauses_and_keeps_noise_out() -> None:
    from app.services.retrieval.hybrid_retriever import _is_comprehensive_question

    assert _is_comprehensive_question("奖学金有多少钱") is True
    assert _is_comprehensive_question("奖学金分几等") is True
    assert _is_comprehensive_question("奖学金有哪些种类") is True
    assert _is_comprehensive_question("《奖学金办法》第十条有多少钱") is False
    assert _is_comprehensive_question("本科生奖学金") is False

    entries = [
        Bm25PolicyEntry(
            chunk_id=101,
            document_id=1,
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number=None,
            clause_number="第十七条",
            section_title=None,
            content="第十七条 创业奖学金奖励金额为0.2万元/人。",
            status="effective",
            source_url="https://example.edu/s",
            source_portal="open",
        ),
        Bm25PolicyEntry(
            chunk_id=102,
            document_id=1,
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number=None,
            clause_number="第十条",
            section_title=None,
            content="第十条 优秀学生一/二/三等奖学金奖励金额分别为0.25/0.15/0.1万元/人。"
            + "申请条件与计算公式细则。" * 10,
            status="effective",
            source_url="https://example.edu/s",
            source_portal="open",
        ),
        Bm25PolicyEntry(
            chunk_id=103,
            document_id=1,
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number=None,
            clause_number="第十一条",
            section_title=None,
            content="第十一条 单项奖学金奖励金额为0.07万元/人。" + "评定细则。" * 10,
            status="effective",
            source_url="https://example.edu/s",
            source_portal="open",
        ),
        Bm25PolicyEntry(
            chunk_id=104,
            document_id=1,
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number=None,
            clause_number="第三十条",
            section_title=None,
            content="第三十条 本办法由学生处负责解释。",
            status="effective",
            source_url="https://example.edu/s",
            source_portal="open",
        ),
        Bm25PolicyEntry(
            chunk_id=201,
            document_id=2,
            title="无关管理办法",
            doc_number=None,
            clause_number="第一条",
            section_title=None,
            content="第一条 无关条款。",
            status="effective",
            source_url="https://example.edu/other",
            source_portal="open",
        ),
    ]
    scores = {0: 0.42, 1: 0.03, 2: 0.015, 3: 0.001, 4: 0.02}

    class StaticBM25:
        def search_policy(self, *_: Any, **__: Any) -> list[Bm25Hit]:
            return [Bm25Hit(entry=entry, score=1.0) for entry in entries]

    class ScoreReranker:
        is_configured = True

        async def rerank(
            self,
            query: str,
            documents: list[str],
            *,
            top_n: int,
        ) -> RerankOutcome:
            items = [
                RerankItem(index=idx, score=scores[idx])
                for idx in range(len(documents))
            ]
            return RerankOutcome(
                items=items[:top_n],
                metadata=CallMetadata(provider="fake", model="fake-reranker"),
                fallback_used=False,
            )

    retriever = HybridRetriever(
        None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=ScoreReranker(),
        deepseek=None,
        bm25=StaticBM25(),
    )
    rescued, trace = await retriever._retrieve_policy_ranked(  # noqa: SLF001
        "奖学金有多少钱",
        None,
        doc_ids={1, 2},
        rerank_top_n=15,
    )
    assert [item.chunk_id for item in rescued] == [101, 102, 103]
    assert trace["low_score_rescued"] == 2
    assert trace["low_score_filtered"] == 2

    strict, strict_trace = await retriever._retrieve_policy_ranked(  # noqa: SLF001
        "奖学金有多少钱",
        None,
        doc_ids={1, 2},
        rerank_top_n=15,
        allow_low_score_rescue=False,
    )
    assert [item.chunk_id for item in strict] == [101]
    assert strict_trace["low_score_rescued"] == 0
    assert strict_trace["low_score_filtered"] == 4


@pytest.mark.asyncio
async def test_policy_rerank_returns_empty_when_all_candidates_below_min_score() -> None:
    entries = [
        Bm25PolicyEntry(
            chunk_id=idx + 1,
            document_id=1,
            title="无关政策",
            doc_number=None,
            clause_number=f"第{idx + 1}条",
            section_title=None,
            content=f"无关内容 {idx}",
            status="effective",
            source_url="https://example.edu/other",
            source_portal="open",
        )
        for idx in range(3)
    ]

    class StaticBM25:
        def search_policy(self, *_: Any, **__: Any) -> list[Bm25Hit]:
            return [Bm25Hit(entry=entry, score=1.0) for entry in entries]

    class LowScoreReranker:
        is_configured = True

        async def rerank(
            self,
            query: str,
            documents: list[str],
            *,
            top_n: int,
        ) -> RerankOutcome:
            return RerankOutcome(
                items=[
                    RerankItem(index=0, score=0.06),
                    RerankItem(index=1, score=0.04),
                    RerankItem(index=2, score=0.02),
                ][:top_n],
                metadata=CallMetadata(provider="fake", model="fake-reranker"),
                fallback_used=False,
            )

    retriever = HybridRetriever(
        None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=LowScoreReranker(),
        deepseek=None,
        bm25=StaticBM25(),
    )
    kept, trace = await retriever._retrieve_policy_ranked(  # noqa: SLF001
        "学校各食堂的营业时间是什么？",
        None,
        doc_ids={1},
        rerank_top_n=15,
    )
    assert kept == []
    assert trace["low_score_rescued"] == 0
    assert trace["low_score_filtered"] == 3


def _rerank_candidate(chunk_id: int, doc_id: int, score: float) -> RetrievalCandidate:
    return RetrievalCandidate(
        key=f"policy:{chunk_id}",
        source_type="正式政策",
        content=f"第{chunk_id}条 条款内容",
        doc_title="测试政策",
        doc_id=doc_id,
        chunk_id=chunk_id,
        rerank_score=score,
    )


def test_policy_rerank_rescue_skipped_when_top_score_is_marginal() -> None:
    from app.services.retrieval.hybrid_retriever import _filter_policy_reranked

    candidates = [
        _rerank_candidate(1, doc_id=1, score=0.15),
        _rerank_candidate(2, doc_id=1, score=0.05),
        _rerank_candidate(3, doc_id=2, score=0.04),
        _rerank_candidate(4, doc_id=2, score=0.005),
    ]

    selected, filtered_count, rescued_count = _filter_policy_reranked(candidates)

    assert [item.chunk_id for item in selected] == [1]
    assert filtered_count == 3
    assert rescued_count == 0


def test_policy_rerank_rescue_runs_when_top_score_is_confident() -> None:
    from app.services.retrieval.hybrid_retriever import _filter_policy_reranked

    candidates = [
        _rerank_candidate(1, doc_id=1, score=0.35),
        _rerank_candidate(2, doc_id=1, score=0.05),
        _rerank_candidate(3, doc_id=2, score=0.06),
        _rerank_candidate(4, doc_id=2, score=0.01),
    ]

    selected, filtered_count, rescued_count = _filter_policy_reranked(candidates)

    assert [item.chunk_id for item in selected] == [1, 2, 3]
    assert filtered_count == 1
    assert rescued_count == 2


def test_evidence_to_citation_preserves_markdown_table_newlines() -> None:
    padding_rows = "\n".join(
        f"| 硕士研究生 | {idx}等奖学金 | {8000 - idx * 500} | {10 + idx}% | 含较长说明文字用于验证默认表格长度放宽不会被腰斩 |"
        for idx in range(1, 20)
    )
    content = (
        "第五条  奖学金标准如下：  \r\n"
        "\r\n"
        "\r\n"
        "| 类别 | 等级 | 标准（元/年） | 比例（%） | 备注 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| 硕士研究生 | 特等奖 | 12000 | 5% | 示例   说明 |\n"
        "| 类别 | 等级 | 标准（元/年） | 比例（%） | 备注 |\n"
        "| --- | --- | --- | --- | --- |\n"
        f"{padding_rows}\n"
    )
    evidence = Evidence(
        index=1,
        source_type="正式政策",
        content=content,
        doc_title="研究生学业奖学金管理办法",
        clause_number="第五条",
    )

    citation = evidence.to_citation()
    excerpt = citation["excerpt"]

    assert "\r" not in excerpt
    assert "\n\n\n" not in excerpt
    assert "第五条 奖学金标准如下：" in excerpt
    assert "| 类别 | 等级 | 标准（元/年） | 比例（%） | 备注 |" in excerpt
    assert "| --- | --- | --- | --- | --- |" in excerpt
    assert "| 硕士研究生 | 特等奖 | 12000 | 5% | 示例 说明 |" in excerpt
    assert len(excerpt) > 800
    assert not excerpt.endswith("…")


def test_evidence_to_citation_truncates_table_on_complete_rows() -> None:
    table_content = (
        "第六条 资助标准如下：\n"
        "| 类别 | 等级 | 标准（元/年） | 比例（%） |\n"
        "| --- | --- | --- | --- |\n"
        "| 硕士 | 一等 | 10000 | 10% |\n"
        "| 类别 | 等级 | 标准（元/年） | 比例（%） |\n"
        "| --- | --- | --- | --- |\n"
        "| 硕士 | 二等 | 8000 | 20% |\n"
        "| 博士 | 一等 | 15000 | 15% |"
    )
    table_evidence = Evidence(
        index=1,
        source_type="正式政策",
        content=table_content,
        doc_title="研究生学业奖学金管理办法",
        clause_number="第六条",
    )

    # 限制长度落在“重复表头 + 分隔行”附近：应整组跳过，不残留残缺表头，且省略号另起一行。
    truncated_table = table_evidence.to_citation(excerpt_length=150)["excerpt"]
    lines = truncated_table.splitlines()
    assert lines[-1] == "…"
    assert lines[-2].startswith("|") and lines[-2].endswith("|")
    assert "---" not in lines[-2]
    assert "| 硕士 | 一等 | 10000 | 10% |" in lines
    assert "| 博士 | 一等 | 15000 | 15% |" not in lines
    assert lines.count("| 类别 | 等级 | 标准（元/年） | 比例（%） |") == 1

    # 长正文后紧跟表格且剩余预算不足最小完整表格：应停在正文末尾并加省略号。
    prose_prefix = "前情说明：" + ("规定内容" * 40)
    mixed_evidence = Evidence(
        index=2,
        source_type="正式政策",
        content=(
            f"{prose_prefix}\n"
            "| 类别 | 等级 | 标准（元/年） | 比例（%） |\n"
            "| --- | --- | --- | --- |\n"
            "| 硕士 | 一等 | 10000 | 10% |"
        ),
        doc_title="研究生学业奖学金管理办法",
    )
    mixed_excerpt = mixed_evidence.to_citation(excerpt_length=len(prose_prefix) + 10)["excerpt"]
    assert mixed_excerpt == f"{prose_prefix}…"
    assert "| 类别 |" not in mixed_excerpt

    # 普通多行纯文本超长截断时保留段落换行。
    prose_evidence = Evidence(
        index=3,
        source_type="正式政策",
        content="第一段短文。\n\n第二段很长的内容" + ("用于测试截断。" * 20),
        doc_title="测试办法",
    )
    prose_excerpt = prose_evidence.to_citation(excerpt_length=40)["excerpt"]
    assert prose_excerpt.startswith("第一段短文。\n\n第二段很长")
    assert prose_excerpt.endswith("…")
