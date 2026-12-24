"""Phase 4 离线测试：Agent 工具、规划回退、SSE 与完整 REST API。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import (
    get_current_user,
    get_llm_clients,
    get_notice_refresh_service,
    get_optional_current_user,
    get_qa_service,
)
from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.feedback import Feedback
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument, PolicyRelation
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.admin.notice_refresh import NoticeRefreshResult
from app.services.agent.planner_executor import PlannerExecutor
from app.services.agent.prompts import build_planner_messages
from app.services.agent.state import AgentState
from app.services.agent.tools import (
    ToolContext,
    ToolValidationError,
    build_default_registry,
)
from app.services.embedding.service import EmbeddingStats, embed_document_chunks
from app.services.llm import EmbeddingOutcome
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult, ChatStreamChunk
from app.services.qa.service import QAService
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    retrieval_failure_detail,
)
from app.services.retrieval.version_resolver import VersionResolver

TITLE = "浙江财经大学本科学生勤工助学管理办法"
ACTIVE_TITLE = "浙江财经大学本科学生奖学金评审办法"


@pytest_asyncio.fixture
async def api_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


async def _seed_corpus(factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with factory() as session:
        active = PolicyDocument(
            title=ACTIVE_TITLE,
            doc_number="浙财大〔2025〕302号",
            source_portal="open",
            category="本科生管理类",
            source_url="https://open.zufe.edu.cn/info/scholarship.htm",
            issue_date=date(2025, 4, 1),
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第十条 奖学金申请条件。",
            content_hash="a" * 64,
        )
        new_version = PolicyDocument(
            title=TITLE,
            source_portal="xsgl",
            category="学校规章",
            source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?new",
            status="pending_review",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第十八条 原办法同时废止。",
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
            raw_text="第七条 三种方式。",
            content_hash="d" * 64,
        )
        session.add_all([active, new_version, old_version])
        await session.flush()

        session.add_all(
            [
                PolicyChunk(
                    document_id=active.id,
                    clause_number="第十条",
                    section_title="第二章 评审条件",
                    content="第十条 奖学金申请应当满足学业成绩与综合测评条件。",
                    token_count=30,
                    chunk_index=0,
                    embedding=None,
                    metadata_json={"status": "effective"},
                ),
                PolicyChunk(
                    document_id=old_version.id,
                    clause_number="第七条",
                    section_title="第二章 岗位设置",
                    content="第七条 勤工助学岗位采用固定岗位、临时岗位和专业化团队三种方式。",
                    token_count=32,
                    chunk_index=0,
                    embedding=None,
                    metadata_json={"status": "repealed"},
                ),
                PolicyChunk(
                    document_id=old_version.id,
                    clause_number="第十八条",
                    section_title="第六章 附则",
                    content=(
                        "第十八条 本办法自发文之日起执行，原《浙江财经大学本科学生"
                        "勤工助学管理办法》（浙财大学〔2020〕6号）同时废止。"
                    ),
                    token_count=50,
                    chunk_index=1,
                    embedding=None,
                    metadata_json={"status": "repealed"},
                ),
                PolicyChunk(
                    document_id=new_version.id,
                    clause_number="第七条",
                    section_title="第二章 岗位设置",
                    content="第七条 勤工助学岗位采用固定岗位、临时岗位两种方式。",
                    token_count=28,
                    chunk_index=0,
                    embedding=None,
                    metadata_json={"status": "pending_review"},
                ),
                PolicyChunk(
                    document_id=new_version.id,
                    clause_number="第十八条",
                    section_title="第六章 附则",
                    content=(
                        "第十八条 本办法自发文之日起执行，原《浙江财经大学本科学生"
                        "勤工助学管理办法》（浙财大学〔2020〕6号）同时废止。"
                    ),
                    token_count=50,
                    chunk_index=1,
                    embedding=None,
                    metadata_json={"status": "pending_review"},
                ),
            ]
        )
        relation = PolicyRelation(
            new_doc_id=new_version.id,
            old_doc_id=old_version.id,
            relation_type="repeals",
            evidence_clause=(
                "第十八条 本办法自发文之日起执行，原《浙江财经大学本科学生"
                "勤工助学管理办法》（浙财大学〔2020〕6号）同时废止。"
            ),
        )
        session.add(relation)
        active_notice = NoticeSnapshot(
            title="2026-2027学年校历",
            source_portal="jwc",
            notice_type="calendar",
            source_url="https://jwc.zufe.edu.cn/info/calendar.htm",
            publish_date=date(2026, 4, 24),
            fetched_at=datetime(2026, 11, 29, 7, 2, 26, tzinfo=UTC),
            content="2026-2027学年校历",
            attachment_links=[],
            is_expired=False,
            embedding=None,
        )
        expired_notice = NoticeSnapshot(
            title="2021-2022学年勤工助学通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/notice-old.htm",
            publish_date=date(2021, 9, 1),
            fetched_at=datetime(2021, 9, 2, tzinfo=UTC),
            content="旧通知",
            attachment_links=[],
            is_expired=True,
            embedding=None,
        )
        session.add_all([active_notice, expired_notice])
        checklist = ProcessChecklist(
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
        qa_session = QaSession(user_id=1, title="历史会话")
        other_session = QaSession(user_id=2, title="其他用户会话")
        session.add_all([checklist, qa_session, other_session])
        await session.flush()
        record = QaRecord(
            session_id=qa_session.id,
            question="奖学金怎么申请？",
            answer="请以学校文件为准。",
            mode="G2",
            slots_json={},
            citations_json=[],
            trace_json={},
            has_version_conflict=False,
            is_abstained=False,
            latency_ms=10,
            prompt_tokens=10,
            completion_tokens=5,
        )
        other_record = QaRecord(
            session_id=other_session.id,
            question="其他",
            answer="其他",
            mode="G1",
            slots_json={},
            citations_json=[],
            trace_json={},
            has_version_conflict=False,
            is_abstained=False,
        )
        session.add_all([record, other_record])
        await session.flush()
        feedback = Feedback(
            qa_record_id=record.id,
            user_id=1,
            rating="unhelpful",
            issue_tag="missing_citation",
            comment="请补充引用",
        )
        session.add(feedback)
        await session.commit()
        return {
            "active": active.id,
            "new": new_version.id,
            "old": old_version.id,
            "relation": relation.id,
            "active_notice": active_notice.id,
            "expired_notice": expired_notice.id,
            "session": qa_session.id,
            "other_session": other_session.id,
            "record": record.id,
            "other_record": other_record.id,
            "feedback": feedback.id,
        }


def _policy_evidence(doc_id: int, chunk_id: int = 1) -> Evidence:
    return Evidence(
        index=1,
        source_type="正式政策",
        content=(
            "第十八条 本办法自发文之日起执行，原《浙江财经大学本科学生"
            "勤工助学管理办法》（浙财大学〔2020〕6号）同时废止。"
        ),
        doc_title=TITLE,
        clause_number="第十八条",
        section_title="第六章 附则",
        status="repealed",
        source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?old",
        doc_id=doc_id,
        chunk_id=chunk_id,
    )


def _notice_evidence(notice_id: int) -> Evidence:
    return Evidence(
        index=2,
        source_type="时效通知",
        content="2026-2027学年勤工助学岗位招聘通知。",
        doc_title="勤工助学岗位招聘通知",
        status="active",
        source_url="https://xsgl.zufe.edu.cn/notice.htm",
        fetched_at="2026-11-29T01:02:03+00:00",
        notice_id=notice_id,
    )


class FakeRetriever:
    def __init__(
        self,
        policy_evidence: list[Evidence],
        notice_evidence: list[Evidence],
        calls: list[str],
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
        self.calls.append("retrieve")
        return RetrievalBundle(
            policy_evidence=self.policy_evidence,
            notice_evidence=self.notice_evidence,
            trace={"mode": "fake_g2", "include_notices": True},
        )

    async def retrieve_policy_only(
        self,
        question: str,
        slots: QuerySlots,
        version_context: Any,
        *,
        top_k: int | None = None,
        original_question: str | None = None,
    ) -> RetrievalBundle:
        self.calls.append("retrieve_policy_only")
        evidence = self.policy_evidence[:top_k] if top_k else self.policy_evidence
        return RetrievalBundle(
            policy_evidence=evidence,
            trace={"mode": "fake_policy_only"},
        )

    async def retrieve_notices_only(
        self,
        question: str,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        notice_type: str | None = None,
        top_k: int | None = None,
    ) -> RetrievalBundle:
        self.calls.append("retrieve_notices_only")
        evidence = self.notice_evidence[:top_k] if top_k else self.notice_evidence
        return RetrievalBundle(
            notice_evidence=evidence,
            trace={
                "mode": "fake_notices_only",
                "include_expired": include_expired,
                "notice_type": notice_type,
            },
        )

    async def retrieve_vector_only(self, question: str, *, top_k: int = 15) -> RetrievalBundle:
        self.calls.append("retrieve_vector_only")
        return RetrievalBundle(
            policy_evidence=self.policy_evidence,
            trace={"mode": "G1_vector_only", "include_notices": False},
        )


def _retriever_factory(
    policy_evidence: list[Evidence],
    notice_evidence: list[Evidence],
    calls: list[str],
):
    def factory(*_: Any, **__: Any) -> FakeRetriever:
        return FakeRetriever(policy_evidence, notice_evidence, calls)

    return factory


class ScriptedDeepSeek:
    is_configured = True
    model = "fake-deepseek"

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[list[dict[str, str]]] = []
        self.call_kwargs: list[dict[str, Any]] = []

    async def chat(
        self,
        messages: list[dict[str, str]],
        **kwargs: Any,
    ) -> ChatResult:
        self.calls.append(messages)
        self.call_kwargs.append(kwargs)
        content = self.responses.pop(0) if self.responses else "[]"
        return ChatResult(
            content=content,
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=1,
                prompt_tokens=10,
                completion_tokens=5,
            ),
        )

    async def stream_chat(self, messages: list[dict[str, str]], **_: Any):
        content = self.responses.pop(0) if self.responses else "无回答[1]。"
        for start in range(0, len(content), 8):
            yield ChatStreamChunk(delta=content[start : start + 8])
        yield ChatStreamChunk(
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=1,
                prompt_tokens=10,
                completion_tokens=5,
            )
        )


class StreamingDeepSeek:
    is_configured = True
    model = "fake-stream"

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        return ChatResult(
            content="2020版已废止[1]。",
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=1,
                prompt_tokens=10,
                completion_tokens=5,
            ),
        )

    async def stream_chat(self, messages: list[dict[str, str]], **_: Any):
        for delta in ("2020版已废止", "[1]。"):
            yield ChatStreamChunk(delta=delta)
        yield ChatStreamChunk(
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=1,
                prompt_tokens=10,
                completion_tokens=5,
            )
        )


class CitationCalibrationDeepSeek:
    is_configured = True
    model = "fake-citation-stream"

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        raise AssertionError("流式路径不应回退到非流式生成")

    async def stream_chat(self, messages: list[dict[str, str]], **_: Any):
        for delta in ("2020版已废止[1]", "，另见[99]。",):
            yield ChatStreamChunk(delta=delta)
        yield ChatStreamChunk(
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=1,
                prompt_tokens=10,
                completion_tokens=5,
            )
        )


class FakeBM25:
    def __init__(self, policy_chunks: int = 5, notices: int = 2) -> None:
        self.policy_chunks = policy_chunks
        self.notices = notices
        self.rebuild_calls = 0

    async def rebuild_from_db(self, session: AsyncSession) -> None:
        self.rebuild_calls += 1
        return None

    def health(self) -> dict[str, Any]:
        return {
            "status": "ready",
            "detail": "fake bm25 ready",
            "policy_chunks": self.policy_chunks,
            "notices": self.notices,
            "rebuilt_at": "2026-11-29T00:00:00+00:00",
        }


class FakeRefreshService:
    async def refresh(self, session: AsyncSession, *, mode: str) -> NoticeRefreshResult:
        return NoticeRefreshResult(
            mode=mode,
            notices_new=1,
            notices_updated=0,
            notices_skipped=1,
            notices_failed=0,
            total_notices=3,
            elapsed_seconds=0.1,
            bm25={"status": "ready", "policy_chunks": 5, "notices": 3},
            log_tail="fake crawl log",
        )


def _user(user_id: int = 1, role: str = "student") -> User:
    return User(
        id=user_id,
        username=f"user{user_id}",
        password_hash="not-used",
        role=role,
        grade=None,
        student_type="本科生",
        is_active=True,
    )


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
    state: dict[str, Any],
    *,
    qa_service: Any = None,
    llm_clients: Any = None,
    refresh_service: Any = None,
    authenticate: bool = True,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def override_user() -> User:
        return state["user"]

    app.dependency_overrides[get_db] = override_get_db
    if authenticate:
        app.dependency_overrides[get_current_user] = override_user
        app.dependency_overrides[get_optional_current_user] = override_user
    if qa_service is not None:
        app.dependency_overrides[get_qa_service] = lambda: qa_service
    if llm_clients is not None:
        app.dependency_overrides[get_llm_clients] = lambda: llm_clients
    if refresh_service is not None:
        app.dependency_overrides[get_notice_refresh_service] = lambda: refresh_service

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_tool_registry_schema_validation(api_db: async_sessionmaker[AsyncSession]) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    assert set(registry.names) == {
        "search_policy",
        "get_policy_clauses",
        "compare_policy_versions",
        "search_notices_and_calendar",
        "search_official_web",
        "get_process_checklist",
        "ask_clarification",
    }
    state = AgentState(
        question="勤工助学",
        slots=QuerySlots(student_type="本科生"),
    )
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever([_policy_evidence(ids["old"])], [], []),
            version_resolver=VersionResolver(),
        )
        with pytest.raises(ToolValidationError):
            await registry.execute(
                "search_policy",
                {"query": "勤工助学", "top_k": 99},
                state=state,
                context=context,
            )
        with pytest.raises(ToolValidationError):
            await registry.execute(
                "search_policy",
                {"query": "勤工助学", "unknown": True},
                state=state,
                context=context,
            )
        with pytest.raises(ToolValidationError):
            await registry.execute("not_exists", {}, state=state, context=context)
        with pytest.raises(ToolValidationError):
            await registry.execute(
                "get_policy_clauses",
                {"clause_numbers": ["第一条"]},
                state=state,
                context=context,
            )


@pytest.mark.asyncio
async def test_six_tools_execute_and_normalize(api_db: async_sessionmaker[AsyncSession]) -> None:
    ids = await _seed_corpus(api_db)
    calls: list[str] = []
    registry = build_default_registry()
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    notice_evidence = [_notice_evidence(ids["active_notice"])]
    state = AgentState(
        question="勤工助学 2020 版还能用吗？",
        slots=QuerySlots(student_type="本科生"),
    )
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever(policy_evidence, notice_evidence, calls),
            version_resolver=VersionResolver(),
        )
        search = await registry.execute(
            "search_policy",
            {"query": "勤工助学 2020 版", "include_repealed": True, "top_k": 3},
            state=state,
            context=context,
        )
        assert search.ok is True
        assert state.evidence_pool

        clauses = await registry.execute(
            "get_policy_clauses",
            {"doc_id": ids["old"], "clause_numbers": ["第七条"]},
            state=state,
            context=context,
        )
        assert clauses.ok is True
        assert clauses.data["requested"]

        comparison = await registry.execute(
            "compare_policy_versions",
            {"topic_or_doc_number": "浙财大学〔2020〕6号 勤工助学管理办法"},
            state=state,
            context=context,
        )
        assert comparison.ok is True
        assert comparison.data["diff"]["changed"]

        notices = await registry.execute(
            "search_notices_and_calendar",
            {"query": "勤工助学通知", "notice_type": "notice"},
            state=state,
            context=context,
        )
        assert notices.ok is True
        assert notices.data["items"][0]["fetched_at"]

        process = await registry.execute(
            "get_process_checklist",
            {"process_name": "勤工助学申请"},
            state=state,
            context=context,
        )
        assert process.ok is True
        assert process.data["materials"] == "未在公开材料中找到"
        assert process.data["steps"] == ["未在公开材料中找到"]

        clarification_state = AgentState(
            question="我能申请吗？",
            slots=QuerySlots(student_type="本科生"),
        )
        clarification = await registry.execute(
            "ask_clarification",
            {
                "missing_slot": "grade",
                "question_to_user": "请选择你的年级",
                "options": ["2024级", "2025级"],
            },
            state=clarification_state,
            context=context,
        )
        assert clarification.ok is True
        assert clarification_state.clarification is not None
        assert clarification_state.final_ready is True


@pytest.mark.asyncio
async def test_tool_observations_expose_doc_id_and_compact_data(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    state = AgentState(
        question="勤工助学 2020 版还能用吗？",
        slots=QuerySlots(student_type="本科生"),
    )
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    notice_evidence = [_notice_evidence(ids["active_notice"])]
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever(policy_evidence, notice_evidence, []),
            version_resolver=VersionResolver(),
        )
        await registry.execute(
            "search_policy",
            {"query": "勤工助学 2020 版", "include_repealed": True, "top_k": 3},
            state=state,
            context=context,
        )
        search_observation = state.observations[-1]
        assert any(
            document["id"] == ids["old"]
            for document in search_observation["data"]["matched_documents"]
        )

        await registry.execute(
            "search_notices_and_calendar",
            {"query": "勤工助学通知", "notice_type": "notice"},
            state=state,
            context=context,
        )
        notice_observation = state.observations[-1]
        assert notice_observation["data"]["items"][0]["attachment_links"] == []

        payload = json.loads(
            build_planner_messages(state, registry)[1]["content"]
        )
        assert any(
            item["doc_id"] == ids["old"] for item in payload["evidence_summary"]
        )
        assert payload["tool_observations"][-1]["data"]["items"]
        assert "attachment_links" in payload["tool_observations"][-1]["data"]["items"][0]


@pytest.mark.asyncio
async def test_planner_records_json_and_tool_errors_for_next_round(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    responses = [
        json.dumps(
            {
                "thought": "参数故意越界",
                "action": "tool",
                "tool_name": "search_policy",
                "tool_args": {"query": "勤工助学", "top_k": 99},
            },
            ensure_ascii=False,
        ),
        "这不是 JSON",
        json.dumps(
            {
                "thought": "结束",
                "action": "final",
                "tool_name": None,
                "tool_args": {},
            },
            ensure_ascii=False,
        ),
    ]
    state = AgentState(
        question="勤工助学 2020 版还能用吗？",
        slots=QuerySlots(student_type="本科生"),
    )
    async with api_db() as session:
        result = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(responses),
            registry=registry,
        ).run(
            state,
            context=ToolContext(
                db=session,
                retriever=FakeRetriever([_policy_evidence(ids["old"])], [], []),
                version_resolver=VersionResolver(),
            ),
        )

    errors = [item for item in result.state.observations if item["ok"] is False]
    assert any("top_k" in item["error"] for item in errors)
    assert any("JSON" in item["error"] for item in errors)
    assert result.state.step_count == 1


@pytest.mark.asyncio
async def test_planner_multistep_trace_and_max_steps(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    calls: list[str] = []
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    registry = build_default_registry()
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever(policy_evidence, [], calls),
            version_resolver=VersionResolver(),
        )
        responses = [
            json.dumps(
                {
                    "thought": "先检索政策",
                    "action": "tool",
                    "tool_name": "search_policy",
                    "tool_args": {"query": "勤工助学", "top_k": 3},
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "thought": "读取精确条款",
                    "action": "tool",
                    "tool_name": "get_policy_clauses",
                    "tool_args": {
                        "doc_id": ids["old"],
                        "clause_numbers": ["第七条"],
                    },
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "thought": "证据足够",
                    "action": "final",
                    "tool_name": None,
                    "tool_args": {},
                },
                ensure_ascii=False,
            ),
        ]
        state = AgentState(
            question="勤工助学 2020 版还能用吗？",
            slots=QuerySlots(student_type="本科生"),
            max_steps=4,
        )
        result = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(responses),
            registry=registry,
            max_steps=4,
        ).run(state, context=context)
        assert result.fallback_to_g2 is False
        assert result.state.final_ready is True
        assert result.state.step_count == 2
        assert len(result.state.trace_steps) >= 3
        assert any(step.tool_name == "search_policy" for step in result.state.trace_steps)

        always_tool = [
            json.dumps(
                {
                    "thought": "继续检索",
                    "action": "tool",
                    "tool_name": "search_policy",
                    "tool_args": {"query": "勤工助学", "top_k": 3},
                },
                ensure_ascii=False,
            )
            for _ in range(10)
        ]
        max_state = AgentState(
            question="勤工助学 2020 版还能用吗？",
            slots=QuerySlots(student_type="本科生"),
            max_steps=4,
        )
        fake = ScriptedDeepSeek(always_tool)
        max_result = await PlannerExecutor(
            deepseek=fake,
            registry=registry,
            max_steps=4,
        ).run(max_state, context=context)
        assert max_result.fallback_to_g2 is False
        assert max_result.state.final_ready is True
        assert max_result.state.step_count == 4
        assert max_result.evidence
        assert len(fake.calls) == 4
        assert fake.call_kwargs[0]["response_format"] == {"type": "json_object"}

        empty_state = AgentState(
            question="不存在的政策",
            slots=QuerySlots(student_type="本科生"),
            max_steps=4,
        )
        empty_result = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(always_tool),
            registry=registry,
            max_steps=4,
        ).run(
            empty_state,
            context=ToolContext(
                db=session,
                retriever=FakeRetriever([], [], []),
                version_resolver=VersionResolver(),
            ),
        )
        assert empty_result.fallback_to_g2 is True
        assert empty_result.state.step_count == 4
        assert empty_result.fallback_reason == "达到最大步数且未收集到有效证据"


@pytest.mark.asyncio
async def test_clarification_only_once(api_db: async_sessionmaker[AsyncSession]) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    clarification_response = json.dumps(
        {
            "thought": "年级缺失",
            "action": "tool",
            "tool_name": "ask_clarification",
            "tool_args": {
                "missing_slot": "grade",
                "question_to_user": "请选择你的年级",
                "options": ["2024级", "2025级"],
            },
        },
        ensure_ascii=False,
    )
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever([_policy_evidence(ids["old"])], [], []),
            version_resolver=VersionResolver(),
        )
        first_state = AgentState(
            question="我能申请勤工助学吗？",
            slots=QuerySlots(student_type="本科生"),
        )
        first = await PlannerExecutor(
            deepseek=ScriptedDeepSeek([clarification_response]),
            registry=registry,
        ).run(first_state, context=context)
        assert first.clarification is not None
        assert first.clarification.missing_slot == "grade"

        second_state = AgentState(
            question="我能申请勤工助学吗？",
            slots=QuerySlots(student_type="本科生"),
            clarification_asked=True,
        )
        second = await PlannerExecutor(
            deepseek=ScriptedDeepSeek([clarification_response, clarification_response]),
            registry=registry,
        ).run(second_state, context=context)
        assert second.clarification is None
        assert second.fallback_to_g2 is True


@pytest.mark.asyncio
async def test_invalid_planner_json_falls_back_to_g2(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    service = QAService(
        deepseek=ScriptedDeepSeek(["not json", "still not json", "2020版已废止[1]。"]),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_evidence, [], []),
    )
    async with api_db() as session:
        result = await service.ask(
            session,
            question="勤工助学 2020 版还能用吗？",
            mode="G3",
            student_type="本科生",
            user_id=1,
        )
    assert result.mode == "G2"
    assert result.trace["requested_mode"] == "G3"
    assert result.trace["execution_mode"] == "G2"
    assert result.trace["fallback_to_g2"] is True
    assert result.trace["agent"]["fallback_to_g2"] is True
    assert result.answer.startswith("2020版已废止")
    assert result.citations


@pytest.mark.asyncio
async def test_sse_event_order_and_persistence(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    service = QAService(
        deepseek=StreamingDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_evidence, [], []),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G2",
                "student_type": "本科生",
            },
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(response.text)
    names = [event[0] for event in events]
    assert names.count("trace") >= 2
    assert "citations" in names
    assert "token" in names
    assert names[-1] == "done"
    assert names.index("citations") < names.index("token")
    done = events[-1][1]
    assert done["qa_record_id"]
    assert done["session_id"]

    async with api_db() as session:
        records = list(await session.scalars(select(QaRecord)))
        assert len(records) == 3
        assert any(record.mode == "G2" for record in records)


@pytest.mark.asyncio
async def test_sse_defers_verified_citations_to_done(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    service = QAService(
        deepseek=CitationCalibrationDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [_notice_evidence(ids["active_notice"])],
            [],
        ),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G2",
                "student_type": "本科生",
            },
        )

    events = _parse_sse(response.text)
    citation_payloads = [
        data["citations"] for name, data in events if name == "citations"
    ]
    # 流式阶段只发原始编号的完整证据；重编号后的权威引用随 done 一次性下发。
    assert len(citation_payloads) == 1
    assert len(citation_payloads[0]) == 2
    done = events[-1][1]
    assert [item["index"] for item in done["citations"]] == [1]
    assert done["citations"][0]["original_index"] == 1
    assert done["citations"][0]["chunk_id"] == 3
    assert "2020版已废止[1]，另见。" in done["answer"]
    assert "引用校验提示" not in done["answer"]
    assert any("无效引用编号" in warning for warning in done["warnings"])
    assert done["answer"].startswith("2020版已废止[1]")

    async with api_db() as session:
        record = await session.get(QaRecord, done["qa_record_id"])
        assert record is not None
        assert record.answer == done["answer"]
        assert [item["index"] for item in record.citations_json] == [1]


@pytest.mark.asyncio
async def test_g3_planner_failure_with_evidence_skips_fallback(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    responses = [
        _g3_planner_responses()[0],
        "not json",
        "still not json",
        "2020版已废止[1]。",
    ]
    service = QAService(
        deepseek=ScriptedDeepSeek(responses),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    async with api_db() as session:
        result = await service.ask(
            session,
            question="勤工助学 2020 版还能用吗？",
            mode="G3",
            student_type="本科生",
            user_id=1,
        )

    assert result.mode == "G3"
    assert result.trace["fallback_to_g2"] is False
    assert result.trace["agent"]["fallback_to_g2"] is False
    assert result.answer.startswith("2020版已废止")
    assert not any(step.get("phase") == "fallback" for step in result.trace["steps"])


@pytest.mark.asyncio
async def test_prior_clarification_record_does_not_auto_suppress_question(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    async with api_db() as session:
        record = await session.get(QaRecord, ids["record"])
        assert record is not None
        record.trace_json = {
            "clarification": {
                "missing_slot": "grade",
                "question": "请选择你的年级",
                "options": ["2024级", "2025级"],
            }
        }
        await session.commit()
    service = QAService(
        deepseek=ScriptedDeepSeek(["2020版已废止[1]。", "2020版已废止[1]。"]),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    async with api_db() as session:
        result = await service.ask(
            session,
            question="勤工助学 2020 版还能用吗？",
            mode="G2",
            session_id=ids["session"],
            student_type="本科生",
            user_id=1,
            clarification_asked=False,
        )
        follow_up = await service.ask(
            session,
            question="2024级：勤工助学 2020 版还能用吗？",
            mode="G2",
            session_id=ids["session"],
            student_type="本科生",
            user_id=1,
            clarification_asked=True,
        )

    assert result.trace["clarification_asked"] is False
    assert follow_up.trace["clarification_asked"] is True


@pytest.mark.asyncio
async def test_stream_done_not_blocked_by_title_refinement(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_corpus(api_db)

    async def slow_refine(*_: Any, **__: Any) -> None:
        await asyncio.sleep(0.4)
        return None

    monkeypatch.setattr(
        "app.services.qa.service.maybe_refine_session_title",
        slow_refine,
    )
    service = QAService(
        deepseek=StreamingDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
        session_factory=api_db,
    )
    state = {"user": _user(1, "admin")}
    started = time.perf_counter()
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "请问勤工助学 2020 版管理办法现在还能用吗？",
                "mode": "G2",
                "student_type": "本科生",
            },
        )
    elapsed = time.perf_counter() - started
    events = _parse_sse(response.text)

    assert response.status_code == 200
    assert elapsed < 0.35
    assert events[-1][0] == "done"
    assert events[-1][1]["qa_record_id"]
    tasks = list(service._background_tasks)
    if tasks:
        await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_sessions_feedback_policies_notices_and_processes(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    state = {"user": _user(1)}
    async with _api_client(api_db, state) as client:
        sessions = await client.get("/api/v1/qa/sessions")
        assert sessions.status_code == 200
        assert sessions.json()["total"] == 1
        assert sessions.json()["items"][0]["record_count"] == 1

        detail = await client.get(f"/api/v1/qa/sessions/{ids['session']}")
        assert detail.status_code == 200
        assert len(detail.json()["records"]) == 1
        assert detail.json()["records"][0]["user_feedback"] == "unhelpful"
        forbidden_session = await client.get(f"/api/v1/qa/sessions/{ids['other_session']}")
        assert forbidden_session.status_code == 403

        feedback = await client.post(
            "/api/v1/feedback",
            json={
                "qa_record_id": ids["record"],
                "rating": "helpful",
                "comment": "回答清楚",
            },
        )
        assert feedback.status_code == 201
        detail_after_feedback = await client.get(f"/api/v1/qa/sessions/{ids['session']}")
        assert detail_after_feedback.json()["records"][0]["user_feedback"] == "helpful"

        policies = await client.get("/api/v1/policies", params={"keyword": "奖学金"})
        assert policies.status_code == 200
        assert policies.json()["total"] >= 1
        policy_detail = await client.get(f"/api/v1/policies/{ids['old']}")
        assert policy_detail.status_code == 200
        assert policy_detail.json()["chunks"]
        # ids["new"] 为 pending_review，学生视角下关联关系应被隐藏，对比返回 404。
        assert policy_detail.json()["relations"] == []
        hidden_comparison = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["old"], "new_doc_id": ids["new"]},
        )
        assert hidden_comparison.status_code == 404
        assert hidden_comparison.json()["code"] == "POLICY_NOT_FOUND"

        state["user"] = _user(1, "admin")
        admin_detail = await client.get(f"/api/v1/policies/{ids['old']}")
        assert admin_detail.status_code == 200
        assert admin_detail.json()["relations"]
        comparison = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["old"], "new_doc_id": ids["new"]},
        )
        assert comparison.status_code == 200
        assert comparison.json()["changed"]
        state["user"] = _user(1, "student")

        notices = await client.get(
            "/api/v1/notices",
            params={"only_active": False, "semester_only": False},
        )
        assert notices.status_code == 200
        assert notices.json()["total"] == 2
        active_notices = await client.get("/api/v1/notices", params={"only_active": True})
        assert active_notices.json()["total"] == 1
        processes = await client.get("/api/v1/processes")
        assert processes.status_code == 200
        # 学生视角屏蔽待核验（字段不完整）的办事清单。
        assert processes.json() == []
        state["user"] = _user(1, "admin")
        admin_processes = await client.get("/api/v1/processes")
        assert admin_processes.status_code == 200
        assert (
            admin_processes.json()[0]["steps"]["materials"]
            == "未在公开材料中找到"
        )

        state["user"] = _user(2, "student")
        other_feedback = await client.post(
            "/api/v1/feedback",
            json={"qa_record_id": ids["record"], "rating": "unhelpful"},
        )
        assert other_feedback.status_code == 403

        state["user"] = _user(1, "student")
        deleted = await client.delete(f"/api/v1/qa/sessions/{ids['session']}")
        assert deleted.status_code == 204
        missing = await client.get(f"/api/v1/qa/sessions/{ids['session']}")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_policy_meta_categories_and_compare_pairs(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    async with api_db() as session:
        session.add(
            PolicyDocument(
                title="未分类测试政策",
                source_portal="open",
                category=None,
                status="effective",
                raw_text="第一条 未分类政策。",
                content_hash="e" * 64,
            )
        )
        await session.commit()

    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state) as client:
        meta = await client.get("/api/v1/policies/meta")
        assert meta.status_code == 200, meta.text
        body = meta.json()
        # 重复的“学校规章”需要去重，空分类不进入列表，结果按字符序排序。
        assert body["categories"] == ["学校规章", "本科生管理类"]
        assert len(body["compare_pairs"]) == 1
        pair = body["compare_pairs"][0]
        assert pair["id"] == ids["relation"]
        assert pair["relation_type"] == "repeals"
        assert pair["new_doc_id"] == ids["new"]
        assert pair["new_title"] == TITLE
        assert pair["old_doc_id"] == ids["old"]
        assert pair["old_title"] == TITLE
        assert pair["evidence_clause"]

        # 学生态下任一端为 pending_review 的关系对不得出现在 compare_pairs。
        state["user"] = _user(1, "student")
        student_meta = await client.get("/api/v1/policies/meta")
        assert student_meta.status_code == 200, student_meta.text
        student_body = student_meta.json()
        assert student_body["categories"] == ["学校规章", "本科生管理类"]
        assert student_body["compare_pairs"] == []

        # /meta 必须注册在 /{doc_id} 之前，否则会被当作 doc_id 解析而返回 422。
        detail = await client.get(f"/api/v1/policies/{ids['old']}")
        assert detail.status_code == 200
        missing = await client.get("/api/v1/policies/999999")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_list_policies_locate_doc_id(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    created_ids: list[tuple[int, str, str | None]] = []
    async with api_db() as session:
        # 构造 12 份不同状态与发文日期的政策（page_size=5 时共 3 页）
        specs = [
            ("effective", "奖学金", date(2026, 6, 10)),
            ("effective", "奖学金", date(2026, 6, 9)),
            ("effective", "学籍", date(2026, 6, 8)),
            ("effective", "奖学金", date(2026, 6, 7)),
            ("effective", "学籍", date(2026, 6, 6)),
            ("effective", "奖学金", date(2026, 6, 5)),
            ("effective", "奖学金", date(2026, 6, 4)),
            ("pending_review", "奖学金", date(2026, 6, 12)),
            ("pending_review", "学籍", date(2026, 6, 11)),
            ("repealed", "奖学金", date(2025, 5, 2)),
            ("repealed", "学籍", date(2025, 5, 1)),
            ("repealed", "奖学金", None),
        ]
        docs: list[PolicyDocument] = []
        for idx, (status, category, issue_date) in enumerate(specs, start=1):
            doc = PolicyDocument(
                title=f"定位测试政策 {idx}",
                source_portal="open",
                category=category,
                status=status,
                issue_date=issue_date,
                raw_text=f"第{idx}条 内容",
                content_hash=f"{idx:064x}",
            )
            docs.append(doc)
        session.add_all(docs)
        await session.commit()
        for doc in docs:
            created_ids.append((doc.id, doc.status, doc.category))

    # 全局排序：effective (7份) -> pending_review (2份) -> repealed (3份)
    # repealed 且 issue_date=None 的最后一份（index 11）位于第 12 条（第 3 页）
    page3_doc_id = created_ids[11][0]
    # effective + 奖学金 共 5 份：index 0, 1, 3, 5, 6；用 page_size=2 时 index 6 位于第 3 页
    filtered_page3_doc_id = created_ids[6][0]
    repealed_doc_id = created_ids[9][0]

    pending_doc_id = created_ids[7][0]
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state) as client:
        # 1. 管理员视角：传入位于第 3 页文档的 locate_doc_id（即使 page=1），自动定位到第 3 页
        located = await client.get(
            "/api/v1/policies",
            params={"page": 1, "page_size": 5, "locate_doc_id": page3_doc_id},
        )
        assert located.status_code == 200
        located_body = located.json()
        assert located_body["page"] == 3
        assert located_body["total"] == 12
        assert located_body["pages"] == 3
        assert page3_doc_id in [item["id"] for item in located_body["items"]]

        # 2. 学生视角：屏蔽 2 份 pending_review，total=10 / pages=2，page3_doc_id 位于第 2 页
        state["user"] = _user(1, "student")
        student_located = await client.get(
            "/api/v1/policies",
            params={"page": 1, "page_size": 5, "locate_doc_id": page3_doc_id},
        )
        assert student_located.status_code == 200
        student_located_body = student_located.json()
        assert student_located_body["page"] == 2
        assert student_located_body["total"] == 10
        assert student_located_body["pages"] == 2
        assert page3_doc_id in [item["id"] for item in student_located_body["items"]]

        student_pending_probe = await client.get(
            "/api/v1/policies",
            params={"page": 1, "page_size": 5, "locate_doc_id": pending_doc_id},
        )
        assert student_pending_probe.status_code == 200
        student_probe_body = student_pending_probe.json()
        assert student_probe_body["page"] == 1
        assert student_probe_body["total"] == 10
        assert pending_doc_id not in [item["id"] for item in student_probe_body["items"]]

        # 3. 携带匹配筛选条件 + locate_doc_id 时，返回筛选结果中的正确页码
        filtered_located = await client.get(
            "/api/v1/policies",
            params={
                "page": 1,
                "page_size": 2,
                "status": "effective",
                "category": "奖学金",
                "locate_doc_id": filtered_page3_doc_id,
            },
        )
        assert filtered_located.status_code == 200
        filtered_body = filtered_located.json()
        assert filtered_body["page"] == 3
        assert filtered_body["total"] == 5
        assert [item["id"] for item in filtered_body["items"]] == [filtered_page3_doc_id]

        # 4. 筛选条件排除了目标文档时，保持默认 page=1 与正常筛选结果
        excluded = await client.get(
            "/api/v1/policies",
            params={
                "page": 1,
                "page_size": 5,
                "status": "effective",
                "locate_doc_id": repealed_doc_id,
            },
        )
        assert excluded.status_code == 200
        excluded_body = excluded.json()
        assert excluded_body["page"] == 1
        assert excluded_body["total"] == 7
        assert repealed_doc_id not in [item["id"] for item in excluded_body["items"]]

        # 5. 不存在的 locate_doc_id 或空结果时保持正常默认行为
        missing_doc = await client.get(
            "/api/v1/policies",
            params={"page": 1, "page_size": 5, "locate_doc_id": 999999},
        )
        assert missing_doc.status_code == 200
        assert missing_doc.json()["page"] == 1
        assert len(missing_doc.json()["items"]) == 5

        empty_filtered = await client.get(
            "/api/v1/policies",
            params={
                "page": 1,
                "page_size": 5,
                "keyword": "完全不存在的关键词xyz",
                "locate_doc_id": page3_doc_id,
            },
        )
        assert empty_filtered.status_code == 200
        assert empty_filtered.json()["page"] == 1
        assert empty_filtered.json()["total"] == 0
        assert empty_filtered.json()["items"] == []


@pytest.mark.asyncio
async def test_list_notices_locate_notice_id(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    async with api_db() as session:
        # 12 条本学期有效通知（page_size=5 时共 3 页），来源交替 xsgl/jwc。
        notices: list[NoticeSnapshot] = []
        for idx in range(1, 13):
            notices.append(
                NoticeSnapshot(
                    title=f"定位通知 {idx}",
                    source_portal="jwc" if idx % 2 == 0 else "xsgl",
                    notice_type="notice",
                    source_url=f"https://xsgl.zufe.edu.cn/locate-{idx}.htm",
                    publish_date=date(2026, 9, idx),
                    # fetched_at 采用相反顺序，用于验证排序规则切换后的定位页码。
                    fetched_at=datetime(2026, 9, 13 - idx, 8, 0, tzinfo=UTC),
                    content=f"定位通知正文 {idx}",
                    attachment_links=[],
                    is_expired=False,
                )
            )
        # 往期未过期通知：默认学期筛选下不可见，放开筛选后位于完整目录末尾。
        past_notice = NoticeSnapshot(
            title="往期通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/locate-past.htm",
            publish_date=date(2025, 1, 10),
            fetched_at=datetime(2025, 1, 10, 8, 0, tzinfo=UTC),
            content="往期通知正文",
            attachment_links=[],
            is_expired=False,
        )
        # 已过期通知：默认 only_active 过滤，完整目录中排在未过期通知之后。
        expired_notice = NoticeSnapshot(
            title="已过期通知",
            source_portal="jwc",
            notice_type="notice",
            source_url="https://jwc.zufe.edu.cn/locate-expired.htm",
            publish_date=date(2026, 9, 5),
            fetched_at=datetime(2026, 9, 5, 8, 0, tzinfo=UTC),
            content="已过期通知正文",
            attachment_links=[],
            is_expired=True,
        )
        session.add_all([*notices, past_notice, expired_notice])
        await session.commit()
        newest_id = notices[11].id
        oldest_id = notices[0].id
        jwc_oldest_id = notices[1].id
        past_id = past_notice.id
        expired_id = expired_notice.id

    state = {"user": _user(1)}
    async with _api_client(api_db, state) as client:
        # 1. 首页目标：即使缺省 page，也返回目标所在第 1 页。
        first = await client.get(
            "/api/v1/notices",
            params={"page": 1, "page_size": 5, "locate_notice_id": newest_id},
        )
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["page"] == 1
        assert first_body["total"] == 12
        assert first_body["pages"] == 3
        assert newest_id in [item["id"] for item in first_body["items"]]

        # 2. 跨页目标：按 publish_date 倒序，最早一条位于第 3 页。
        cross_page = await client.get(
            "/api/v1/notices",
            params={"page": 1, "page_size": 5, "locate_notice_id": oldest_id},
        )
        assert cross_page.status_code == 200
        cross_body = cross_page.json()
        assert cross_body["page"] == 3
        assert cross_body["total"] == 12
        assert cross_body["pages"] == 3
        assert oldest_id in [item["id"] for item in cross_body["items"]]

        # 3. 按 sort_by=fetched_at 倒序时，同一条通知回到第 1 页。
        fetched_located = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 5,
                "sort_by": "fetched_at",
                "locate_notice_id": oldest_id,
            },
        )
        assert fetched_located.status_code == 200
        fetched_body = fetched_located.json()
        assert fetched_body["page"] == 1
        assert oldest_id in [item["id"] for item in fetched_body["items"]]

        # 4. 携带来源筛选时，按筛选结果中的排名计算页码。
        filtered = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 2,
                "source_portal": "jwc",
                "locate_notice_id": jwc_oldest_id,
            },
        )
        assert filtered.status_code == 200
        filtered_body = filtered.json()
        assert filtered_body["page"] == 3
        assert filtered_body["total"] == 6
        assert filtered_body["pages"] == 3
        assert jwc_oldest_id in [item["id"] for item in filtered_body["items"]]

        # 5. 目标被当前筛选条件排除时保持默认页码；
        # 放开学期/时效筛选后可完整定位，并包含往期与已过期通知。
        excluded = await client.get(
            "/api/v1/notices",
            params={"page": 1, "page_size": 5, "locate_notice_id": past_id},
        )
        assert excluded.status_code == 200
        excluded_body = excluded.json()
        assert excluded_body["page"] == 1
        assert excluded_body["total"] == 12
        assert past_id not in [item["id"] for item in excluded_body["items"]]

        full_past = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 5,
                "only_active": False,
                "semester_only": False,
                "locate_notice_id": past_id,
            },
        )
        assert full_past.status_code == 200
        full_past_body = full_past.json()
        assert full_past_body["page"] == 3
        assert full_past_body["total"] == 14
        assert full_past_body["pages"] == 3
        assert past_id in [item["id"] for item in full_past_body["items"]]

        full_expired = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 5,
                "only_active": False,
                "semester_only": False,
                "locate_notice_id": expired_id,
            },
        )
        assert full_expired.status_code == 200
        full_expired_body = full_expired.json()
        assert full_expired_body["page"] == 3
        assert full_expired_body["total"] == 14
        assert expired_id in [item["id"] for item in full_expired_body["items"]]

        # 6. 不存在的 ID 或空结果时保持正常默认行为。
        missing = await client.get(
            "/api/v1/notices",
            params={"page": 1, "page_size": 5, "locate_notice_id": 999999},
        )
        assert missing.status_code == 200
        assert missing.json()["page"] == 1
        assert len(missing.json()["items"]) == 5

        empty = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 5,
                "keyword": "完全不存在的关键词xyz",
                "locate_notice_id": newest_id,
            },
        )
        assert empty.status_code == 200
        assert empty.json()["page"] == 1
        assert empty.json()["total"] == 0
        assert empty.json()["items"] == []


@pytest.mark.asyncio
async def test_notices_pinned_visibility_and_ordering(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    async with api_db() as session:
        current_newest = NoticeSnapshot(
            title="本学期最新通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/pinned-current-newest.htm",
            publish_date=date(2026, 9, 20),
            fetched_at=datetime(2026, 9, 20, 8, 0, tzinfo=UTC),
            content="本学期最新通知正文",
            attachment_links=[],
            is_expired=False,
        )
        current_older = NoticeSnapshot(
            title="本学期较早通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/pinned-current-older.htm",
            publish_date=date(2026, 9, 5),
            fetched_at=datetime(2026, 9, 5, 8, 0, tzinfo=UTC),
            content="本学期较早通知正文",
            attachment_links=[],
            is_expired=False,
        )
        pinned = NoticeSnapshot(
            title="缓考申请注意事项",
            source_portal="jwc",
            notice_type="notice",
            source_url="https://jwc.zufe.edu.cn/pinned-long-term.htm",
            publish_date=date(2025, 3, 5),
            fetched_at=datetime(2025, 3, 5, 8, 0, tzinfo=UTC),
            content="置顶长期通知正文",
            attachment_links=[],
            is_expired=False,
            is_pinned=True,
        )
        expired_pinned = NoticeSnapshot(
            title="已过期的置顶通知",
            source_portal="jwc",
            notice_type="notice",
            source_url="https://jwc.zufe.edu.cn/pinned-expired.htm",
            publish_date=date(2025, 2, 1),
            fetched_at=datetime(2025, 2, 1, 8, 0, tzinfo=UTC),
            content="已过期置顶通知正文",
            attachment_links=[],
            is_expired=True,
            is_pinned=True,
        )
        session.add_all([current_newest, current_older, pinned, expired_pinned])
        await session.commit()
        pinned_id = pinned.id
        current_newest_id = current_newest.id
        current_older_id = current_older.id
        expired_pinned_id = expired_pinned.id

    state = {"user": _user(1)}
    async with _api_client(api_db, state) as client:
        # 本学期视图：往期发布的未过期置顶通知可见，且排在本学期非置顶通知之前。
        semester = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 10,
                "only_active": True,
                "semester_only": True,
            },
        )
        assert semester.status_code == 200
        semester_body = semester.json()
        assert semester_body["total"] == 3
        assert [item["id"] for item in semester_body["items"]] == [
            pinned_id,
            current_newest_id,
            current_older_id,
        ]
        assert semester_body["items"][0]["is_pinned"] is True
        assert expired_pinned_id not in [item["id"] for item in semester_body["items"]]

        # 完整目录视图：即使非置顶通知发布日期更新，置顶通知仍排在前面。
        archive = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 10,
                "only_active": True,
                "semester_only": False,
            },
        )
        assert archive.status_code == 200
        archive_body = archive.json()
        assert archive_body["total"] == 3
        assert [item["id"] for item in archive_body["items"]] == [
            pinned_id,
            current_newest_id,
            current_older_id,
        ]

        # locate_notice_id 复用同一排序，置顶通知稳定定位到第 1 页。
        located = await client.get(
            "/api/v1/notices",
            params={
                "page": 2,
                "page_size": 2,
                "only_active": True,
                "semester_only": True,
                "locate_notice_id": pinned_id,
            },
        )
        assert located.status_code == 200
        located_body = located.json()
        assert located_body["page"] == 1
        assert located_body["total"] == 3
        assert [item["id"] for item in located_body["items"]][0] == pinned_id

        located_full = await client.get(
            "/api/v1/notices",
            params={
                "page": 2,
                "page_size": 2,
                "only_active": True,
                "semester_only": False,
                "locate_notice_id": pinned_id,
            },
        )
        assert located_full.status_code == 200
        located_full_body = located_full.json()
        assert located_full_body["page"] == 1
        assert [item["id"] for item in located_full_body["items"]][0] == pinned_id


@pytest.mark.asyncio
async def test_policy_pending_review_role_isolation(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    async with api_db() as session:
        eff_a = PolicyDocument(
            title="隔离测试现行政策A",
            source_portal="open",
            category="通用分类",
            status="effective",
            issue_date=date(2026, 5, 1),
            raw_text="第一条 现行政策A。",
            content_hash="1" * 64,
        )
        rep_a = PolicyDocument(
            title="隔离测试废止政策A",
            source_portal="open",
            category="通用分类",
            status="repealed",
            issue_date=date(2024, 5, 1),
            raw_text="第一条 废止政策A。",
            content_hash="2" * 64,
        )
        rep_bridge = PolicyDocument(
            title="隔离测试桥接旧版",
            source_portal="xsgl",
            category="桥接分类",
            status="repealed",
            issue_date=date(2023, 5, 1),
            raw_text="第一条 桥接旧版。",
            content_hash="3" * 64,
        )
        pending_mid = PolicyDocument(
            title="隔离测试待核验中版",
            source_portal="xsgl",
            category="仅待核验分类",
            status="pending_review",
            issue_date=date(2025, 5, 1),
            raw_text="第一条 待核验中版。",
            content_hash="4" * 64,
        )
        eff_bridge = PolicyDocument(
            title="隔离测试桥接新版",
            source_portal="xsgl",
            category="桥接分类",
            status="effective",
            issue_date=date(2026, 6, 1),
            raw_text="第一条 桥接新版。",
            content_hash="5" * 64,
        )
        session.add_all([eff_a, rep_a, rep_bridge, pending_mid, eff_bridge])
        await session.flush()

        for doc, body in (
            (eff_a, "第一条 现行政策A内容。"),
            (rep_a, "第一条 废止政策A内容。"),
            (rep_bridge, "第一条 桥接旧版内容。"),
            (pending_mid, "第一条 待核验中版内容。"),
            (eff_bridge, "第一条 桥接新版内容。"),
        ):
            session.add(
                PolicyChunk(
                    document_id=doc.id,
                    clause_number="第一条",
                    content=body,
                    token_count=10,
                    chunk_index=0,
                    embedding=None,
                    metadata_json={"status": doc.status},
                )
            )

        rel_visible = PolicyRelation(
            new_doc_id=eff_a.id,
            old_doc_id=rep_a.id,
            relation_type="repeals",
            evidence_clause="第一条 废止A。",
        )
        rel_pending_old = PolicyRelation(
            new_doc_id=pending_mid.id,
            old_doc_id=rep_bridge.id,
            relation_type="repeals",
            evidence_clause="第一条 待核验废止旧版。",
        )
        rel_pending_new = PolicyRelation(
            new_doc_id=eff_bridge.id,
            old_doc_id=pending_mid.id,
            relation_type="amends",
            evidence_clause="第一条 修订待核验。",
        )
        session.add_all([rel_visible, rel_pending_old, rel_pending_new])
        await session.commit()
        ids = {
            "eff_a": eff_a.id,
            "rep_a": rep_a.id,
            "rep_bridge": rep_bridge.id,
            "pending": pending_mid.id,
            "eff_bridge": eff_bridge.id,
            "rel_visible": rel_visible.id,
        }

    # 管理员可见全部文档、分类、关系链与对比。
    admin_state = {"user": _user(1, "admin")}
    async with _api_client(api_db, admin_state) as client:
        all_list = await client.get("/api/v1/policies", params={"page_size": 20})
        assert all_list.status_code == 200
        assert all_list.json()["total"] == 5

        pending_only = await client.get(
            "/api/v1/policies", params={"status": "pending_review"}
        )
        assert pending_only.status_code == 200
        assert [item["id"] for item in pending_only.json()["items"]] == [ids["pending"]]

        meta = await client.get("/api/v1/policies/meta")
        assert meta.status_code == 200
        assert "仅待核验分类" in meta.json()["categories"]
        assert len(meta.json()["compare_pairs"]) == 3

        detail_pending = await client.get(f"/api/v1/policies/{ids['pending']}")
        assert detail_pending.status_code == 200

        bridge_detail = await client.get(f"/api/v1/policies/{ids['eff_bridge']}")
        assert bridge_detail.status_code == 200
        assert {item["id"] for item in bridge_detail.json()["version_chain"]} == {
            ids["rep_bridge"],
            ids["pending"],
            ids["eff_bridge"],
        }

        cmp_admin = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["rep_bridge"], "new_doc_id": ids["pending"]},
        )
        assert cmp_admin.status_code == 200

    # 学生与匿名访问视角完全一致：pending_review 彻底不可见。
    async def assert_non_admin_isolated(client: AsyncClient) -> None:
        listed = await client.get("/api/v1/policies", params={"page_size": 20})
        assert listed.status_code == 200
        listed_body = listed.json()
        assert listed_body["total"] == 4
        assert listed_body["pages"] == 1
        assert ids["pending"] not in [item["id"] for item in listed_body["items"]]

        forced_pending = await client.get(
            "/api/v1/policies", params={"status": "pending_review"}
        )
        assert forced_pending.status_code == 200
        assert forced_pending.json()["items"] == []
        assert forced_pending.json()["total"] == 0
        assert forced_pending.json()["pages"] == 0

        meta = await client.get("/api/v1/policies/meta")
        assert meta.status_code == 200
        assert "仅待核验分类" not in meta.json()["categories"]
        assert [pair["id"] for pair in meta.json()["compare_pairs"]] == [
            ids["rel_visible"]
        ]

        hidden_detail = await client.get(f"/api/v1/policies/{ids['pending']}")
        assert hidden_detail.status_code == 404
        assert hidden_detail.json()["code"] == "POLICY_NOT_FOUND"

        # 经由 pending_review 桥接的文档不得保留关系或悬空出现在 version_chain 中。
        bridge_detail = await client.get(f"/api/v1/policies/{ids['eff_bridge']}")
        assert bridge_detail.status_code == 200
        assert bridge_detail.json()["relations"] == []
        assert [item["id"] for item in bridge_detail.json()["version_chain"]] == [
            ids["eff_bridge"]
        ]

        visible_detail = await client.get(f"/api/v1/policies/{ids['eff_a']}")
        assert visible_detail.status_code == 200
        assert [rel["id"] for rel in visible_detail.json()["relations"]] == [
            ids["rel_visible"]
        ]
        assert {item["id"] for item in visible_detail.json()["version_chain"]} == {
            ids["eff_a"],
            ids["rep_a"],
        }

        for old_id, new_id in (
            (ids["rep_bridge"], ids["pending"]),
            (ids["pending"], ids["eff_bridge"]),
        ):
            blocked = await client.get(
                "/api/v1/policies/compare",
                params={"old_doc_id": old_id, "new_doc_id": new_id},
            )
            assert blocked.status_code == 404
            assert blocked.json()["code"] == "POLICY_NOT_FOUND"

        allowed_cmp = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["rep_a"], "new_doc_id": ids["eff_a"]},
        )
        assert allowed_cmp.status_code == 200

    async with _api_client(api_db, {"user": _user(2, "student")}) as student_client:
        await assert_non_admin_isolated(student_client)

    async with _api_client(api_db, {}, authenticate=False) as anon_client:
        await assert_non_admin_isolated(anon_client)


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.strip().split("\n\n"):
        event_name = None
        data: dict[str, Any] | None = None
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if event_name and data is not None:
            events.append((event_name, data))
    return events


@pytest.mark.asyncio
async def test_admin_requires_admin_for_all_endpoints(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_corpus(api_db)
    monkeypatch.setattr(admin_module, "bm25_index", FakeBM25())
    state = {"user": _user(1)}
    fake_clients = SimpleNamespace(
        embedding=SimpleNamespace(is_configured=True),
    )
    async with _api_client(
        api_db,
        state,
        llm_clients=fake_clients,
        refresh_service=FakeRefreshService(),
    ) as client:
        requests = [
            (
                "post",
                "/api/v1/admin/policies/upload",
                {
                    "files": {"file": ("policy.txt", "第一条 测试内容。", "text/plain")},
                    "data": {"metadata": "{}"},
                },
            ),
            (
                "patch",
                f"/api/v1/admin/policies/{ids['active']}",
                {"json": {"status": "effective"}},
            ),
            ("delete", f"/api/v1/admin/policies/{ids['active']}", {}),
            (
                "post",
                "/api/v1/admin/processes",
                {"json": {"process_name": "测试流程"}},
            ),
            (
                "patch",
                "/api/v1/admin/processes/1",
                {"json": {"category": "测试分类"}},
            ),
            ("delete", "/api/v1/admin/processes/1", {}),
            (
                "post",
                "/api/v1/admin/policy-relations",
                {
                    "json": {
                        "new_doc_id": ids["new"],
                        "old_doc_id": ids["old"],
                        "relation_type": "repeals",
                    }
                },
            ),
            ("get", "/api/v1/admin/policy-relations", {}),
            ("delete", f"/api/v1/admin/policy-relations/{ids['relation']}", {}),
            ("post", "/api/v1/admin/index/rebuild", {"json": {}}),
            ("post", "/api/v1/admin/notices/refresh", {"json": {"mode": "smoke"}}),
            ("get", "/api/v1/admin/notices/sync-status", {}),
            (
                "post",
                "/api/v1/admin/notices/sync",
                {"json": {"mode": "incremental", "since_days": 2}},
            ),
            (
                "patch",
                f"/api/v1/admin/notices/{ids['active_notice']}",
                {"json": {"is_expired": True}},
            ),
            (
                "post",
                f"/api/v1/admin/notices/{ids['active_notice']}/parse-image",
                {},
            ),
            ("get", "/api/v1/admin/feedbacks", {}),
            (
                "patch",
                f"/api/v1/admin/feedbacks/{ids['feedback']}",
                {"json": {"admin_status": "reviewed"}},
            ),
            ("get", "/api/v1/admin/health-report", {}),
        ]
        for method, path, kwargs in requests:
            response = await getattr(client, method)(path, **kwargs)
            assert response.status_code == 403, (method, path, response.text)


@pytest.mark.asyncio
async def test_admin_full_endpoints_and_health_report(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_corpus(api_db)
    monkeypatch.setattr(admin_module, "bm25_index", FakeBM25())
    state = {"user": _user(1, "admin")}
    fake_clients = SimpleNamespace(embedding=FakeEmbeddingClient())

    async def fake_embed_missing(*_: Any, **__: Any) -> EmbeddingStats:
        return EmbeddingStats(
            policy_embedded=1,
            notice_embedded=1,
            embedded=2,
            failed=0,
            prompt_tokens=20,
            elapsed_seconds=0.01,
        )

    monkeypatch.setattr(admin_module, "embed_missing", fake_embed_missing)
    async with _api_client(
        api_db,
        state,
        llm_clients=fake_clients,
        refresh_service=FakeRefreshService(),
    ) as client:
        upload = await client.post(
            "/api/v1/admin/policies/upload",
            files={
                "file": (
                    "new-policy.txt",
                    "第一条 为规范管理，制定本规定。\n第二条 本办法自发布之日起施行。",
                    "text/plain",
                )
            },
            data={
                "metadata": json.dumps(
                    {
                        "title": "浙江财经大学测试管理办法",
                        "doc_number": "浙财大〔2026〕999号",
                        "issue_date": "2026-10-01",
                        "status": "effective",
                    },
                    ensure_ascii=False,
                )
            },
        )
        assert upload.status_code == 200, upload.text
        uploaded = upload.json()
        assert uploaded["created"] is True
        assert uploaded["chunk_count"] >= 1
        assert uploaded["embedded_chunks"] == uploaded["chunk_count"]
        new_doc_id = uploaded["document"]["id"]

        patch_policy = await client.patch(
            f"/api/v1/admin/policies/{new_doc_id}",
            json={"category": "测试分类", "status": "pending_review"},
        )
        assert patch_policy.status_code == 200
        assert patch_policy.json()["document"]["status"] == "pending_review"

        relation = await client.post(
            "/api/v1/admin/policy-relations",
            json={
                "new_doc_id": ids["new"],
                "old_doc_id": ids["old"],
                "relation_type": "repeals",
                "evidence_clause": "原办法同时废止。",
            },
        )
        assert relation.status_code == 200
        assert relation.json()["old_status"] == "repealed"

        rebuild = await client.post("/api/v1/admin/index/rebuild", json={"batch_size": 8})
        assert rebuild.status_code == 200, rebuild.text
        assert rebuild.json()["embedded_policy_chunks"] == 1

        refresh = await client.post(
            "/api/v1/admin/notices/refresh",
            json={"mode": "smoke"},
        )
        assert refresh.status_code == 200
        assert refresh.json()["notices_new"] == 1

        patch_notice = await client.patch(
            f"/api/v1/admin/notices/{ids['active_notice']}",
            json={"title": "更新后的校历", "content": "更新内容"},
        )
        assert patch_notice.status_code == 200
        assert patch_notice.json()["embedding_cleared"] is True

        feedbacks = await client.get("/api/v1/admin/feedbacks")
        assert feedbacks.status_code == 200
        assert feedbacks.json()["items"][0]["question"]
        updated_feedback = await client.patch(
            f"/api/v1/admin/feedbacks/{ids['feedback']}",
            json={"admin_status": "resolved", "admin_note": "已处理"},
        )
        assert updated_feedback.status_code == 200
        assert updated_feedback.json()["feedback"]["admin_status"] == "resolved"

        health = await client.get("/api/v1/admin/health-report")
        assert health.status_code == 200
        body = health.json()
        assert body["pending_review_documents"] >= 1
        assert body["missing_policy_embeddings"] >= 1
        assert body["bm25"]["status"] == "ready"
        assert isinstance(body["bm25_synced"], bool)

    async with api_db() as session:
        assert int(await session.scalar(select(func.count(QaRecord.id))) or 0) == 2
        assert int(await session.scalar(select(func.count(Feedback.id))) or 0) == 1


def _g3_planner_responses() -> list[str]:
    return [
        json.dumps(
            {
                "thought": "先检索历史政策",
                "action": "tool",
                "tool_name": "search_policy",
                "tool_args": {
                    "query": "勤工助学 2020 版",
                    "include_repealed": True,
                    "top_k": 3,
                },
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "证据已经足够",
                "action": "final",
                "tool_name": None,
                "tool_args": {},
            },
            ensure_ascii=False,
        ),
        "2020版已废止[1]。",
    ]


@pytest.mark.asyncio
async def test_public_readonly_endpoints_and_invalid_token(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    async with _api_client(api_db, {}, authenticate=False) as client:
        policies = await client.get("/api/v1/policies", params={"keyword": "奖学金"})
        assert policies.status_code == 200
        assert policies.json()["total"] >= 1
        detail = await client.get(f"/api/v1/policies/{ids['old']}")
        assert detail.status_code == 200
        assert detail.json()["relations"] == []
        blocked_comparison = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["old"], "new_doc_id": ids["new"]},
        )
        assert blocked_comparison.status_code == 404
        assert blocked_comparison.json()["code"] == "POLICY_NOT_FOUND"
        comparison = await client.get(
            "/api/v1/policies/compare",
            params={"old_doc_id": ids["old"], "new_doc_id": ids["active"]},
        )
        assert comparison.status_code == 200
        notices = await client.get("/api/v1/notices")
        assert notices.status_code == 200
        processes = await client.get("/api/v1/processes")
        assert processes.status_code == 200
        # 游客视角同样看不到待核验清单，种子中的不完整流程被过滤。
        assert processes.json() == []

        invalid_token = await client.get(
            "/api/v1/processes",
            headers={"Authorization": "Bearer not-a-real-token"},
        )
        assert invalid_token.status_code == 401
        assert invalid_token.json()["code"] == "INVALID_TOKEN"


@pytest.mark.asyncio
async def test_guest_qa_requires_authentication(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_corpus(api_db)
    service = QAService(
        deepseek=ScriptedDeepSeek(_g3_planner_responses()),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory([], [], []),
    )
    async with _api_client(
        api_db,
        {},
        qa_service=service,
        authenticate=False,
    ) as client:
        ask_response = await client.post(
            "/api/v1/qa/ask",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G2",
                "ablation": "A1",
                "student_type": "本科生",
            },
        )
        stream_response = await client.post(
            "/api/v1/qa/stream",
            json={"question": "勤工助学 2020 版还能用吗？", "mode": "G0"},
        )

    assert ask_response.status_code == 401
    assert ask_response.json()["code"] == "NOT_AUTHENTICATED"
    assert stream_response.status_code == 401
    assert stream_response.json()["code"] == "NOT_AUTHENTICATED"

    async with api_db() as session:
        assert int(await session.scalar(select(func.count(QaRecord.id))) or 0) == 2


@pytest.mark.asyncio
async def test_non_admin_defaults_to_auto_and_ablation_ignored(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    service = QAService(
        deepseek=ScriptedDeepSeek(["2020版已废止[1]。"]),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    state = {"user": _user(1)}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/ask",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G2",
                "ablation": "A1",
                "student_type": "本科生",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "G2"
    assert body["session_id"] is not None
    assert body["record_id"] is not None
    assert body["trace"]["requested_mode"] == "AUTO"
    assert body["trace"]["execution_mode"] == "G2"
    assert body["trace"]["routing"]["target_mode"] == "G2"
    assert body["trace"]["ablation"]["name"] is None


@pytest.mark.asyncio
async def test_admin_process_crud_and_source_links(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state) as client:
        created = await client.post(
            "/api/v1/admin/processes",
            json={
                "process_name": "转专业申请",
                "category": "学籍管理",
                "steps": ["提交申请"],
                "materials": "申请表",
                "location": "教务处",
                "deadline": "每学年春季",
                "basis_clauses": "第一条",
                "source_doc_ids": [ids["active"]],
                "source_notice_ids": [ids["active_notice"]],
            },
        )
        assert created.status_code == 200, created.text
        body = created.json()
        process_id = body["id"]
        assert body["steps"]["steps"] == ["提交申请"]
        assert body["source_docs"] == [{"id": ids["active"], "title": ACTIVE_TITLE}]
        assert body["source_notices"][0]["id"] == ids["active_notice"]

        duplicate = await client.post(
            "/api/v1/admin/processes",
            json={"process_name": "转专业申请"},
        )
        assert duplicate.status_code == 409

        patched = await client.patch(
            f"/api/v1/admin/processes/{process_id}",
            json={
                "category": "教学服务",
                "steps": ["线上申请", "线下确认"],
                "materials": "成绩单",
            },
        )
        assert patched.status_code == 200
        patched_body = patched.json()
        assert patched_body["category"] == "教学服务"
        assert patched_body["steps"]["steps"] == ["线上申请", "线下确认"]
        assert patched_body["steps"]["materials"] == "成绩单"
        assert patched_body["steps"]["location"] == "教务处"

        public = await client.get("/api/v1/processes")
        item = next(
            entry for entry in public.json() if entry["id"] == process_id
        )
        assert item["source_docs"] == [{"id": ids["active"], "title": ACTIVE_TITLE}]

        deleted = await client.delete(f"/api/v1/admin/processes/{process_id}")
        assert deleted.status_code == 204
        remaining = await client.get("/api/v1/processes")
        assert all(entry["id"] != process_id for entry in remaining.json())


@pytest.mark.asyncio
async def test_processes_pending_isolation_and_student_audience_crop(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_corpus(api_db)
    async with api_db() as session:
        ug_doc = PolicyDocument(
            title="浙江财经大学本科学生综合测评办法",
            source_portal="open",
            category="校内规定",
            applicable_student_types=["本科生"],
            status="effective",
            content_hash="proc_crop_ug",
        )
        grad_doc = PolicyDocument(
            title="浙江财经大学研究生荣誉称号评定办法",
            source_portal="open",
            category="研究生管理类",
            applicable_student_types=["研究生"],
            status="effective",
            content_hash="proc_crop_grad",
        )
        general_doc = PolicyDocument(
            title="浙江财经大学学生违纪处分规定",
            source_portal="open",
            category="学校规章",
            # 抽取默认可能只标本科生；标题无身份词时仍按通用制度保留。
            applicable_student_types=["本科生"],
            status="effective",
            content_hash="proc_crop_general",
        )
        ug_notice = NoticeSnapshot(
            title="关于开展本科生综合测评的通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/ug-notice",
            content="本科生通知",
            is_expired=False,
        )
        grad_notice = NoticeSnapshot(
            title="关于开展研究生荣誉称号评选的通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/grad-notice",
            content="研究生通知",
            is_expired=False,
        )
        general_notice = NoticeSnapshot(
            title="关于学生事项办理的通用通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/general-notice",
            content="通用通知",
            is_expired=False,
        )
        session.add_all(
            [ug_doc, grad_doc, general_doc, ug_notice, grad_notice, general_notice]
        )
        await session.flush()
        checklist = ProcessChecklist(
            process_name="综合测评与评优",
            category="学生工作",
            steps_json={
                "steps": [
                    "【本科生·综合测评】本科步骤：班级测评并公示",
                    "【研究生·综合测评】研究生步骤：提交成果材料",
                    "【通用】关注申诉与公示期限",
                ],
                "materials": "【本科生】本科材料；【研究生】研究生材料",
                "location": "【本科生】所在学院；【研究生】研究生院；【通用】行政楼",
                "deadline": "【本科生】每学年9月；【研究生】每年10月",
                "basis_clauses": (
                    "《浙江财经大学本科学生综合测评办法》第二条；"
                    "《浙江财经大学研究生荣誉称号评定办法》第二条；"
                    "《浙江财经大学学生违纪处分规定》第二条"
                ),
            },
            source_doc_ids=[ug_doc.id, grad_doc.id, general_doc.id],
            source_notice_ids=[ug_notice.id, grad_notice.id, general_notice.id],
        )
        session.add(checklist)
        await session.flush()
        checklist_id = checklist.id
        ug_doc_id, grad_doc_id, general_doc_id = ug_doc.id, grad_doc.id, general_doc.id
        ug_notice_id, grad_notice_id, general_notice_id = (
            ug_notice.id,
            grad_notice.id,
            general_notice.id,
        )
        await session.commit()

    state = {"user": _user(1)}
    async with _api_client(api_db, state) as client:
        ug_resp = await client.get("/api/v1/processes")
        assert ug_resp.status_code == 200
        ug_items = {item["id"]: item for item in ug_resp.json()}
        # 种子中的待核验清单（勤工助学申请）对学生隐藏。
        assert set(ug_items) == {checklist_id}
        ug_item = ug_items[checklist_id]
        ug_steps = ug_item["steps"]["steps"]
        assert any("本科步骤" in step for step in ug_steps)
        assert any("通用" in step for step in ug_steps)
        assert all("研究生" not in step for step in ug_steps)
        assert "本科材料" in ug_item["steps"]["materials"]
        assert "研究生材料" not in ug_item["steps"]["materials"]
        assert "所在学院" in ug_item["steps"]["location"]
        assert "行政楼" in ug_item["steps"]["location"]
        assert "研究生院" not in ug_item["steps"]["location"]
        assert "9月" in ug_item["steps"]["deadline"]
        assert "10月" not in ug_item["steps"]["deadline"]
        assert "本科学生综合测评办法" in ug_item["steps"]["basis_clauses"]
        assert "研究生荣誉称号评定办法" not in ug_item["steps"]["basis_clauses"]
        assert "学生违纪处分规定" in ug_item["steps"]["basis_clauses"]
        assert ug_item["source_doc_ids"] == [ug_doc_id, general_doc_id]
        assert [item["id"] for item in ug_item["source_docs"]] == [
            ug_doc_id,
            general_doc_id,
        ]
        assert ug_item["source_notice_ids"] == [ug_notice_id, general_notice_id]
        assert [item["id"] for item in ug_item["source_notices"]] == [
            ug_notice_id,
            general_notice_id,
        ]

        state["user"] = _user(1)
        state["user"].student_type = "研究生"
        grad_resp = await client.get("/api/v1/processes")
        assert grad_resp.status_code == 200
        grad_items = {item["id"]: item for item in grad_resp.json()}
        assert set(grad_items) == {checklist_id}
        grad_item = grad_items[checklist_id]
        grad_steps = grad_item["steps"]["steps"]
        assert any("研究生步骤" in step for step in grad_steps)
        assert any("通用" in step for step in grad_steps)
        assert all("本科" not in step for step in grad_steps)
        assert "研究生材料" in grad_item["steps"]["materials"]
        assert "本科材料" not in grad_item["steps"]["materials"]
        assert "研究生院" in grad_item["steps"]["location"]
        assert "行政楼" in grad_item["steps"]["location"]
        assert "所在学院" not in grad_item["steps"]["location"]
        assert "10月" in grad_item["steps"]["deadline"]
        assert "9月" not in grad_item["steps"]["deadline"]
        assert "研究生荣誉称号评定办法" in grad_item["steps"]["basis_clauses"]
        assert "本科学生综合测评办法" not in grad_item["steps"]["basis_clauses"]
        assert "学生违纪处分规定" in grad_item["steps"]["basis_clauses"]
        assert grad_item["source_doc_ids"] == [grad_doc_id, general_doc_id]
        assert [item["id"] for item in grad_item["source_docs"]] == [
            grad_doc_id,
            general_doc_id,
        ]
        assert grad_item["source_notice_ids"] == [grad_notice_id, general_notice_id]
        assert [item["id"] for item in grad_item["source_notices"]] == [
            grad_notice_id,
            general_notice_id,
        ]

        state["user"] = _user(1, "admin")
        admin_resp = await client.get("/api/v1/processes")
        assert admin_resp.status_code == 200
        admin_items = {item["id"]: item for item in admin_resp.json()}
        # 管理员可看到待核验清单，且完整清单保留双端内容与全部来源。
        assert "勤工助学申请" in {item["process_name"] for item in admin_resp.json()}
        admin_item = admin_items[checklist_id]
        assert any("本科步骤" in step for step in admin_item["steps"]["steps"])
        assert any("研究生步骤" in step for step in admin_item["steps"]["steps"])
        assert [item["id"] for item in admin_item["source_docs"]] == [
            ug_doc_id,
            grad_doc_id,
            general_doc_id,
        ]
        assert [item["id"] for item in admin_item["source_notices"]] == [
            ug_notice_id,
            grad_notice_id,
            general_notice_id,
        ]

    async with _api_client(api_db, {}, authenticate=False) as client:
        guest_resp = await client.get("/api/v1/processes")
        assert guest_resp.status_code == 200
        guest_items = {item["id"]: item for item in guest_resp.json()}
        # 未登录游客同样只看到完整清单，但不按学生身份裁剪。
        assert set(guest_items) == {checklist_id}
        guest_item = guest_items[checklist_id]
        assert any("本科步骤" in step for step in guest_item["steps"]["steps"])
        assert any("研究生步骤" in step for step in guest_item["steps"]["steps"])
        assert [item["id"] for item in guest_item["source_docs"]] == [
            ug_doc_id,
            grad_doc_id,
            general_doc_id,
        ]


@pytest.mark.asyncio
async def test_admin_delete_policy_cascades_and_rebuilds_bm25(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_corpus(api_db)
    fake_bm25 = FakeBM25()
    monkeypatch.setattr(admin_module, "bm25_index", fake_bm25)
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state) as client:
        response = await client.delete(f"/api/v1/admin/policies/{ids['old']}")
        assert response.status_code == 204
        detail = await client.get(f"/api/v1/policies/{ids['old']}")
        assert detail.status_code == 404

    async with api_db() as session:
        assert await session.get(PolicyDocument, ids["old"]) is None
        chunk_count = int(
            await session.scalar(
                select(func.count(PolicyChunk.id)).where(
                    PolicyChunk.document_id == ids["old"]
                )
            )
            or 0
        )
        assert chunk_count == 0
        relations = list(await session.scalars(select(PolicyRelation)))
        assert all(
            relation.new_doc_id != ids["old"]
            and relation.old_doc_id != ids["old"]
            for relation in relations
        )
    assert fake_bm25.rebuild_calls == 1


@pytest.mark.asyncio
async def test_upload_over_limit_is_rejected_before_full_read(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_corpus(api_db)
    monkeypatch.setattr(admin_module, "MAX_UPLOAD_BYTES", 8)
    fake_clients = SimpleNamespace(
        embedding=SimpleNamespace(is_configured=False),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(
        api_db,
        state,
        llm_clients=fake_clients,
    ) as client:
        response = await client.post(
            "/api/v1/admin/policies/upload",
            files={
                "file": (
                    "too-large.txt",
                    "第一条 这是一个明显超过限制的测试文件。",
                    "text/plain",
                )
            },
            data={"metadata": "{}"},
        )

    assert response.status_code == 413
    assert response.json()["code"] == "FILE_TOO_LARGE"
    async with api_db() as session:
        assert int(await session.scalar(select(func.count(PolicyDocument.id))) or 0) == 3


@pytest.mark.asyncio
async def test_upload_embedding_failure_is_reported_as_warning(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken_embed_document_chunks(*_: Any, **__: Any) -> EmbeddingStats:
        raise RuntimeError("embedding down")

    monkeypatch.setattr(
        admin_module,
        "embed_document_chunks",
        broken_embed_document_chunks,
    )
    monkeypatch.setattr(admin_module, "bm25_index", FakeBM25())
    fake_clients = SimpleNamespace(
        embedding=SimpleNamespace(is_configured=True),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(
        api_db,
        state,
        llm_clients=fake_clients,
    ) as client:
        response = await client.post(
            "/api/v1/admin/policies/upload",
            files={
                "file": (
                    "embedding-failure.txt",
                    "第一条 为规范管理，制定本规定。",
                    "text/plain",
                )
            },
            data={
                "metadata": json.dumps(
                    {
                        "title": "浙江财经大学自动向量化测试办法",
                        "doc_number": "浙财大〔2026〕998号",
                        "issue_date": "2026-10-01",
                        "status": "effective",
                    },
                    ensure_ascii=False,
                )
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["embedded_chunks"] == 0
    assert any("自动向量化失败" in warning for warning in body["warnings"])


class FakeEmbeddingClient:
    is_configured = True

    async def embed_texts(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
    ) -> EmbeddingOutcome:
        return EmbeddingOutcome(
            vectors=[[0.1, 0.2, 0.3, 0.4] for _ in texts],
            metadata=CallMetadata(
                provider="zhipu",
                model="fake-embedding",
                prompt_tokens=len(texts),
            ),
        )


@pytest.mark.asyncio
async def test_embed_document_chunks_only_targets_missing_chunks(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    async with api_db() as session:
        stats = await embed_document_chunks(
            session,
            client=FakeEmbeddingClient(),
            document_id=ids["active"],
        )
        assert stats.policy_candidates >= 1
        assert stats.policy_embedded == stats.policy_candidates
        assert stats.failed == 0
        chunks = list(
            await session.scalars(
                select(PolicyChunk).where(
                    PolicyChunk.document_id == ids["active"]
                )
            )
        )
        assert chunks
        assert all(chunk.embedding for chunk in chunks)

    async with api_db() as session:
        second = await embed_document_chunks(
            session,
            client=FakeEmbeddingClient(),
            document_id=ids["active"],
        )
        assert second.policy_candidates == 0
        assert second.policy_embedded == 0


@pytest.mark.asyncio
async def test_g3_ask_and_stream_end_to_end(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    client_calls: list[str] = []
    service = QAService(
        deepseek=ScriptedDeepSeek(_g3_planner_responses()),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_evidence, [], client_calls),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/ask",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G3",
                "student_type": "本科生",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "G3"
    assert body["trace"]["agent"]["step_count"] == 1
    assert body["trace"]["agent"]["final_ready"] is True
    assert body["citations"]

    stream_service = QAService(
        deepseek=ScriptedDeepSeek(_g3_planner_responses()),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_evidence, [], []),
    )
    async with _api_client(api_db, state, qa_service=stream_service) as client:
        stream_response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": "G3",
                "student_type": "本科生",
            },
        )
    assert stream_response.status_code == 200
    events = _parse_sse(stream_response.text)
    names = [event[0] for event in events]
    assert any(
        event_name == "trace" and data.get("stage") == "agent_step"
        for event_name, data in events
    )
    assert names.index("citations") < names.index("token")
    assert names[-1] == "done"
    assert events[-1][1]["mode"] == "G3"


class FailingStreamDeepSeek:
    is_configured = True
    model = "failing-stream"

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        raise RuntimeError("DeepSeek down")

    async def stream_chat(self, messages: list[dict[str, str]], **_: Any):
        raise RuntimeError("DeepSeek down")
        yield ChatStreamChunk()


@pytest.mark.asyncio
async def test_sse_deepseek_failure_streams_retrieval_fallback(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    policy_evidence = [_policy_evidence(ids["old"], chunk_id=3)]
    service = QAService(
        deepseek=FailingStreamDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_evidence, [], []),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学申请流程和材料是什么？",
                "mode": "G2",
                "student_type": "本科生",
            },
        )
    events = _parse_sse(response.text)
    names = [event[0] for event in events]
    token_text = "".join(
        data.get("delta", "") for name, data in events if name == "token"
    )
    assert "citations" in names
    assert names[-1] == "done"
    assert "当前生成模型暂时不可用" in token_text
    assert "勤工助学申请" in token_text
    assert events[-1][1]["degraded"] is True


@pytest.mark.parametrize("mode", ["G0", "G1"])
@pytest.mark.asyncio
async def test_sse_supports_g0_and_g1(
    api_db: async_sessionmaker[AsyncSession],
    mode: str,
) -> None:
    ids = await _seed_corpus(api_db)
    service = QAService(
        deepseek=StreamingDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(
            [_policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学 2020 版还能用吗？",
                "mode": mode,
                "student_type": "本科生",
            },
        )
    events = _parse_sse(response.text)
    names = [event[0] for event in events]
    assert response.status_code == 200
    assert "trace" in names
    assert "citations" in names
    assert "token" in names
    assert names[-1] == "done"
    assert events[-1][1]["mode"] == mode


@pytest.mark.asyncio
async def test_stream_invalid_session_returns_unified_error(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    service = QAService(
        deepseek=StreamingDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory([], [], []),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={"question": "测试", "mode": "G2", "session_id": 999},
        )
    assert response.status_code == 404
    assert response.json()["code"] == "SESSION_NOT_FOUND"


def test_openapi_contains_all_68_operations() -> None:
    spec = create_app().openapi()
    operations = {
        (method.upper(), path)
        for path, methods in spec["paths"].items()
        for method in methods
    }
    assert len(operations) == 74
    expected = {
        ("PATCH", "/api/v1/auth/me"),
        ("POST", "/api/v1/auth/change-password"),
        ("GET", "/api/v1/health/public-stats"),
        ("GET", "/api/v1/admin/users"),
        ("PATCH", "/api/v1/admin/users/{user_id}"),
        ("POST", "/api/v1/admin/users/{user_id}/reset-password"),
        ("PATCH", "/api/v1/admin/notices/sync-sources"),
        ("POST", "/api/v1/admin/notices/auth-session"),
        ("POST", "/api/v1/qa/ask"),
        ("POST", "/api/v1/qa/stream"),
        ("GET", "/api/v1/qa/records/{record_id}/stream"),
        ("POST", "/api/v1/qa/records/{record_id}/cancel"),
        ("GET", "/api/v1/qa/sessions"),
        ("GET", "/api/v1/qa/sessions/{session_id}"),
        ("DELETE", "/api/v1/qa/sessions/{session_id}"),
        ("POST", "/api/v1/feedback"),
        ("GET", "/api/v1/policies"),
        ("GET", "/api/v1/policies/meta"),
        ("GET", "/api/v1/policies/{doc_id}"),
        ("GET", "/api/v1/policies/compare"),
        ("GET", "/api/v1/notices"),
        ("GET", "/api/v1/processes"),
        ("POST", "/api/v1/admin/import/preview-url"),
        ("POST", "/api/v1/admin/import/preview-file"),
        ("POST", "/api/v1/admin/policies/upload"),
        ("POST", "/api/v1/admin/policies/rechunk"),
        ("POST", "/api/v1/admin/policies/{policy_id}/convert-to-notice"),
        ("PATCH", "/api/v1/admin/policies/{doc_id}"),
        ("DELETE", "/api/v1/admin/policies/{doc_id}"),
        ("POST", "/api/v1/admin/processes"),
        ("PATCH", "/api/v1/admin/processes/{process_id}"),
        ("DELETE", "/api/v1/admin/processes/{process_id}"),
        ("POST", "/api/v1/admin/policy-relations"),
        ("GET", "/api/v1/admin/policy-relations"),
        ("DELETE", "/api/v1/admin/policy-relations/{relation_id}"),
        ("POST", "/api/v1/admin/index/rebuild"),
        ("POST", "/api/v1/admin/notices"),
        ("POST", "/api/v1/admin/notices/refresh"),
        ("GET", "/api/v1/admin/notices/sync-status"),
        ("POST", "/api/v1/admin/notices/sync"),
        ("POST", "/api/v1/admin/notices/semester-rollover"),
        ("PATCH", "/api/v1/admin/notices/{notice_id}"),
        ("DELETE", "/api/v1/admin/notices/{notice_id}"),
        ("POST", "/api/v1/admin/notices/{notice_id}/parse-image"),
        ("POST", "/api/v1/admin/notices/{notice_id}/convert-to-policy"),
        ("GET", "/api/v1/admin/feedbacks"),
        ("PATCH", "/api/v1/admin/feedbacks/{id}"),
        ("GET", "/api/v1/admin/health-report"),
        ("GET", "/api/v1/assistance/scenarios"),
        ("GET", "/api/v1/assistance/scenarios/{rule_key}/schema"),
        ("POST", "/api/v1/assistance/preview"),
        ("POST", "/api/v1/assistance/evaluations"),
        ("GET", "/api/v1/assistance/evaluations"),
        ("GET", "/api/v1/assistance/evaluations/{evaluation_id}"),
        ("DELETE", "/api/v1/assistance/evaluations/{evaluation_id}"),
        ("POST", "/api/v1/me/tasks"),
        ("GET", "/api/v1/me/tasks"),
        ("GET", "/api/v1/me/tasks/{task_id}"),
        ("PATCH", "/api/v1/me/tasks/{task_id}"),
        ("PATCH", "/api/v1/me/tasks/{task_id}/items/{item_id}"),
        ("DELETE", "/api/v1/me/tasks/{task_id}"),
        ("GET", "/api/v1/admin/assistance/rules"),
        ("POST", "/api/v1/admin/assistance/rules"),
        ("PATCH", "/api/v1/admin/assistance/rules/{rule_id}"),
        ("POST", "/api/v1/admin/assistance/rules/{rule_id}/validate"),
        ("POST", "/api/v1/admin/assistance/rules/{rule_id}/publish"),
        ("POST", "/api/v1/admin/assistance/rules/{rule_id}/enable"),
        ("POST", "/api/v1/admin/assistance/rules/{rule_id}/archive"),
        ("DELETE", "/api/v1/admin/assistance/rules/{rule_id}"),
        ("POST", "/api/v1/admin/assistance/recheck-sources"),
    }
    assert expected <= operations


@pytest.mark.asyncio
async def test_tools_return_empty_status_on_zero_hits_and_skipped_when_disabled(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.prompts import PLANNER_SYSTEM_PROMPT

    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    state = AgentState(
        question="校园卡丢了怎么办",
        slots=QuerySlots(student_type="本科生", intent="process_query"),
    )

    class DisabledNoticesRetriever(FakeRetriever):
        async def retrieve_notices_only(self, *args: Any, **kwargs: Any) -> RetrievalBundle:
            return RetrievalBundle(trace={"status": "disabled_by_ablation"})

    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever([], [], []),
            version_resolver=VersionResolver(),
        )
        policy_res = await registry.execute(
            "search_policy",
            {"query": "校园卡补办"},
            state=state,
            context=context,
        )
        assert policy_res.ok is True
        assert policy_res.status == "empty"
        assert policy_res.summary == "未找到相关政策条款"
        assert state.observations[-1]["status"] == "empty"
        assert state.observations[-1]["ok"] is True

        notice_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "校园卡补办"},
            state=state,
            context=context,
        )
        assert notice_res.ok is True
        assert notice_res.status == "empty"
        assert notice_res.summary == "未找到相关通知"
        assert state.observations[-1]["status"] == "empty"

        disabled_ctx = ToolContext(
            db=session,
            retriever=DisabledNoticesRetriever([], [], []),
            version_resolver=VersionResolver(),
        )
        skipped_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "校园卡补办"},
            state=state,
            context=disabled_ctx,
        )
        assert skipped_res.ok is True
        assert skipped_res.status == "skipped"
        assert skipped_res.summary == "未启用通知检索"

        process_res = await registry.execute(
            "get_process_checklist",
            {"process_name": "校园卡补办"},
            state=state,
            context=context,
        )
        assert process_res.ok is True
        assert process_res.status == "empty"
        assert "未找到" in process_res.summary

        missing_doc_res = await registry.execute(
            "get_policy_clauses",
            {"doc_id": 999999, "clause_numbers": ["第一条"]},
            state=state,
            context=context,
        )
        assert missing_doc_res.ok is True
        assert missing_doc_res.status == "empty"

        missing_clause_res = await registry.execute(
            "get_policy_clauses",
            {"doc_id": ids["active"], "clause_numbers": ["第九十九条"]},
            state=state,
            context=context,
        )
        assert missing_clause_res.ok is True
        assert missing_clause_res.status == "empty"

        compare_empty_res = await registry.execute(
            "compare_policy_versions",
            {"topic_or_doc_number": "校园卡管理规定"},
            state=state,
            context=context,
        )
        assert compare_empty_res.ok is True
        assert compare_empty_res.status == "empty"

        with pytest.raises(ToolValidationError):
            await registry.execute(
                "compare_policy_versions",
                {
                    "topic_or_doc_number": "勤工助学",
                    "old_doc_id": ids["old"],
                    "new_doc_id": ids["old"],
                },
                state=state,
                context=context,
            )

    payload = json.loads(build_planner_messages(state, registry)[1]["content"])
    assert any(obs.get("status") == "empty" for obs in payload["tool_observations"])
    assert 'status="empty"' in PLANNER_SYSTEM_PROMPT
    assert 'status="skipped"' in PLANNER_SYSTEM_PROMPT
    assert "不得仅凭 policy_catalog" in PLANNER_SYSTEM_PROMPT
    assert "notice_type" in PLANNER_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_search_tools_distinguish_single_channel_degradation_from_total_failure(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_corpus(api_db)
    registry = build_default_registry()

    class TraceRetriever:
        def __init__(self, trace: dict[str, Any]) -> None:
            self.trace = trace

        async def retrieve_policy_only(self, *args: Any, **kwargs: Any) -> RetrievalBundle:
            return RetrievalBundle(trace=self.trace)

        async def retrieve_notices_only(self, *args: Any, **kwargs: Any) -> RetrievalBundle:
            return RetrievalBundle(trace=self.trace)

    degraded_trace = {
        "policy": {
            "vector_status": "error",
            "vector_error": "embedding timeout",
            "bm25_status": "ok",
        }
    }
    total_failure_trace = {
        "policy": {
            "vector_status": "error",
            "vector_error": "embedding down",
            "bm25_status": "error",
            "bm25_error": "bm25 down",
        }
    }
    notice_failure_trace = {
        "notices": {
            "vector_status": "unavailable",
            "bm25_status": "error",
            "bm25_error": "notice bm25 down",
        }
    }

    async with api_db() as session:
        # 1. 单通道降级且 0 命中 -> 仍为 normal empty
        degraded_state = AgentState(
            question="校园卡丢了怎么办",
            slots=QuerySlots(student_type="本科生"),
        )
        res = await registry.execute(
            "search_policy",
            {"query": "校园卡"},
            state=degraded_state,
            context=ToolContext(
                db=session,
                retriever=TraceRetriever(degraded_trace),
                version_resolver=VersionResolver(),
            ),
        )
        assert res.ok is True
        assert res.status == "empty"

        # 2. 政策与通知全通道故障 -> status=error，且保留错误详情
        fail_state = AgentState(
            question="校园卡丢了怎么办",
            slots=QuerySlots(student_type="本科生"),
        )
        fail_ctx = ToolContext(
            db=session,
            retriever=TraceRetriever(total_failure_trace),
            version_resolver=VersionResolver(),
        )
        fail_res = await registry.execute(
            "search_policy",
            {"query": "校园卡"},
            state=fail_state,
            context=fail_ctx,
        )
        assert fail_res.ok is False
        assert fail_res.status == "error"
        assert fail_res.summary.startswith("检索异常：")
        assert fail_state.observations[-1]["error"]

        notice_fail_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "校园卡"},
            state=fail_state,
            context=ToolContext(
                db=session,
                retriever=TraceRetriever(notice_failure_trace),
                version_resolver=VersionResolver(),
            ),
        )
        assert notice_fail_res.ok is False
        assert notice_fail_res.status == "error"
        assert notice_fail_res.summary.startswith("检索异常：")

        # 3. 未恢复检索错误后 final -> 仍触发 fallback_to_g2
        unresolved_run = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "查政策",
                            "action": "tool",
                            "tool_name": "search_policy",
                            "tool_args": {"query": "校园卡"},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "thought": "结束",
                            "action": "final",
                            "tool_name": None,
                            "tool_args": {},
                        },
                        ensure_ascii=False,
                    ),
                ]
            ),
            registry=registry,
        ).run(
            AgentState(
                question="校园卡丢了怎么办",
                slots=QuerySlots(student_type="本科生"),
            ),
            context=fail_ctx,
        )
        assert unresolved_run.fallback_to_g2 is True
        assert unresolved_run.fallback_reason == "未收集到可用于回答的依据"

        # 4. 连续两次全通道检索错误 -> fallback_reason="检索调用异常"
        double_fail_run = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "重试",
                            "action": "tool",
                            "tool_name": "search_policy",
                            "tool_args": {"query": "校园卡"},
                        },
                        ensure_ascii=False,
                    )
                    for _ in range(2)
                ]
            ),
            registry=registry,
        ).run(
            AgentState(
                question="校园卡丢了怎么办",
                slots=QuerySlots(student_type="本科生"),
            ),
            context=fail_ctx,
        )
        assert double_fail_run.fallback_to_g2 is True
        assert double_fail_run.fallback_reason == "检索调用异常"

        # 5. 连续两次 ToolExecutionError -> fallback_reason="检索调用异常"
        repeat_clarify = json.dumps(
            {
                "thought": "重复追问",
                "action": "tool",
                "tool_name": "ask_clarification",
                "tool_args": {
                    "missing_slot": "grade",
                    "question_to_user": "请选择年级",
                    "options": ["2024级"],
                },
            },
            ensure_ascii=False,
        )
        exec_err_run = await PlannerExecutor(
            deepseek=ScriptedDeepSeek([repeat_clarify, repeat_clarify]),
            registry=registry,
        ).run(
            AgentState(
                question="我能申请吗？",
                slots=QuerySlots(student_type="本科生"),
                clarification_asked=True,
            ),
            context=ToolContext(
                db=session,
                retriever=FakeRetriever([], [], []),
                version_resolver=VersionResolver(),
            ),
        )
        assert exec_err_run.fallback_to_g2 is True
        assert exec_err_run.fallback_reason == "检索调用异常"


@pytest.mark.asyncio
async def test_out_of_scope_g3_clean_empty_skips_fallback_and_matches_sse_history(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_corpus(api_db)
    calls: list[str] = []
    responses = [
        json.dumps(
            {
                "thought": "广域检索政策",
                "action": "tool",
                "tool_name": "search_policy",
                "tool_args": {"query": "校园卡遗失补办"},
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "广域检索通知指南校历",
                "action": "tool",
                "tool_name": "search_notices_and_calendar",
                "tool_args": {"query": "校园卡遗失补办"},
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "库内无相关依据，结束规划",
                "action": "final",
                "tool_name": None,
                "tool_args": {},
            },
            ensure_ascii=False,
        ),
    ]
    service = QAService(
        deepseek=ScriptedDeepSeek(responses),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory([], [], calls),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        stream_resp = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "校园卡丢了怎么办",
                "mode": "G3",
                "student_type": "本科生",
            },
        )
        assert stream_resp.status_code == 200
        events = _parse_sse(stream_resp.text)
        trace_events = [data for name, data in events if name == "trace"]
        done = events[-1][1]

        assert done["mode"] == "G3"
        assert done["is_abstained"] is True
        assert done["citations"] == []
        assert done["warnings"] == []
        assert "retrieve" not in calls
        assert not any(
            ev.get("stage") == "fallback_to_g2" or ev.get("phase") == "fallback"
            for ev in trace_events
        )
        tool_events = [ev for ev in trace_events if ev.get("phase") == "tool"]
        assert [ev["status"] for ev in tool_events] == ["empty", "empty"]
        planner_events = [ev for ev in trace_events if ev.get("phase") == "planner"]
        assert planner_events[-1]["status"] == "ok"
        assert planner_events[-1]["summary"] == "已完成检索，未找到相关依据"

        history_resp = await client.get(f"/api/v1/qa/sessions/{done['session_id']}")
        assert history_resp.status_code == 200
        record_trace = history_resp.json()["records"][-1]["trace"]
        assert record_trace["fallback_to_g2"] is False
        history_steps = record_trace["steps"]
        assert len(history_steps) == len(trace_events)
        for live_ev, persisted in zip(trace_events, history_steps, strict=True):
            assert persisted["stage"] == live_ev["stage"]
            assert persisted["title"] == live_ev["title"]
            assert persisted["status"] == live_ev["status"]
            assert persisted["summary"] == live_ev["summary"]


@pytest.mark.asyncio
async def test_g3_max_steps_and_fallback_boundaries_on_zero_hits(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    async with api_db() as session:
        empty_ctx = ToolContext(
            db=session,
            retriever=FakeRetriever([], [], []),
            version_resolver=VersionResolver(),
        )

        # 1. 跑满 4 步且覆盖广域政策 + 通知双通道无错误 -> 不回退 G2
        dual_channel_steps = [
            json.dumps(
                {
                    "thought": "查政策",
                    "action": "tool",
                    "tool_name": "search_policy",
                    "tool_args": {"query": "校园卡"},
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "thought": "查通知",
                    "action": "tool",
                    "tool_name": "search_notices_and_calendar",
                    "tool_args": {"query": "校园卡"},
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "thought": "再查清单",
                    "action": "tool",
                    "tool_name": "get_process_checklist",
                    "tool_args": {"process_name": "校园卡"},
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "thought": "再查通知",
                    "action": "tool",
                    "tool_name": "search_notices_and_calendar",
                    "tool_args": {"query": "一卡通补办"},
                },
                ensure_ascii=False,
            ),
        ]
        dual_res = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(dual_channel_steps),
            registry=registry,
            max_steps=4,
        ).run(
            AgentState(question="校园卡丢了怎么办", slots=QuerySlots(student_type="本科生")),
            context=empty_ctx,
        )
        assert dual_res.fallback_to_g2 is False
        assert dual_res.state.final_ready is True
        assert dual_res.state.trace_steps[-1].summary == "已完成多轮检索，未找到相关依据"

        # 2. 仅传窄 doc_id 检索 0 命中后 final -> 仍触发 G2 兜底
        narrow_res = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "只查单份文档",
                            "action": "tool",
                            "tool_name": "search_policy",
                            "tool_args": {"query": "校园卡", "doc_id": ids["active"]},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "thought": "结束",
                            "action": "final",
                            "tool_name": None,
                            "tool_args": {},
                        },
                        ensure_ascii=False,
                    ),
                ]
            ),
            registry=registry,
            max_steps=4,
        ).run(
            AgentState(question="校园卡丢了怎么办", slots=QuerySlots(student_type="本科生")),
            context=empty_ctx,
        )
        assert narrow_res.fallback_to_g2 is True
        assert narrow_res.fallback_reason == "未收集到可用于回答的依据"

        # 3. 仅查流程清单未命中后 final -> 仍触发 G2 兜底
        checklist_only_res = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "只查流程清单",
                            "action": "tool",
                            "tool_name": "get_process_checklist",
                            "tool_args": {"process_name": "校园卡补办"},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "thought": "结束",
                            "action": "final",
                            "tool_name": None,
                            "tool_args": {},
                        },
                        ensure_ascii=False,
                    ),
                ]
            ),
            registry=registry,
            max_steps=4,
        ).run(
            AgentState(question="校园卡丢了怎么办", slots=QuerySlots(student_type="本科生")),
            context=empty_ctx,
        )
        assert checklist_only_res.fallback_to_g2 is True
        assert checklist_only_res.fallback_reason == "未收集到可用于回答的依据"


def _g3_tool_response(tool_name: str, tool_args: dict[str, Any]) -> str:
    return json.dumps(
        {
            "thought": f"调用 {tool_name}",
            "action": "tool",
            "tool_name": tool_name,
            "tool_args": tool_args,
        },
        ensure_ascii=False,
    )


def _g3_final_response() -> str:
    return json.dumps(
        {
            "thought": "结束规划",
            "action": "final",
            "tool_name": None,
            "tool_args": {},
        },
        ensure_ascii=False,
    )


@pytest.mark.asyncio
async def test_g3_no_evidence_final_requires_wide_policy_and_notice_searches(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_corpus(api_db)
    registry = build_default_registry()
    question = "校园卡丢了怎么办"
    slots = QuerySlots(student_type="本科生")

    async with api_db() as session:
        empty_ctx = ToolContext(
            db=session,
            retriever=FakeRetriever([], [], []),
            version_resolver=VersionResolver(),
        )

        # 仅通知广域 0 命中就 final -> 政策广域检索未完成，仍触发兜底
        notice_only = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response(
                        "search_notices_and_calendar",
                        {"query": "校园卡补办"},
                    ),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=empty_ctx)
        assert notice_only.fallback_to_g2 is True
        assert notice_only.fallback_reason == "未收集到可用于回答的依据"

        # 仅政策广域 0 命中就 final -> 通知广域检索未完成，仍触发兜底
        policy_only = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡补办"}),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=empty_ctx)
        assert policy_only.fallback_to_g2 is True
        assert policy_only.fallback_reason == "未收集到可用于回答的依据"

        # 通知仅按单一 notice_type 窄检索 0 命中，不算广域清空 -> 仍触发兜底
        narrow_notice = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡补办"}),
                    _g3_tool_response(
                        "search_notices_and_calendar",
                        {"query": "校园卡补办", "notice_type": "notice"},
                    ),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=empty_ctx)
        assert narrow_notice.fallback_to_g2 is True
        assert narrow_notice.fallback_reason == "未收集到可用于回答的依据"

        # 政策 + 通知双路广域均 0 命中 -> 正常收敛，不回退 G2
        broad_both = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡补办"}),
                    _g3_tool_response(
                        "search_notices_and_calendar",
                        {"query": "校园卡补办"},
                    ),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=empty_ctx)
        assert broad_both.fallback_to_g2 is False
        assert broad_both.state.final_ready is True
        assert broad_both.state.trace_steps[-1].summary == "已完成检索，未找到相关依据"


@pytest.mark.asyncio
async def test_g3_disable_notices_ablation_boundary(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    question = "校园卡丢了怎么办"

    class DisabledNoticesRetriever(FakeRetriever):
        async def retrieve_notices_only(
            self, *args: Any, **kwargs: Any
        ) -> RetrievalBundle:
            return RetrievalBundle(trace={"status": "disabled_by_ablation"})

    async with api_db() as session:
        disabled_ctx = ToolContext(
            db=session,
            retriever=FakeRetriever([], [], []),
            version_resolver=VersionResolver(),
            disable_notices=True,
        )

        # A1 消融：通知检索被禁用且 Planner 未调用通知工具，政策广域 0 命中后正常收敛
        converged = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡补办"}),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(
            AgentState(question=question, slots=QuerySlots(student_type="本科生")),
            context=disabled_ctx,
        )
        assert converged.fallback_to_g2 is False
        assert converged.state.final_ready is True
        assert converged.state.trace_steps[-1].summary == "已完成检索，未找到相关依据"
        assert not any(
            step.tool_name == "search_notices_and_calendar"
            for step in converged.state.trace_steps
        )

        # 通知禁用不放宽政策广域要求：仅按 doc_id 窄检索 0 命中仍触发兜底
        narrow_policy = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response(
                        "search_policy",
                        {"query": "校园卡", "doc_id": ids["active"]},
                    ),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(
            AgentState(question=question, slots=QuerySlots(student_type="本科生")),
            context=disabled_ctx,
        )
        assert narrow_policy.fallback_to_g2 is True
        assert narrow_policy.fallback_reason == "未收集到可用于回答的依据"

        # 跑满最大步数边界：通知禁用时政策广域 0 命中也可收敛
        max_steps_result = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡"})
                    for _ in range(4)
                ]
            ),
            registry=registry,
            max_steps=4,
        ).run(
            AgentState(
                question=question,
                slots=QuerySlots(student_type="本科生"),
                max_steps=4,
            ),
            context=disabled_ctx,
        )
        assert max_steps_result.fallback_to_g2 is False
        assert (
            max_steps_result.state.trace_steps[-1].summary
            == "已完成多轮检索，未找到相关依据"
        )

        # 未显式设置 disable_notices，但工具返回 skipped（通知被禁用）同样满足通知路
        skipped_ctx = ToolContext(
            db=session,
            retriever=DisabledNoticesRetriever([], [], []),
            version_resolver=VersionResolver(),
        )
        skipped_result = await PlannerExecutor(
            deepseek=ScriptedDeepSeek(
                [
                    _g3_tool_response("search_policy", {"query": "校园卡补办"}),
                    _g3_tool_response(
                        "search_notices_and_calendar",
                        {"query": "校园卡补办", "notice_type": "notice"},
                    ),
                    _g3_final_response(),
                ]
            ),
            registry=registry,
        ).run(
            AgentState(question=question, slots=QuerySlots(student_type="本科生")),
            context=skipped_ctx,
        )
        assert skipped_result.fallback_to_g2 is False
        assert skipped_result.state.trace_steps[-1].summary == "已完成检索，未找到相关依据"


def test_retrieval_failure_detail_extracts_flat_trace_errors() -> None:
    flat_failure = {
        "bm25_status": "error",
        "bm25_error": "bm25 flat down",
        "vector_status": "error",
        "vector_error": "embedding flat down",
    }
    assert retrieval_failure_detail(flat_failure) == (
        "bm25 flat down；embedding flat down"
    )

    flat_degraded = {
        "bm25_status": "ok",
        "vector_status": "error",
        "vector_error": "embedding timeout",
    }
    assert retrieval_failure_detail(flat_degraded) == "检索服务暂时不可用"

    flat_error_only = {
        "query_embedding": {
            "status": "error",
            "error": "query embedding failed",
        },
        "bm25_status": "error",
        "bm25_error": "bm25 flat down",
    }
    assert retrieval_failure_detail(flat_error_only) == (
        "query embedding failed；bm25 flat down"
    )


@pytest.mark.asyncio
async def test_search_policy_reserves_quota_for_followup_tools(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.state import MAX_EVIDENCE_ITEMS, SEARCH_POLICY_MAX_ITEMS_PER_CALL

    ids = await _seed_corpus(api_db)
    registry = build_default_registry()
    # 构造 16 条检索结果，其中末尾 2 条相关性最高，验证按相关性挑选而非盲切前 12 条。
    search_items = [
        Evidence(
            index=idx + 1,
            source_type="正式政策",
            content=f"第{idx + 1}条 课程考核管理条款内容。",
            doc_title=ACTIVE_TITLE,
            clause_number=f"第{idx + 1}条",
            status="effective",
            doc_id=ids["active"],
            chunk_id=1000 + idx,
            score=(
                0.99
                if idx == 15
                else 0.95
                if idx == 14
                else round(0.50 - idx * 0.01, 2)
            ),
        )
        for idx in range(16)
    ]
    notice_items = [
        Evidence(
            index=1,
            source_type="时效通知",
            content="2026年课程缓考办理通知。",
            doc_title="缓考办理通知",
            status="active",
            notice_id=ids["active_notice"],
            notice_chunk_id=501,
        ),
        Evidence(
            index=2,
            source_type="校历",
            content="2026-2027学年考试周安排。",
            doc_title="2026-2027学年校历",
            status="active",
            notice_id=ids["expired_notice"],
            notice_chunk_id=502,
        ),
    ]
    state = AgentState(
        question="课程考核与缓考怎么办理？",
        slots=QuerySlots(student_type="本科生"),
    )
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=FakeRetriever(search_items, notice_items, []),
            version_resolver=VersionResolver(),
        )
        search_res = await registry.execute(
            "search_policy",
            {"query": "课程考核管理", "top_k": 16},
            state=state,
            context=context,
        )
        assert search_res.ok is True
        search_obs = state.observations[-1]
        assert search_obs["evidence_count"] == 16
        assert search_obs["added_evidence_count"] == SEARCH_POLICY_MAX_ITEMS_PER_CALL
        assert search_obs["dropped_evidence_count"] == 4
        assert search_obs["evidence_truncated"] is True
        assert search_obs["truncation_reason"] == "search_quota_reserved"
        assert search_obs["evidence_pool_count"] == SEARCH_POLICY_MAX_ITEMS_PER_CALL
        assert search_obs["evidence_pool_full"] is False
        retained_chunk_ids = {item.chunk_id for item in state.evidence_pool}
        assert {1014, 1015} <= retained_chunk_ids

        clauses_res = await registry.execute(
            "get_policy_clauses",
            {"doc_id": ids["old"], "clause_numbers": ["第七条"], "context_window": 1},
            state=state,
            context=context,
        )
        assert clauses_res.ok is True
        clause_obs = state.observations[-1]
        assert clause_obs["added_evidence_count"] == len(clauses_res.evidence)
        assert clause_obs["added_evidence_count"] > 0
        assert clause_obs["dropped_evidence_count"] == 0
        assert clause_obs["evidence_truncated"] is False
        assert any(
            item.doc_id == ids["old"] and item.clause_number == "第七条"
            for item in state.evidence_pool
        )

        notice_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "缓考通知", "top_k": 2},
            state=state,
            context=context,
        )
        assert notice_res.ok is True
        notice_obs = state.observations[-1]
        assert notice_obs["added_evidence_count"] == 2
        assert notice_obs["dropped_evidence_count"] == 0
        assert {501, 502} <= {item.notice_chunk_id for item in state.evidence_pool}
        assert len(state.evidence_pool) <= MAX_EVIDENCE_ITEMS
        assert [item.index for item in state.evidence_pool] == list(
            range(1, len(state.evidence_pool) + 1)
        )


@pytest.mark.asyncio
async def test_followup_tools_evict_low_priority_search_evidence_when_pool_or_budget_full(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.state import (
        DEFAULT_TOKEN_BUDGET,
        EVIDENCE_PRIORITY_BROAD,
        EVIDENCE_PRIORITY_EXACT,
        MAX_EVIDENCE_ITEMS,
    )
    from app.services.ingestion.chunker import estimate_token_count

    ids = await _seed_corpus(api_db)
    registry = build_default_registry()

    async with api_db() as session:
        # 1. 容量打满（16 条广域检索结果）-> get_policy_clauses 与通知检索均可按低分替换入池。
        full_state = AgentState(
            question="勤工助学岗位与通知",
            slots=QuerySlots(student_type="本科生"),
        )
        broad_items = [
            Evidence(
                index=0,
                source_type="正式政策",
                content=f"广域条款 {idx}。",
                doc_title=ACTIVE_TITLE,
                clause_number=f"第{idx + 1}条",
                doc_id=ids["active"],
                chunk_id=2000 + idx,
                score=round(1.0 - idx * 0.05, 2),
            )
            for idx in range(MAX_EVIDENCE_ITEMS)
        ]
        assert (
            full_state.add_evidence(
                broad_items,
                priority=EVIDENCE_PRIORITY_BROAD,
                source_tool="search_policy",
            )
            == MAX_EVIDENCE_ITEMS
        )
        notice_item = _notice_evidence(ids["active_notice"])
        notice_item.notice_chunk_id = 601
        context = ToolContext(
            db=session,
            retriever=FakeRetriever([], [notice_item], []),
            version_resolver=VersionResolver(),
        )
        clause_res = await registry.execute(
            "get_policy_clauses",
            {"doc_id": ids["old"], "clause_numbers": ["第七条"], "context_window": 0},
            state=full_state,
            context=context,
        )
        assert clause_res.ok is True
        clause_obs = full_state.observations[-1]
        assert clause_obs["added_evidence_count"] == 1
        assert clause_obs["replaced_evidence_count"] == 1
        assert clause_obs["dropped_evidence_count"] == 0
        assert len(full_state.evidence_pool) == MAX_EVIDENCE_ITEMS
        assert 2015 not in {item.chunk_id for item in full_state.evidence_pool}
        assert any(
            item.doc_id == ids["old"] and item.clause_number == "第七条"
            for item in full_state.evidence_pool
        )

        notice_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "勤工助学通知", "top_k": 1},
            state=full_state,
            context=context,
        )
        assert notice_res.ok is True
        notice_obs = full_state.observations[-1]
        assert notice_obs["added_evidence_count"] == 1
        assert notice_obs["replaced_evidence_count"] == 1
        assert 2014 not in {item.chunk_id for item in full_state.evidence_pool}
        assert 601 in {item.notice_chunk_id for item in full_state.evidence_pool}
        assert [item.index for item in full_state.evidence_pool] == list(
            range(1, len(full_state.evidence_pool) + 1)
        )
        expected_remaining = DEFAULT_TOKEN_BUDGET - sum(
            estimate_token_count(item.content) for item in full_state.evidence_pool
        )
        assert full_state.token_budget_remaining == max(0, expected_remaining)

        # 2. Token 预算吃紧 -> compare_policy_versions 替换低优先级广域证据并精确回补预算。
        tight_state = AgentState(
            question="勤工助学版本对比",
            slots=QuerySlots(student_type="本科生"),
        )
        heavy_broad = [
            Evidence(
                index=0,
                source_type="正式政策",
                content="政" * 1500,
                doc_title=ACTIVE_TITLE,
                doc_id=ids["active"],
                chunk_id=3000 + idx,
                score=round(0.9 - idx * 0.2, 2),
            )
            for idx in range(4)
        ]
        tight_state.add_evidence(
            heavy_broad,
            priority=EVIDENCE_PRIORITY_BROAD,
            source_tool="search_policy",
        )
        assert tight_state.token_budget_remaining < 200
        diff_res = await registry.execute(
            "compare_policy_versions",
            {"topic_or_doc_number": "浙财大学〔2020〕6号 勤工助学管理办法"},
            state=tight_state,
            context=context,
        )
        assert diff_res.ok is True
        diff_obs = tight_state.observations[-1]
        assert diff_obs["added_evidence_count"] > 0
        assert diff_obs["replaced_evidence_count"] > 0
        assert tight_state.token_budget_remaining == max(
            0,
            DEFAULT_TOKEN_BUDGET
            - sum(estimate_token_count(item.content) for item in tight_state.evidence_pool),
        )

        # 3. 池内全为高优先级精读证据 -> 原子保护不误删现有证据，并报告 pool_capacity。
        locked_state = AgentState(
            question="已满精读池",
            slots=QuerySlots(student_type="本科生"),
        )
        exact_items = [
            Evidence(
                index=0,
                source_type="正式政策",
                content=f"精读条款 {idx}。",
                doc_title=ACTIVE_TITLE,
                doc_id=ids["active"],
                chunk_id=4000 + idx,
                score=0.9,
            )
            for idx in range(MAX_EVIDENCE_ITEMS)
        ]
        locked_state.add_evidence(
            exact_items,
            priority=EVIDENCE_PRIORITY_EXACT,
            source_tool="get_policy_clauses",
            exact_read=True,
        )
        locked_before = [item.chunk_id for item in locked_state.evidence_pool]
        await registry.execute(
            "get_policy_clauses",
            {"doc_id": ids["old"], "clause_numbers": ["第七条"], "context_window": 0},
            state=locked_state,
            context=context,
        )
        locked_obs = locked_state.observations[-1]
        assert locked_obs["added_evidence_count"] == 0
        assert locked_obs["replaced_evidence_count"] == 0
        assert locked_obs["dropped_evidence_count"] == 1
        assert locked_obs["evidence_truncated"] is True
        assert locked_obs["truncation_reason"] == "pool_capacity"
        assert locked_obs["evidence_pool_full"] is True
        assert [item.chunk_id for item in locked_state.evidence_pool] == locked_before

        # 4. 单条新证据超过总 Token 预算 -> 原子保护不误删现有广域证据，报告 token_budget。
        oversized_state = AgentState(
            question="超大单条款",
            slots=QuerySlots(student_type="本科生"),
        )
        small_broad = [
            Evidence(
                index=0,
                source_type="正式政策",
                content="短条款内容。",
                doc_title=ACTIVE_TITLE,
                doc_id=ids["active"],
                chunk_id=5000 + idx,
                score=0.5,
            )
            for idx in range(2)
        ]
        oversized_state.add_evidence(
            small_broad,
            priority=EVIDENCE_PRIORITY_BROAD,
            source_tool="search_policy",
        )
        before_ids = [item.chunk_id for item in oversized_state.evidence_pool]
        huge_doc = PolicyDocument(
            title="浙江财经大学超长条款测试办法",
            source_portal="open",
            category="本科生管理类",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="f" * 64,
        )
        session.add(huge_doc)
        await session.flush()
        session.add(
            PolicyChunk(
                document_id=huge_doc.id,
                clause_number="第一条",
                section_title="第一章 总则",
                content="长" * 8000,
                chunk_index=0,
                metadata_json={},
            )
        )
        await session.commit()
        await registry.execute(
            "get_policy_clauses",
            {"doc_id": huge_doc.id, "clause_numbers": ["第一条"], "context_window": 0},
            state=oversized_state,
            context=context,
        )
        oversized_obs = oversized_state.observations[-1]
        assert oversized_obs["added_evidence_count"] == 0
        assert oversized_obs["replaced_evidence_count"] == 0
        assert oversized_obs["dropped_evidence_count"] == 1
        assert oversized_obs["evidence_truncated"] is True
        assert oversized_obs["truncation_reason"] == "token_budget"
        assert [item.chunk_id for item in oversized_state.evidence_pool] == before_ids


def test_compact_tool_data_preserves_get_policy_clauses_metadata() -> None:
    from app.services.agent.tools import _compact_tool_data

    requested_items = [
        {
            "doc_id": 10,
            "clause_number": f"第{idx + 1}条",
            "section_title": f"第{(idx // 3) + 1}章 章节标题" * 10,
            "content_length": 300 + idx,
            "excerpt": f"条款{idx + 1}：" + ("正文" * 150),
        }
        for idx in range(10)
    ]
    context_items = [
        {"clause_number": f"第{(idx % 18) + 1}条", "excerpt": "上下文"}
        for idx in range(22)
    ]
    compact = _compact_tool_data(
        {
            "document": {"id": 10, "title": "测试办法", "status": "effective"},
            "requested_clause_numbers": [f"第{idx + 1}条" for idx in range(25)],
            "requested": requested_items,
            "context": context_items,
        }
    )
    assert len(compact["requested_clause_numbers"]) == 20
    assert len(compact["requested"]) == 8
    assert compact["requested_total"] == 10
    first = compact["requested"][0]
    assert first["doc_id"] == 10
    assert first["clause_number"] == "第1条"
    assert len(first["section_title"]) <= 80
    assert first["content_length"] == 300
    assert len(first["excerpt"]) <= 200
    assert len(compact["context_clause_numbers"]) == 16
    assert len(set(compact["context_clause_numbers"])) == 16

    empty_compact = _compact_tool_data(
        {
            "document": {"id": 10, "title": "测试办法", "status": "effective"},
            "clause_numbers": ["第九十九条"],
        }
    )
    assert empty_compact["clause_numbers"] == ["第九十九条"]


@pytest.mark.asyncio
async def test_long_clause_dedup_and_planner_payload_signals(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.prompts import PLANNER_SYSTEM_PROMPT
    from app.services.agent.state import MAX_EVIDENCE_ITEMS

    long_content = "第十条 " + ("课程考核缓考与补考申请条件应当符合本办法规定。" * 12)
    assert len(long_content) > 180

    async with api_db() as session:
        doc = PolicyDocument(
            title="浙江财经大学本科生课程考核管理办法",
            doc_number="浙财大〔2025〕88号",
            source_portal="open",
            category="本科生管理类",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="e" * 64,
        )
        session.add(doc)
        await session.flush()
        chunk = PolicyChunk(
            document_id=doc.id,
            clause_number="第十条",
            section_title="第三章 缓考与补考",
            content=long_content,
            chunk_index=0,
            metadata_json={},
        )
        session.add(chunk)
        await session.commit()

        search_hit = Evidence(
            index=1,
            source_type="正式政策",
            content=long_content,
            doc_title=doc.title,
            doc_number=doc.doc_number,
            clause_number="第十条",
            section_title="第三章 缓考与补考",
            status="effective",
            doc_id=doc.id,
            chunk_id=chunk.id,
            score=0.92,
        )
        registry = build_default_registry()
        state = AgentState(
            question="期末生病怎么申请缓考？",
            slots=QuerySlots(student_type="本科生"),
        )
        context = ToolContext(
            db=session,
            retriever=FakeRetriever([search_hit], [], []),
            version_resolver=VersionResolver(),
        )
        await registry.execute(
            "search_policy",
            {"query": "缓考申请条件"},
            state=state,
            context=context,
        )
        before_payload = json.loads(build_planner_messages(state, registry)[1]["content"])
        before_entry = before_payload["evidence_summary"][0]
        assert before_entry["source"] == "search_policy"
        assert before_entry["content_length"] == len(long_content)
        assert before_entry["excerpt_truncated"] is True
        assert "exact_read" not in before_entry

        await registry.execute(
            "get_policy_clauses",
            {"doc_id": doc.id, "clause_numbers": ["第十条"], "context_window": 0},
            state=state,
            context=context,
        )
        obs = state.observations[-1]
        assert obs["added_evidence_count"] == 0
        assert obs["already_in_pool_count"] == 1
        assert obs["dropped_evidence_count"] == 0
        assert obs["evidence_truncated"] is False
        assert obs["truncation_reason"] is None
        assert obs["evidence_pool_count"] == 1
        assert obs["evidence_pool_full"] is False
        assert obs["data"]["requested_clause_numbers"] == ["第十条"]
        assert obs["data"]["requested"][0]["clause_number"] == "第十条"
        assert obs["data"]["context_clause_numbers"] == ["第十条"]

        after_payload = json.loads(build_planner_messages(state, registry)[1]["content"])
        assert after_payload["evidence_pool_count"] == 1
        assert after_payload["max_evidence_items"] == MAX_EVIDENCE_ITEMS
        assert after_payload["evidence_pool_full"] is False
        after_entry = after_payload["evidence_summary"][0]
        assert after_entry["source"] == "get_policy_clauses"
        assert after_entry["exact_read"] is True
        assert after_entry["excerpt_truncated"] is True
        assert after_entry["content_length"] == len(long_content)
        forwarded_obs = after_payload["tool_observations"][-1]
        for key in (
            "added_evidence_count",
            "already_in_pool_count",
            "replaced_evidence_count",
            "dropped_evidence_count",
            "evidence_truncated",
            "truncation_reason",
            "evidence_pool_count",
            "evidence_pool_full",
        ):
            assert key in forwarded_obs

    assert "合并到单次 get_policy_clauses" in PLANNER_SYSTEM_PROMPT
    assert "excerpt_truncated=true" in PLANNER_SYSTEM_PROMPT
    assert "already_in_pool_count" in PLANNER_SYSTEM_PROMPT
    assert "pool_capacity/token_budget" in PLANNER_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_anchor_neighbor_candidates_preserve_seed_scores(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.retrieval.hybrid_retriever import HybridRetriever
    from app.services.retrieval.types import RetrievalCandidate

    async with api_db() as session:
        doc = PolicyDocument(
            title="浙江财经大学邻接分数测试办法",
            source_portal="open",
            category="本科生管理类",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="b" * 64,
        )
        session.add(doc)
        await session.flush()
        chunks = [
            PolicyChunk(
                document_id=doc.id,
                clause_number=f"第{idx + 1}条",
                section_title="第一章 总则",
                content=f"第{idx + 1}条 内容。",
                chunk_index=idx,
                metadata_json={},
            )
            for idx in range(4)
        ]
        session.add_all(chunks)
        await session.commit()

        seed = RetrievalCandidate(
            key=f"policy:{chunks[2].id}",
            source_type="正式政策",
            content=chunks[2].content,
            doc_title=doc.title,
            doc_id=doc.id,
            chunk_id=chunks[2].id,
            vector_score=0.88,
            bm25_score=3.5,
            rrf_score=0.032,
            rerank_score=0.91,
        )
        retriever = HybridRetriever(
            session=session,
            embedding_client=None,
            reranker=None,
            deepseek=None,
        )
        candidates = await retriever._load_anchor_neighbor_candidates(doc.id, [seed])

    assert candidates is not None
    by_chunk_id = {candidate.chunk_id: candidate for candidate in candidates}
    assert by_chunk_id[chunks[2].id].rerank_score == 0.91
    assert by_chunk_id[chunks[2].id].rrf_score == 0.032
    assert by_chunk_id[chunks[2].id].vector_score == 0.88
    assert by_chunk_id[chunks[2].id].bm25_score == 3.5
    assert by_chunk_id[chunks[1].id].rerank_score is None
    assert by_chunk_id[chunks[1].id].rrf_score == 0.0
    assert by_chunk_id[chunks[3].id].rerank_score is None
    assert by_chunk_id[chunks[3].id].rrf_score == 0.0


@pytest.mark.asyncio
async def test_g3_evidence_counts_are_deduplicated_across_trace_sse_and_history(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    async with api_db() as session:
        doc = PolicyDocument(
            title="浙江财经大学去重计数测试办法",
            source_portal="open",
            category="本科生管理类",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="8" * 64,
        )
        session.add(doc)
        await session.flush()
        chunks = [
            PolicyChunk(
                document_id=doc.id,
                clause_number=f"第{idx + 1}条",
                section_title="第一章 总则",
                content=f"第{idx + 1}条 去重计数测试条款。",
                chunk_index=idx,
                metadata_json={},
            )
            for idx in range(16)
        ]
        session.add_all(chunks)
        notice = NoticeSnapshot(
            title="去重计数测试通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/dedup-notice.htm",
            publish_date=date(2026, 9, 1),
            fetched_at=datetime(2026, 11, 29, 7, 0, 0, tzinfo=UTC),
            content="通知正文",
            attachment_links=[],
            is_expired=False,
            embedding=None,
        )
        session.add(notice)
        await session.commit()
        doc_id = doc.id
        chunk_ids = [chunk.id for chunk in chunks]
        notice_id = notice.id

    policy_items = [
        Evidence(
            index=idx + 1,
            source_type="正式政策",
            content=f"第{idx + 1}条 去重计数测试条款。",
            doc_title="浙江财经大学去重计数测试办法",
            clause_number=f"第{idx + 1}条",
            status="effective",
            doc_id=doc_id,
            chunk_id=chunk_ids[idx],
            score=round(1.0 - idx * 0.04, 2),
        )
        for idx in range(16)
    ]
    notice_items = [
        Evidence(
            index=1,
            source_type="时效通知",
            content="通知切片一",
            doc_title="去重计数测试通知",
            status="active",
            notice_id=notice_id,
            notice_chunk_id=9001,
        ),
        Evidence(
            index=2,
            source_type="时效通知",
            content="通知切片二",
            doc_title="去重计数测试通知",
            status="active",
            notice_id=notice_id,
            notice_chunk_id=9002,
        ),
    ]
    responses = [
        json.dumps(
            {
                "thought": "广域检索政策",
                "action": "tool",
                "tool_name": "search_policy",
                "tool_args": {"query": "奖学金标准", "top_k": 16},
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "精读重叠与新增条款",
                "action": "tool",
                "tool_name": "get_policy_clauses",
                "tool_args": {
                    "doc_id": doc_id,
                    "clause_numbers": ["第11条", "第12条", "第13条"],
                    "context_window": 0,
                },
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "检索通知",
                "action": "tool",
                "tool_name": "search_notices_and_calendar",
                "tool_args": {"query": "奖学金通知", "top_k": 2},
            },
            ensure_ascii=False,
        ),
        json.dumps(
            {
                "thought": "完成",
                "action": "final",
                "tool_name": None,
                "tool_args": {},
            },
            ensure_ascii=False,
        ),
        "综合说明如下[1][14]。",
    ]
    service = QAService(
        deepseek=ScriptedDeepSeek(responses),
        embedding=None,
        reranker=None,
        retriever_factory=_retriever_factory(policy_items, notice_items, []),
    )
    state = {"user": _user(1, "admin")}
    async with _api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "奖学金有哪些标准？",
                "mode": "G3",
                "student_type": "本科生",
            },
        )
    assert response.status_code == 200
    events = _parse_sse(response.text)
    tool_events = [
        data
        for name, data in events
        if name == "trace" and data.get("stage") == "agent_step" and data.get("phase") == "tool"
    ]
    assert [ev["tool_name"] for ev in tool_events] == [
        "search_policy",
        "get_policy_clauses",
        "search_notices_and_calendar",
    ]
    assert [ev["evidence_counts"] for ev in tool_events] == [
        {"policy": 12, "notice": 0, "total": 12},
        {"policy": 13, "notice": 0, "total": 13},
        {"policy": 13, "notice": 2, "total": 15},
    ]
    done = events[-1][1]
    assert done["evidence_counts"] == {"policy": 13, "notice": 2, "total": 15}
    async with api_db() as session:
        record = await session.get(QaRecord, done["qa_record_id"])
        assert record is not None
        assert record.trace_json["evidence_counts"] == {
            "policy": 13,
            "notice": 2,
            "total": 15,
        }
        assert record.trace_json["agent"]["evidence_counts"] == {
            "policy": 13,
            "notice": 2,
            "total": 15,
        }


