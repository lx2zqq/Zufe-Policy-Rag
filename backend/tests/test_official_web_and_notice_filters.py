"""Phase 1–3 回归：通知三态筛选、往期穿透、官网限域检索与护栏。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.services.agent import tools as tools_module
from app.services.agent.planner_executor import PlannerExecutor
from app.services.agent.prompts import PLANNER_SYSTEM_PROMPT, build_planner_messages
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult
from app.services.qa.pipelines import (
    EXTERNAL_WEB_ONLY_WARNING,
    EXTERNAL_WEB_WARNING,
)
from app.services.qa.prompts import G2_SYSTEM_PROMPT, G3_SYSTEM_PROMPT, build_g3_messages
from app.services.qa.service import QAService
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.official_web_search import (
    ALLOWED_OFFICIAL_DOMAINS,
    MAX_RESULT_CONTENT_CHARS,
    OfficialWebResult,
    OfficialWebSearchOutcome,
    _clean_web_content,
    _parse_results,
    is_allowed_official_url,
    search_official_web,
)
from app.services.retrieval.slot_extractor import (
    extract_slots,
    has_historical_notice_intent,
)
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)
from app.services.retrieval.version_resolver import VersionResolver


class _ScriptedDeepSeek:
    is_configured = True
    model = "fake-deepseek"

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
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


class _EmptyRetriever:
    def __init__(self) -> None:
        self.include_expired_calls: list[bool] = []

    async def retrieve(
        self,
        question: str,
        slots: QuerySlots,
        version_context: Any,
    ) -> RetrievalBundle:
        return RetrievalBundle(trace={"mode": "fake_g2", "include_notices": True})

    async def retrieve_policy_only(
        self,
        question: str,
        slots: QuerySlots,
        version_context: Any,
        *,
        top_k: int | None = None,
        original_question: str | None = None,
    ) -> RetrievalBundle:
        return RetrievalBundle(trace={"mode": "fake_policy_only"})

    async def retrieve_notices_only(
        self,
        question: str,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        notice_type: str | None = None,
        top_k: int | None = None,
    ) -> RetrievalBundle:
        self.include_expired_calls.append(include_expired)
        return RetrievalBundle(
            trace={
                "mode": "fake_notices_only",
                "include_expired": include_expired,
                "notice_type": notice_type,
            }
        )


def _g3_tool_call(tool_name: str, tool_args: dict[str, Any]) -> str:
    return json.dumps(
        {
            "thought": f"调用 {tool_name}",
            "action": "tool",
            "tool_name": tool_name,
            "tool_args": tool_args,
        },
        ensure_ascii=False,
    )


def _g3_final_call() -> str:
    return json.dumps(
        {
            "thought": "结束规划",
            "action": "final",
            "tool_name": None,
            "tool_args": {},
        },
        ensure_ascii=False,
    )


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


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def web_search_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "official_web_search_enabled", True)
    monkeypatch.setattr(settings, "official_web_search_api_key", "test-key")
    monkeypatch.setattr(settings, "official_web_search_provider", "tavily")
    monkeypatch.setattr(settings, "official_web_search_base_url", "")
    monkeypatch.setattr(settings, "official_web_search_timeout_seconds", 1.0)
    monkeypatch.setattr(settings, "official_web_search_max_results", 5)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.zufe.edu.cn/",
        "https://jwc.zufe.edu.cn/info/1.htm",
        "http://xsgl.zufe.edu.cn/notice",
        "https://open.zufe.edu.cn/xxgk/item",
        "https://news.jwc.zufe.edu.cn/a",
        "https://sub.xsgl.zufe.edu.cn/b",
        "https://a.b.open.zufe.edu.cn/c",
    ],
)
def test_is_allowed_official_url_accepts_whitelist(url: str) -> None:
    assert is_allowed_official_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://news.zufe.edu.cn/a",
        "https://art.zufe.edu.cn/a",
        "https://zufe.edu.cn/a",
        "https://jwc.zufe.edu.cn.attacker.com/a",
        "https://www.zufe.edu.cn.evil.com/a",
        "https://jwc.zufe.edu.cn@evil.com/a",
        "https://user@jwc.zufe.edu.cn/a",
        "https://evil.com/jwc.zufe.edu.cn",
        "ftp://jwc.zufe.edu.cn/a",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "",
        "not-a-url",
    ],
)
def test_is_allowed_official_url_rejects_spoofed(url: str) -> None:
    assert is_allowed_official_url(url) is False


@pytest.mark.asyncio
async def test_search_official_web_filters_non_whitelisted_results(
    web_search_settings: None,
) -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "教务处转专业通知",
                        "url": "https://jwc.zufe.edu.cn/info/1.htm",
                        "content": "转专业申请安排",
                        "score": 0.9,
                    },
                    {
                        "title": "伪造后缀",
                        "url": "https://jwc.zufe.edu.cn.evil.com/a",
                        "content": "bad",
                        "score": 0.8,
                    },
                    {
                        "title": "合法子域",
                        "url": "https://news.jwc.zufe.edu.cn/a",
                        "content": "sub",
                        "score": 0.7,
                    },
                    {
                        "title": "其他子站",
                        "url": "https://art.zufe.edu.cn/a",
                        "content": "other",
                        "score": 0.6,
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await search_official_web("转专业", client=client)

    assert outcome.status == "ok"
    assert [item.url for item in outcome.results] == [
        "https://jwc.zufe.edu.cn/info/1.htm",
        "https://news.jwc.zufe.edu.cn/a",
    ]
    assert captured["payload"]["include_domains"] == list(ALLOWED_OFFICIAL_DOMAINS)


@pytest.mark.asyncio
async def test_search_official_web_serper_uses_site_query_and_filters(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    monkeypatch.setattr(settings, "official_web_search_provider", "serper")
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "organic": [
                    {
                        "title": "学生处通知",
                        "link": "https://xsgl.zufe.edu.cn/a",
                        "snippet": "内容",
                    },
                    {
                        "title": "无关站点",
                        "link": "https://example.com/a",
                        "snippet": "bad",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await search_official_web("奖学金", client=client)

    assert outcome.status == "ok"
    assert [item.url for item in outcome.results] == ["https://xsgl.zufe.edu.cn/a"]
    query_text = captured["payload"]["q"]
    for domain in ALLOWED_OFFICIAL_DOMAINS:
        assert f"site:{domain}" in query_text


@pytest.mark.asyncio
async def test_search_official_web_deepseek_reuses_key_and_filters(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    monkeypatch.setattr(settings, "official_web_search_provider", "deepseek")
    monkeypatch.setattr(settings, "official_web_search_api_key", "")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-deepseek-test")
    monkeypatch.setattr(settings, "deepseek_base_url", "https://api.deepseek.com")
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["payload"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "教务处转专业通知",
                        "url": "https://jwc.zufe.edu.cn/info/2.htm",
                        "snippet": "摘要",
                        "content": "正文内容",
                        "rerank_score": 2.4,
                        "date": "2026-12-01T00:00:00+00:00",
                    },
                    {
                        "title": "伪造站点",
                        "url": "https://jwc.zufe.edu.cn.evil.com/a",
                        "content": "bad",
                    },
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        outcome = await search_official_web("转专业", client=client)

    assert outcome.status == "ok"
    assert outcome.provider == "deepseek"
    assert [item.url for item in outcome.results] == [
        "https://jwc.zufe.edu.cn/info/2.htm"
    ]
    assert outcome.results[0].content == "正文内容"
    assert outcome.results[0].score == 2.4
    assert outcome.results[0].publish_date == "2026-12-01T00:00:00+00:00"
    assert captured["url"] == "https://api.deepseek.com/v1/tools/search"
    assert captured["authorization"] == "Bearer sk-deepseek-test"
    payload = captured["payload"]
    assert payload["need_content"] is True
    assert payload["count"] == 5
    for domain in ALLOWED_OFFICIAL_DOMAINS:
        assert f"site:{domain}" in payload["query"]

    registry = build_default_registry()
    enabled_ctx = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
    )
    assert registry.is_available("search_official_web", enabled_ctx) is True


@pytest.mark.asyncio
async def test_search_official_web_degrades_on_timeout_and_missing_key(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(timeout_handler)
    ) as client:
        outcome = await search_official_web("转专业", client=client)
    assert outcome.status == "error"
    assert outcome.results == []
    assert outcome.error

    monkeypatch.setattr(settings, "official_web_search_api_key", "")
    no_key = await search_official_web("转专业")
    assert no_key.status == "disabled"
    assert no_key.results == []


def test_historical_notice_intent_detection() -> None:
    fixed_today = date(2026, 12, 22)
    assert has_historical_notice_intent("去年转专业有什么要求", today=fixed_today)
    assert has_historical_notice_intent("2025年奖学金名单在哪里看", today=fixed_today)
    assert has_historical_notice_intent(
        "2024-2025学年转专业通知",
        today=fixed_today,
    )
    assert has_historical_notice_intent("往期名额安排", today=fixed_today)
    assert has_historical_notice_intent("上一学年评奖评优办法", today=fixed_today)
    # 入学年级、文号年份与书名号内年份不误触发。
    assert not has_historical_notice_intent("2023级本科生转专业条件", today=fixed_today)
    assert not has_historical_notice_intent(
        "浙财大〔2025〕302号文件怎么规定",
        today=fixed_today,
    )
    assert not has_historical_notice_intent(
        "《2025年奖学金评定办法》",
        today=fixed_today,
    )
    assert not has_historical_notice_intent("2026年转专业通知", today=fixed_today)
    assert extract_slots("去年转专业通知").include_historical_notices is True
    assert extract_slots("2023级本科生转专业").include_historical_notices is False


@pytest.mark.asyncio
async def test_g2_retrieval_penetrates_expired_notices_for_historical_slots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=None,
        deepseek=None,
    )
    captured: list[bool] = []

    async def fake_policy(*_: Any, **__: Any) -> tuple[list[Any], dict[str, Any]]:
        return [], {"status": "fake_policy"}

    async def fake_notices(
        question: str,
        query_embedding: list[float] | None,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        notice_type: str | None = None,
    ) -> tuple[list[Any], dict[str, Any]]:
        captured.append(include_expired)
        return [], {"include_expired": include_expired}

    monkeypatch.setattr(retriever, "_retrieve_policy", fake_policy)
    monkeypatch.setattr(retriever, "_retrieve_notices", fake_notices)

    historical_slots = extract_slots("去年转专业通知")
    assert historical_slots.include_historical_notices is True
    await retriever.retrieve("去年转专业通知", historical_slots, VersionContext())

    normal_slots = extract_slots("今年转专业通知")
    assert normal_slots.include_historical_notices is False
    await retriever.retrieve("今年转专业通知", normal_slots, VersionContext())

    assert captured == [True, False]


@pytest.mark.asyncio
async def test_g3_notice_tool_maps_only_active_to_include_expired(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    retriever = _EmptyRetriever()
    registry = build_default_registry()
    async with db_factory() as session:
        context = ToolContext(
            db=session,
            retriever=retriever,
            version_resolver=VersionResolver(),
        )
        state = AgentState(question="去年转专业通知", slots=QuerySlots())
        await registry.execute(
            "search_notices_and_calendar",
            {"query": "去年转专业通知", "only_active": False},
            state=state,
            context=context,
        )
        await registry.execute(
            "search_notices_and_calendar",
            {"query": "转专业通知"},
            state=state,
            context=context,
        )

    assert retriever.include_expired_calls == [True, False]


@pytest.mark.asyncio
async def test_g3_historical_no_evidence_requires_archived_notice_search(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    registry = build_default_registry()
    question = "去年转专业通知在哪里看"
    slots = QuerySlots(include_historical_notices=True, intent="notice_query")
    async with db_factory() as session:
        context = ToolContext(
            db=session,
            retriever=_EmptyRetriever(),
            version_resolver=VersionResolver(),
        )
        # 只查 only_active=true 就 final：往期通知尚未检索，应触发 G2 兜底。
        premature = await PlannerExecutor(
            deepseek=_ScriptedDeepSeek(
                [
                    _g3_tool_call("search_policy", {"query": "去年转专业通知"}),
                    _g3_tool_call(
                        "search_notices_and_calendar",
                        {"query": "去年转专业通知"},
                    ),
                    _g3_final_call(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=context)
        assert premature.fallback_to_g2 is True

        # 补查 only_active=false 往期归档后，可正常按无依据收敛。
        converged = await PlannerExecutor(
            deepseek=_ScriptedDeepSeek(
                [
                    _g3_tool_call("search_policy", {"query": "去年转专业通知"}),
                    _g3_tool_call(
                        "search_notices_and_calendar",
                        {"query": "去年转专业通知", "only_active": False},
                    ),
                    _g3_final_call(),
                ]
            ),
            registry=registry,
        ).run(AgentState(question=question, slots=slots), context=context)
        assert converged.fallback_to_g2 is False
        assert converged.state.trace_steps[-1].summary == "已完成检索，未找到相关依据"


def test_official_web_tool_visibility_and_planner_guardrails(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    registry = build_default_registry()
    state = AgentState(question="校园卡丢了怎么办", slots=QuerySlots())
    enabled_ctx = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
    )
    disabled_ctx = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
        disable_web_search=True,
    )

    enabled_payload = json.loads(
        build_planner_messages(state, registry, context=enabled_ctx)[1]["content"]
    )
    assert any(
        tool["name"] == "search_official_web"
        for tool in enabled_payload["available_tools"]
    )

    disabled_payload = json.loads(
        build_planner_messages(state, registry, context=disabled_ctx)[1]["content"]
    )
    assert all(
        tool["name"] != "search_official_web"
        for tool in disabled_payload["available_tools"]
    )

    monkeypatch.setattr(settings, "official_web_search_api_key", "")
    assert not registry.is_available("search_official_web", enabled_ctx)

    monkeypatch.setattr(settings, "official_web_search_api_key", "test-key")
    monkeypatch.setattr(settings, "official_web_search_enabled", False)
    assert not registry.is_available("search_official_web", enabled_ctx)

    assert "最多执行 6 个工具步骤" in PLANNER_SYSTEM_PROMPT
    assert "only_active=false" in PLANNER_SYSTEM_PROMPT
    assert "search_official_web" in PLANNER_SYSTEM_PROMPT
    assert PlannerExecutor(deepseek=None, registry=registry).max_steps == 6
    assert AgentState(question="x", slots=QuerySlots()).max_steps == 6


@pytest.mark.asyncio
async def test_g3_official_web_hit_generates_answer_with_warning(
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    web_calls: list[str] = []

    async def fake_web_search(query: str) -> OfficialWebSearchOutcome:
        web_calls.append(query)
        return OfficialWebSearchOutcome(
            status="ok",
            provider="tavily",
            results=[
                OfficialWebResult(
                    title="关于校园卡补办的通知",
                    url="https://xsgl.zufe.edu.cn/notice/card.htm",
                    content="校园卡遗失后可携身份证件到学生事务大厅申请补办。",
                    score=0.93,
                )
            ],
        )

    monkeypatch.setattr(tools_module, "search_official_web", fake_web_search)
    retriever = _EmptyRetriever()
    service = QAService(
        deepseek=_ScriptedDeepSeek(
            [
                _g3_tool_call("search_policy", {"query": "校园卡补办"}),
                _g3_tool_call("search_notices_and_calendar", {"query": "校园卡补办"}),
                _g3_tool_call("search_official_web", {"query": "校园卡补办"}),
                _g3_final_call(),
                "根据官网公开页面信息[1]，请以学校最新通知为准。",
            ]
        ),
        embedding=None,
        reranker=None,
        retriever_factory=lambda *args, **kwargs: retriever,
    )
    async with db_factory() as session:
        result = await service.evaluate(
            session,
            question="校园卡遗失如何补办？",
            mode="G3",
            student_type="本科生",
        )

    assert web_calls == ["校园卡补办"]
    assert result.is_abstained is False
    assert result.citations
    assert result.citations[0]["source_type"] == "官网实时检索"
    assert result.citations[0]["status"] == "external_web"
    assert result.citations[0]["source_url"] == "https://xsgl.zufe.edu.cn/notice/card.htm"
    assert EXTERNAL_WEB_ONLY_WARNING in result.warnings
    assert EXTERNAL_WEB_WARNING not in result.warnings
    assert result.trace["evidence_counts"]["web"] == 1
    steps = result.trace["agent"]["steps"]
    assert any(step.get("tool_name") == "search_official_web" for step in steps)
    assert result.trace["fallback_to_g2"] is False


@pytest.mark.asyncio
async def test_g3_official_web_empty_abstains_without_fallback(
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    async def fake_web_search(query: str) -> OfficialWebSearchOutcome:
        return OfficialWebSearchOutcome(status="empty", provider="tavily")

    monkeypatch.setattr(tools_module, "search_official_web", fake_web_search)
    service = QAService(
        deepseek=_ScriptedDeepSeek(
            [
                _g3_tool_call("search_policy", {"query": "校园卡补办"}),
                _g3_tool_call("search_notices_and_calendar", {"query": "校园卡补办"}),
                _g3_tool_call("search_official_web", {"query": "校园卡补办"}),
                _g3_final_call(),
            ]
        ),
        embedding=None,
        reranker=None,
        retriever_factory=lambda *args, **kwargs: _EmptyRetriever(),
    )
    async with db_factory() as session:
        result = await service.evaluate(
            session,
            question="校园卡遗失如何补办？",
            mode="G3",
            student_type="本科生",
        )

    assert result.is_abstained is True
    assert result.citations == []
    assert result.trace["fallback_to_g2"] is False
    assert result.trace["agent"]["fallback_to_g2"] is False
    assert result.warnings == []
    last_planner = [
        step
        for step in result.trace["agent"]["steps"]
        if step.get("phase") == "planner"
    ][-1]
    assert last_planner["summary"] == "已完成检索，未找到相关依据"


def test_evidence_prompt_blocks_mark_archived_and_external_sources() -> None:
    expired = Evidence(
        index=1,
        source_type="时效通知",
        content="旧通知内容",
        doc_title="往期转专业通知",
        is_expired=True,
    )
    expired_block = expired.to_prompt_block()
    assert "仅可作为历史参考" in expired_block
    assert "该信息来自往期归档通知，本年度请以最新正式通知为准" in expired_block

    web = Evidence(
        index=2,
        source_type="官网实时检索",
        content="官网通知内容",
        doc_title="官网通知",
        status="external_web",
        source_url="https://jwc.zufe.edu.cn/info/1.htm",
    )
    web_block = web.to_prompt_block()
    assert (
        "来源：学校官网公开页面实时检索（未入本地核验库，请以学校最新正式通知为准）"
        in web_block
    )


@pytest.mark.asyncio
async def test_notices_three_state_filters_and_locate(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        current = NoticeSnapshot(
            title="本学期通知",
            source_portal="jwc",
            notice_type="notice",
            source_url="https://jwc.zufe.edu.cn/state-current.htm",
            publish_date=date(2026, 10, 1),
            fetched_at=datetime(2026, 10, 1, tzinfo=UTC),
            content="本学期通知正文",
            attachment_links=[],
            is_expired=False,
        )
        past_keep = NoticeSnapshot(
            title="长期保留的往期通知",
            source_portal="jwc",
            notice_type="notice",
            source_url="https://jwc.zufe.edu.cn/state-past.htm",
            publish_date=date(2025, 3, 1),
            fetched_at=datetime(2025, 3, 1, tzinfo=UTC),
            content="长期保留正文",
            attachment_links=[],
            is_expired=False,
            keep_forever=True,
        )
        expired_recent = NoticeSnapshot(
            title="近期过期通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/state-expired-recent.htm",
            publish_date=date(2026, 9, 10),
            fetched_at=datetime(2026, 9, 10, tzinfo=UTC),
            content="近期过期正文",
            attachment_links=[],
            is_expired=True,
        )
        expired_old = NoticeSnapshot(
            title="往期归档通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/state-expired-old.htm",
            publish_date=date(2024, 1, 1),
            fetched_at=datetime(2024, 1, 1, tzinfo=UTC),
            content="往期归档正文",
            attachment_links=[],
            is_expired=True,
        )
        session.add_all([current, past_keep, expired_recent, expired_old])
        await session.commit()
        ids = {
            "current": current.id,
            "past_keep": past_keep.id,
            "expired_recent": expired_recent.id,
            "expired_old": expired_old.id,
        }

    async with _api_client(db_factory) as client:
        semester = await client.get(
            "/api/v1/notices",
            params={"only_active": True, "semester_only": True, "page_size": 20},
        )
        assert semester.status_code == 200
        semester_body = semester.json()
        assert [item["id"] for item in semester_body["items"]] == [
            ids["current"],
            ids["past_keep"],
        ]
        assert semester_body["semester_start_date"] == "2026-09-01"
        assert semester_body["current_academic_year"] == "2026-2027"

        all_notices = await client.get(
            "/api/v1/notices",
            params={"only_active": False, "semester_only": False, "page_size": 20},
        )
        assert all_notices.status_code == 200
        all_body = all_notices.json()
        assert all_body["total"] == 4
        assert all_body["semester_start_date"] is None
        assert {item["id"] for item in all_body["items"]} == set(ids.values())

        archive = await client.get(
            "/api/v1/notices",
            params={
                "only_active": False,
                "semester_only": False,
                "expired_only": True,
                "page_size": 20,
            },
        )
        assert archive.status_code == 200
        archive_body = archive.json()
        active_ids = {item["id"] for item in semester_body["items"]}
        archived_ids = {item["id"] for item in archive_body["items"]}
        assert active_ids.isdisjoint(archived_ids)
        assert active_ids | archived_ids == set(ids.values())
        assert archive_body["total"] == 2
        assert [item["id"] for item in archive_body["items"]] == [
            ids["expired_recent"],
            ids["expired_old"],
        ]
        assert all(item["is_expired"] is True for item in archive_body["items"])
        assert archive_body["semester_start_date"] is None

        # 冲突参数下 expired_only 仍优先，仅返回往期归档。
        conflicting = await client.get(
            "/api/v1/notices",
            params={
                "only_active": True,
                "semester_only": True,
                "expired_only": True,
                "page_size": 20,
            },
        )
        assert conflicting.status_code == 200
        assert conflicting.json()["total"] == 2

        located = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 1,
                "expired_only": True,
                "only_active": False,
                "semester_only": False,
                "locate_notice_id": ids["expired_old"],
            },
        )
        assert located.status_code == 200
        located_body = located.json()
        assert located_body["page"] == 2
        assert located_body["total"] == 2
        assert located_body["items"][0]["id"] == ids["expired_old"]


@pytest.mark.asyncio
async def test_official_web_evidence_evicts_full_local_pool_and_gets_cited(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    from app.services.agent.state import (
        EVIDENCE_PRIORITY_BROAD,
        EVIDENCE_PRIORITY_SUPPLEMENT,
        MAX_EVIDENCE_ITEMS,
    )
    from app.services.grounding.citation_verifier import verify_citations
    from app.services.retrieval.types import summarize_evidence_counts

    async def fake_web_search(query: str) -> OfficialWebSearchOutcome:
        return OfficialWebSearchOutcome(
            status="ok",
            provider="tavily",
            results=[
                OfficialWebResult(
                    title="浙江财经大学2025年度十大新闻",
                    url="https://www.zufe.edu.cn/2025/top10.htm",
                    content="2025年学校召开重要会议并完成多项重点建设。",
                    score=0.95,
                ),
                OfficialWebResult(
                    title="浙江财经大学2025年大事记",
                    url="https://www.zufe.edu.cn/2025/events.htm",
                    content="2025年学校新增两个省级重点实验室。",
                    score=0.9,
                ),
            ],
        )

    monkeypatch.setattr(tools_module, "search_official_web", fake_web_search)
    state = AgentState(question="浙财去年（2025年）的重大事件", slots=QuerySlots())
    policy_items = [
        Evidence(
            index=idx + 1,
            source_type="正式政策",
            content=f"政策条款 {idx}。",
            doc_title="浙江财经大学某管理办法",
            clause_number=f"第{idx + 1}条",
            doc_id=1,
            chunk_id=100 + idx,
            score=round(0.9 - idx * 0.01, 2),
        )
        for idx in range(8)
    ]
    notice_items = [
        Evidence(
            index=idx + 1,
            source_type="时效通知",
            content=f"通知切片 {idx}。",
            doc_title=f"通知 {idx}",
            notice_id=200 + idx,
            notice_chunk_id=300 + idx,
            score=round(0.5 - idx * 0.01, 2),
        )
        for idx in range(8)
    ]
    state.add_evidence(
        policy_items,
        priority=EVIDENCE_PRIORITY_BROAD,
        source_tool="search_policy",
    )
    state.add_evidence(
        notice_items,
        priority=EVIDENCE_PRIORITY_SUPPLEMENT,
        source_tool="search_notices_and_calendar",
    )
    assert len(state.evidence_pool) == MAX_EVIDENCE_ITEMS

    context = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
    )
    result = await build_default_registry().execute(
        "search_official_web",
        {"query": "浙财 2025 重大事件"},
        state=state,
        context=context,
    )

    assert result.ok is True
    assert result.status == "ok"
    obs = state.observations[-1]
    assert obs["added_evidence_count"] == 2
    assert obs["replaced_evidence_count"] == 2
    assert obs["dropped_evidence_count"] == 0
    assert len(state.evidence_pool) == MAX_EVIDENCE_ITEMS
    web_items = [
        item for item in state.evidence_pool if item.source_type == "官网实时检索"
    ]
    assert len(web_items) == 2
    # 广域政策优先级最低，先被官网兜底证据替换；补充通知保留。
    assert sum(
        1 for item in state.evidence_pool if item.source_type == "正式政策"
    ) == 6
    assert sum(
        1 for item in state.evidence_pool if item.source_type == "时效通知"
    ) == 8
    assert [item.index for item in state.evidence_pool] == list(
        range(1, MAX_EVIDENCE_ITEMS + 1)
    )
    counts = summarize_evidence_counts(state.evidence_pool)
    assert counts["web"] == 2
    assert counts["total"] == MAX_EVIDENCE_ITEMS
    assert state.to_trace()["evidence_counts"]["web"] == 2

    web_index = web_items[0].index
    verification = verify_citations(
        f"2025年学校完成多项重点建设[{web_index}]。",
        state.evidence_pool,
    )
    assert verification.citations
    assert verification.citations[0]["source_type"] == "官网实时检索"
    assert verification.citations[0]["original_index"] == web_index


@pytest.mark.asyncio
async def test_official_web_evidence_evicts_when_token_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
    web_search_settings: None,
) -> None:
    from app.services.agent.state import (
        DEFAULT_TOKEN_BUDGET,
        EVIDENCE_PRIORITY_BROAD,
    )
    from app.services.ingestion.chunker import estimate_token_count

    async def fake_web_search(query: str) -> OfficialWebSearchOutcome:
        return OfficialWebSearchOutcome(
            status="ok",
            provider="tavily",
            results=[
                OfficialWebResult(
                    title="浙江财经大学2025年大事记",
                    url="https://www.zufe.edu.cn/2025/events.htm",
                    content="官" * 200,
                    score=0.9,
                )
            ],
        )

    monkeypatch.setattr(tools_module, "search_official_web", fake_web_search)
    state = AgentState(question="浙财去年重大事件", slots=QuerySlots())
    heavy_items = [
        Evidence(
            index=idx + 1,
            source_type="正式政策",
            content="政" * 1500,
            doc_title="浙江财经大学超长条款测试办法",
            doc_id=1,
            chunk_id=500 + idx,
            score=round(0.9 - idx * 0.1, 2),
        )
        for idx in range(4)
    ]
    state.add_evidence(
        heavy_items,
        priority=EVIDENCE_PRIORITY_BROAD,
        source_tool="search_policy",
    )
    assert state.token_budget_remaining == 0

    context = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
    )
    await build_default_registry().execute(
        "search_official_web",
        {"query": "浙财 2025 重大事件"},
        state=state,
        context=context,
    )

    obs = state.observations[-1]
    assert obs["added_evidence_count"] == 1
    assert obs["replaced_evidence_count"] == 1
    assert obs["dropped_evidence_count"] == 0
    assert any(item.source_type == "官网实时检索" for item in state.evidence_pool)
    assert state.token_budget_remaining == max(
        0,
        DEFAULT_TOKEN_BUDGET
        - sum(estimate_token_count(item.content) for item in state.evidence_pool),
    )
    assert state.token_budget_remaining >= 0


def test_build_g3_messages_hides_unpooled_items_and_pool_state() -> None:
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="第一条 奖学金评审条件。",
            doc_title="浙江财经大学奖学金评定办法",
            clause_number="第一条",
            doc_id=1,
        )
    ]
    observations = [
        {
            "tool_name": "search_official_web",
            "ok": True,
            "status": "ok",
            "summary": "官网检索到 1 条候选页面",
            "evidence_count": 1,
            "added_evidence_count": 0,
            "already_in_pool_count": 0,
            "replaced_evidence_count": 0,
            "dropped_evidence_count": 1,
            "evidence_truncated": True,
            "truncation_reason": "pool_capacity",
            "evidence_pool_count": 16,
            "evidence_pool_full": True,
            "data": {
                "query": "2025 重大事件",
                "provider": "tavily",
                "items": [
                    {
                        "doc_title": "未入池的官网隐藏标题",
                        "excerpt": "未入池的官网隐藏正文",
                        "source_url": "https://www.zufe.edu.cn/hidden.htm",
                    }
                ],
            },
        },
        {
            "tool_name": "compare_policy_versions",
            "ok": True,
            "status": "ok",
            "summary": "对比《旧版办法》与《新版办法》，发现 2 处条款差异",
            "data": {
                "old_document": {"id": 1, "title": "旧版办法"},
                "new_document": {"id": 2, "title": "新版办法"},
                "diff": {"changed_count": 2},
            },
        },
        {
            "tool_name": "search_notices_and_calendar",
            "ok": True,
            "status": "empty",
            "summary": "未找到相关通知",
            "data": {
                "query": "2025 重大事件",
                "items": [{"title": "未入池通知标题"}],
            },
        },
    ]

    messages = build_g3_messages(
        "浙财去年（2025年）的重大事件",
        QuerySlots(),
        evidence,
        VersionContext(),
        [],
        agent_observations=observations,
    )
    prompt = messages[1]["content"]

    assert "未入池的官网隐藏标题" not in prompt
    assert "未入池的官网隐藏正文" not in prompt
    assert "未入池通知标题" not in prompt
    for forbidden in (
        "dropped_evidence_count",
        "truncation_reason",
        "pool_capacity",
        "evidence_pool_full",
        "evidence_truncated",
        "evidence_pool_count",
        "added_evidence_count",
        "replaced_evidence_count",
        "already_in_pool_count",
    ):
        assert forbidden not in prompt
    # 版本对比与工具空命中状态等高层工具执行事实仍保留。
    assert "旧版办法" in prompt
    assert "新版办法" in prompt
    assert "未找到相关通知" in prompt


def test_g2_and_g3_prompts_forbid_internal_terms_and_irrelevant_citations() -> None:
    for prompt in (G2_SYSTEM_PROMPT, G3_SYSTEM_PROMPT):
        assert "当前收录的学校政策与通知中未找到相关记录" in prompt
        assert "编号证据" in prompt
        assert "证据池" in prompt
        assert "容量限制" in prompt
        assert "截断" in prompt
        assert "按规则不得引用" in prompt
        assert "不得逐条盘点或罗列无关文件" in prompt
        assert "无关文档" in prompt


@pytest.mark.asyncio
async def test_finalize_warns_only_for_cited_expired_and_web_evidence() -> None:
    from app.services.qa.pipelines import (
        _evidence_warning_map,
        finalize_generated_answer,
    )

    expired = Evidence(
        index=1,
        source_type="时效通知",
        content="往期转专业通知内容。",
        doc_title="往期转专业通知",
        is_expired=True,
    )
    active = Evidence(
        index=2,
        source_type="正式政策",
        content="第一条 现行奖学金评审条件。",
        doc_title="浙江财经大学奖学金评定办法",
        clause_number="第一条",
    )
    web = Evidence(
        index=3,
        source_type="官网实时检索",
        content="官网公开页面内容。",
        doc_title="官网通知",
        status="external_web",
        source_url="https://jwc.zufe.edu.cn/info/1.htm",
    )
    evidence = [expired, active, web]
    evidence_warnings = _evidence_warning_map(evidence)

    _, _, warnings, _, abstained = await finalize_generated_answer(
        "奖学金评审条件以现行办法为准[2]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert abstained is False
    assert not any("往期归档" in warning for warning in warnings)
    assert EXTERNAL_WEB_WARNING not in warnings

    _, _, warnings, _, _ = await finalize_generated_answer(
        "往期转专业通知曾安排申请[1]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert any(
        "通知「往期转专业通知」已归入往期归档，请以教务处最新通知为准。" in warning
        for warning in warnings
    )

    _, _, warnings, _, _ = await finalize_generated_answer(
        "官网页面显示补办地点在事务大厅[3]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert EXTERNAL_WEB_ONLY_WARNING in warnings
    assert EXTERNAL_WEB_WARNING not in warnings

    _, _, warnings, _, abstained = await finalize_generated_answer(
        "当前收录的学校政策与通知中未找到相关记录，建议联系学校相关部门或查阅学校官网。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert abstained is True
    assert warnings == []


def test_clean_web_content_strips_markdown_and_navigation_noise() -> None:
    dirty = (
        "### 浙财要闻\n"
        "Index\n\n"
        "首页\n"
        "当前位置：首页 > 浙财要闻 > 正文\n"
        "---\n"
        "![](https://www.zufe.edu.cn/banner.jpg)\n"
        "## 浙江财经大学关于开展转专业工作的通知\n\n\n"
        "发布时间：2025-09-01   来源：教务处\n"
        "详见[教务处通知](https://jwc.zufe.edu.cn/info/1.htm)。\n"
    )
    cleaned = _clean_web_content(dirty, "回退标题")
    assert cleaned == (
        "浙江财经大学关于开展转专业工作的通知\n\n"
        "发布时间：2025-09-01 来源：教务处\n"
        "详见教务处通知。"
    )
    assert "浙财要闻" not in cleaned
    assert "Index" not in cleaned
    assert "首页" not in cleaned
    assert "当前位置" not in cleaned
    assert "\n\n\n" not in cleaned


def test_clean_web_content_falls_back_to_title_when_empty() -> None:
    dirty = "### 浙财要闻\n\nIndex\n首页\n---\n![](https://www.zufe.edu.cn/a.png)\n"
    assert _clean_web_content(dirty, "官网通知标题") == "官网通知标题"
    assert _clean_web_content("   \n\t ", "官网通知标题") == "官网通知标题"

    results = _parse_results(
        "tavily",
        {
            "results": [
                {
                    "title": "官网通知标题",
                    "url": "https://jwc.zufe.edu.cn/info/1.htm",
                    "content": "### 浙财要闻\nIndex\n---\n" + "正文" * 1200,
                },
                {
                    "title": "仅噪声",
                    "url": "https://jwc.zufe.edu.cn/info/2.htm",
                    "content": "Index\n首页\n",
                },
            ]
        },
    )
    assert len(results) == 2
    assert results[0].content.startswith("正文")
    assert len(results[0].content) == MAX_RESULT_CONTENT_CHARS
    assert "浙财要闻" not in results[0].content
    assert results[1].content == "仅噪声"


@pytest.mark.asyncio
async def test_web_warning_distinguishes_all_web_and_mixed_citations() -> None:
    from app.services.qa.pipelines import (
        _evidence_warning_map,
        finalize_generated_answer,
    )

    local = Evidence(
        index=1,
        source_type="正式政策",
        content="第一条 奖学金评审条件。",
        doc_title="浙江财经大学奖学金评定办法",
        clause_number="第一条",
    )
    web = Evidence(
        index=2,
        source_type="官网实时检索",
        content="官网页面说明补办地点在事务大厅。",
        doc_title="官网通知",
        status="external_web",
        source_url="https://xsgl.zufe.edu.cn/notice/card.htm",
    )
    evidence = [local, web]
    evidence_warnings = _evidence_warning_map(evidence)

    _, citations, warnings, _, _ = await finalize_generated_answer(
        "官网页面显示补办地点在事务大厅[2]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert [item["source_type"] for item in citations] == ["官网实时检索"]
    assert EXTERNAL_WEB_ONLY_WARNING in warnings
    assert EXTERNAL_WEB_WARNING not in warnings

    _, _, mixed_warnings, _, _ = await finalize_generated_answer(
        "奖学金评审条件以现行办法为准[1]，官网页面显示补办地点在事务大厅[2]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        evidence_warnings=evidence_warnings,
    )
    assert EXTERNAL_WEB_WARNING in mixed_warnings
    assert EXTERNAL_WEB_ONLY_WARNING not in mixed_warnings


@pytest.mark.asyncio
async def test_degraded_retrieval_only_uses_mixed_warning_for_mixed_sources() -> None:
    from types import SimpleNamespace

    from app.services.qa.pipelines import (
        _evidence_warning_map,
        generate_and_finalize,
    )

    class _BrokenDeepSeek:
        is_configured = True

        async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("boom")

    local = Evidence(
        index=1,
        source_type="正式政策",
        content="第一条 奖学金评审条件。",
        doc_title="浙江财经大学奖学金评定办法",
        clause_number="第一条",
    )
    web = Evidence(
        index=2,
        source_type="官网实时检索",
        content="官网页面说明补办地点在事务大厅。",
        doc_title="官网通知",
        status="external_web",
        source_url="https://xsgl.zufe.edu.cn/notice/card.htm",
    )
    generated = await generate_and_finalize(
        SimpleNamespace(deepseek=_BrokenDeepSeek()),
        [{"role": "user", "content": "补办地点"}],
        [local, web],
        [],
        hooks=None,
        stream_tokens=False,
        verify_citations_enabled=True,
        degraded_warning="生成服务不可用，已改为返回检索到的原文条款。",
        log_label="G2",
        fallback_label="返回原文",
        version_context=None,
        process_context=[],
        evidence_warnings=_evidence_warning_map([local, web]),
    )

    assert generated.degraded_mode == "retrieval_only"
    assert EXTERNAL_WEB_WARNING in generated.warnings
    assert EXTERNAL_WEB_ONLY_WARNING not in generated.warnings


@pytest.mark.asyncio
async def test_degraded_retrieval_only_keeps_full_expired_warning() -> None:
    from types import SimpleNamespace

    from app.services.qa.pipelines import (
        _evidence_warning_map,
        generate_and_finalize,
    )

    class _BrokenDeepSeek:
        is_configured = True

        async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("boom")

    expired = Evidence(
        index=1,
        source_type="时效通知",
        content="往期转专业通知内容。",
        doc_title="往期转专业通知",
        is_expired=True,
    )
    generated = await generate_and_finalize(
        SimpleNamespace(deepseek=_BrokenDeepSeek()),
        [{"role": "user", "content": "往期转专业通知"}],
        [expired],
        [],
        hooks=None,
        stream_tokens=False,
        verify_citations_enabled=True,
        degraded_warning="生成服务不可用，已改为返回检索到的原文条款。",
        log_label="G2",
        fallback_label="返回原文",
        version_context=None,
        process_context=[],
        evidence_warnings=_evidence_warning_map([expired]),
    )

    assert generated.degraded_mode == "retrieval_only"
    assert any("往期归档" in warning for warning in generated.warnings)
    assert any("请以教务处最新通知为准" in warning for warning in generated.warnings)
    assert any("生成服务不可用" in warning for warning in generated.warnings)


def test_evidence_prompt_block_includes_publish_year_for_archived_notice() -> None:
    archived = Evidence(
        index=1,
        source_type="时效通知",
        content="旧版成绩证明模板下载方式。",
        doc_title="关于成绩证明办理流程的通知",
        publish_date="2024-03-15",
        is_expired=True,
    )
    block = archived.to_prompt_block()
    assert "2024年" in block
    assert "该通知已归入往期归档，请以教务处最新通知为准" in block


def test_bm25_notices_keep_forever_and_archive_filtering() -> None:
    from app.services.retrieval.bm25_index import BM25Index, Bm25NoticeEntry

    index = BM25Index()
    index.load_entries(
        [],
        [
            Bm25NoticeEntry(
                chunk_id=1,
                notice_id=1,
                title="本学期成绩证明办理通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="本学期成绩证明办理流程说明",
                source_url="https://jwc.zufe.edu.cn/active.htm",
                publish_date="2026-10-01",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=2,
                notice_id=2,
                title="长期有效成绩证明模板",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="成绩证明申请表模板长期有效",
                source_url="https://jwc.zufe.edu.cn/keep.htm",
                publish_date="2023-09-01",
                fetched_at=None,
                is_expired=True,
                keep_forever=True,
            ),
            Bm25NoticeEntry(
                chunk_id=3,
                notice_id=3,
                title="2024年成绩证明往期通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="成绩证明办理流程与模板归档记录",
                source_url="https://jwc.zufe.edu.cn/archive.htm",
                publish_date="2024-05-01",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
        ],
    )

    default_ids = [hit.entry.notice_id for hit in index.search_notices("成绩证明")]
    assert set(default_ids) == {1, 2}

    historical_ids = [
        hit.entry.notice_id
        for hit in index.search_notices("成绩证明", include_expired=True)
    ]
    assert set(historical_ids) == {1, 2, 3}

    only_archived_ids = [
        hit.entry.notice_id
        for hit in index.search_notices("成绩证明", include_expired=True, only_expired=True)
    ]
    assert only_archived_ids == [3]


def test_historical_notice_intent_new_keywords() -> None:
    fixed_today = date(2026, 12, 24)
    assert has_historical_notice_intent("往期归档里有没有转专业模板", today=fixed_today)
    assert has_historical_notice_intent("查一下历史通知", today=fixed_today)
    assert has_historical_notice_intent("前几年奖学金名额怎么分配", today=fixed_today)
    # 裸词“历史”（如学院名称）不应误触发。
    assert not has_historical_notice_intent("历史学院转专业要求", today=fixed_today)


@pytest.mark.asyncio
async def test_controlled_archive_fallback_triggers_only_when_needed(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
    from app.services.retrieval.bm25_index import BM25Index, Bm25NoticeEntry

    class _ScoreReranker:
        is_configured = True

        def __init__(self, score_map: dict[str, float]) -> None:
            self.score_map = score_map

        async def rerank(
            self,
            query: str,
            documents: list[str],
            top_n: int,
        ) -> RerankOutcome:
            items: list[RerankItem] = []
            for idx, doc in enumerate(documents):
                score = 0.05
                for needle, value in self.score_map.items():
                    if needle in doc:
                        score = value
                        break
                items.append(RerankItem(index=idx, score=score))
            items.sort(key=lambda item: -item.score)
            return RerankOutcome(
                items=items[:top_n],
                metadata=CallMetadata(provider="fake", model="fake", latency_ms=1),
            )

    index = BM25Index()
    index.load_entries(
        [],
        [
            Bm25NoticeEntry(
                chunk_id=11,
                notice_id=11,
                title="2024年缓考申请表模板通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="缓考申请表模板与办理流程归档。",
                source_url="https://jwc.zufe.edu.cn/archive-high.htm",
                publish_date="2024-05-10",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=12,
                notice_id=12,
                title="2024年无关缓考补充说明",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="缓考考场安排。",
                source_url="https://jwc.zufe.edu.cn/archive-low.htm",
                publish_date="2024-05-12",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=13,
                notice_id=13,
                title="长期有效缓考办理指南",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="长期有效的成绩单办理流程。",
                source_url="https://jwc.zufe.edu.cn/keep-active.htm",
                publish_date="2022-03-01",
                fetched_at=None,
                is_expired=True,
                keep_forever=True,
            ),
        ],
    )

    async with db_factory() as session:
        # 场景 1：流程/模板类问题，活跃通知无命中 -> 触发归档兜底，仅保留高相关归档（>=0.5）。
        retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"缓考申请表模板": 0.82, "考场安排": 0.25}),
            deepseek=None,
            bm25=index,
        )
        process_slots = extract_slots("缓考申请表模板怎么下载")
        candidates, trace = await retriever._retrieve_notices(
            "缓考申请表模板怎么下载",
            None,
            slots=process_slots,
            include_expired=False,
        )
        assert trace["archive_fallback_triggered"] is True
        assert [c.notice_id for c in candidates] == [11]
        assert candidates[0].is_expired is True
        block = candidates[0].to_evidence(1).to_prompt_block()
        assert "2024年" in block
        assert "该通知已归入往期归档，请以教务处最新通知为准" in block

        # 场景 2：长期有效通知已有高置信度命中 -> 不触发归档兜底。
        active_hit_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"长期有效的成绩单办理流程": 0.78, "缓考申请表模板": 0.9}),
            deepseek=None,
            bm25=index,
        )
        active_candidates, active_trace = await active_hit_retriever._retrieve_notices(
            "成绩单办理流程是什么",
            None,
            slots=extract_slots("成绩单办理流程是什么"),
            include_expired=False,
        )
        assert active_trace["archive_fallback_triggered"] is False
        assert [c.notice_id for c in active_candidates] == [13]
        assert active_candidates[0].is_expired is False

        # 场景 3：纯政策问答（非流程/模板/通知类诉求）-> 不触发归档兜底。
        policy_slots = QuerySlots(intent="policy_qa", include_historical_notices=False)
        policy_candidates, policy_trace = await retriever._retrieve_notices(
            "缓考资格定义",
            None,
            slots=policy_slots,
            include_expired=False,
        )
        assert policy_trace["archive_fallback_triggered"] is False
        assert policy_candidates == []


@pytest.mark.asyncio
async def test_archive_fallback_tightened_boundaries_and_policy_suppression(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.state import EVIDENCE_PRIORITY_BROAD
    from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
    from app.services.retrieval.bm25_index import (
        BM25Index,
        Bm25NoticeEntry,
        Bm25PolicyEntry,
    )
    from app.services.retrieval.hybrid_retriever import (
        ARCHIVE_FALLBACK_MAX_CANDIDATES,
        ARCHIVE_FALLBACK_MIN_BM25_SCORE,
        ARCHIVE_FALLBACK_MIN_RERANK_SCORE,
        ARCHIVE_FALLBACK_MIN_VECTOR_SCORE,
        _filter_degraded_archive_candidates,
    )
    from app.services.retrieval.types import RetrievalCandidate

    assert ARCHIVE_FALLBACK_MIN_RERANK_SCORE == 0.6
    assert ARCHIVE_FALLBACK_MIN_VECTOR_SCORE == 0.65
    assert ARCHIVE_FALLBACK_MAX_CANDIDATES == 2

    class _ScoreReranker:
        is_configured = True

        def __init__(self, score_map: dict[str, float]) -> None:
            self.score_map = score_map

        async def rerank(
            self,
            query: str,
            documents: list[str],
            top_n: int,
        ) -> RerankOutcome:
            items: list[RerankItem] = []
            for idx, doc in enumerate(documents):
                score = 0.05
                for needle, value in self.score_map.items():
                    if needle in doc:
                        score = value
                        break
                items.append(RerankItem(index=idx, score=score))
            items.sort(key=lambda item: -item.score)
            return RerankOutcome(
                items=items[:top_n],
                metadata=CallMetadata(provider="fake", model="fake", latency_ms=1),
            )

    index = BM25Index()
    index.load_entries(
        [
            Bm25PolicyEntry(
                chunk_id=101,
                document_id=1,
                title="浙江财经大学本科生缓考管理办法",
                doc_number="浙财大〔2026〕311号",
                clause_number="第二十八条",
                section_title=None,
                content="缓考办理流程与申请材料规定。",
                status="effective",
                source_url="https://open.zufe.edu.cn/311.pdf",
                source_portal="open",
            ),
            # BM25Okapi 对单文档全命中词的 IDF 为负，补充无关文档以模拟真实多文档语料。
            Bm25PolicyEntry(
                chunk_id=102,
                document_id=2,
                title="浙江财经大学公寓管理办法",
                doc_number="浙财大〔2025〕10号",
                clause_number="第一条",
                section_title=None,
                content="宿舍卫生与安全管理规定。",
                status="effective",
                source_url="https://open.zufe.edu.cn/10.pdf",
                source_portal="open",
            ),
            Bm25PolicyEntry(
                chunk_id=103,
                document_id=3,
                title="浙江财经大学学籍管理实施细则",
                doc_number="浙财大〔2025〕20号",
                clause_number="第三条",
                section_title=None,
                content="新生入学资格复查要求。",
                status="effective",
                source_url="https://open.zufe.edu.cn/20.pdf",
                source_portal="open",
            ),
        ],
        [
            Bm25NoticeEntry(
                chunk_id=201,
                notice_id=21,
                title="2024年缓考办理流程通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="往期缓考办理流程与申请材料归档。",
                source_url="https://jwc.zufe.edu.cn/arch-21.htm",
                publish_date="2024-05-10",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=202,
                notice_id=22,
                title="2026年缓考弱相关安排",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="本学期缓考考场安排说明。",
                source_url="https://jwc.zufe.edu.cn/active-22.htm",
                publish_date="2026-12-01",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=203,
                notice_id=23,
                title="2026年寒假放假安排通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="宿舍封校与值班安排说明。",
                source_url="https://jwc.zufe.edu.cn/active-23.htm",
                publish_date="2026-12-10",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=204,
                notice_id=24,
                title="2024年奖学金公示归档",
                section_title=None,
                source_portal="xsgl",
                notice_type="notice",
                content="国家奖学金评审公示名单。",
                source_url="https://xsgl.zufe.edu.cn/arch-24.htm",
                publish_date="2024-10-10",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=205,
                notice_id=25,
                title="2026年校园文化节公告",
                section_title=None,
                source_portal="xsgl",
                notice_type="notice",
                content="艺术展演报名方式与场地。",
                source_url="https://xsgl.zufe.edu.cn/active-25.htm",
                publish_date="2026-11-15",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
        ],
    )

    async with db_factory() as session:
        # 1. 正式政策高分命中（0.85 >= 0.60）时，retrieve() 抑制往期归档兜底
        policy_strong_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker(
                {"缓考办理流程与申请材料规定": 0.85, "往期缓考办理流程": 0.9}
            ),
            deepseek=None,
            bm25=index,
        )
        bundle = await policy_strong_retriever.retrieve(
            "缓考办理流程是什么",
            extract_slots("缓考办理流程是什么"),
            VersionContext(valid_doc_ids=[1]),
        )
        assert bundle.policy_evidence
        assert bundle.trace["notices"]["archive_fallback_suppressed_by_policy"] is True
        assert bundle.trace["notices"]["archive_fallback_triggered"] is False
        assert bundle.notice_evidence == []

        # 2. 本学期/今年/校历查询禁止触发往期归档兜底
        high_arch_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"往期缓考办理流程": 0.95}),
            deepseek=None,
            bm25=index,
        )
        for q, ntype in (
            ("本学期缓考通知什么时候发", None),
            ("今年缓考办理流程通知", None),
            ("缓考校历时间安排", "calendar"),
        ):
            _, t = await high_arch_retriever._retrieve_notices(
                q,
                None,
                slots=extract_slots(q),
                include_expired=False,
                notice_type=ntype,
            )
            assert t["archive_fallback_triggered"] is False, q

        # 3. 临界低分归档（0.52 < 0.60）被拦截
        borderline_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"往期缓考办理流程": 0.52}),
            deepseek=None,
            bm25=index,
        )
        border_cands, border_trace = await borderline_retriever._retrieve_notices(
            "缓考申请表模板怎么下载",
            None,
            slots=extract_slots("缓考申请表模板怎么下载"),
            include_expired=False,
        )
        assert border_trace["archive_fallback_triggered"] is False
        assert border_cands == []

        # 4. 活跃通道存在弱命中（0.30）时，归档候选（0.48 / 0.45 均低于 0.60；且 0.62 低于 0.30+0.2=0.50? max(0.6,0.5)=0.6）
        # 使用 active=0.34 -> 需 >= 0.60；再测 active=0.45 时 _has_high_confidence_notice_hit 直接阻止兜底
        weak_active_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"本学期缓考考场安排": 0.30, "往期缓考办理流程": 0.58}),
            deepseek=None,
            bm25=index,
        )
        weak_cands, weak_trace = await weak_active_retriever._retrieve_notices(
            "缓考安排通知",
            None,
            slots=extract_slots("缓考安排通知"),
            include_expired=False,
        )
        assert weak_trace["archive_fallback_triggered"] is False
        assert [c.notice_id for c in weak_cands] == [22]

        # 5. 无精排降级分支：过滤弱 BM25(<2.0) 与低向量(<0.65)，保留高分通知的首段补全切片
        degraded_candidates = [
            RetrievalCandidate(
                key="notice_chunk:1",
                source_type="时效通知",
                content="首段补全",
                doc_title="强命中归档通知",
                notice_id=90,
                notice_chunk_id=1,
                bm25_score=None,
                vector_score=None,
                is_expired=True,
            ),
            RetrievalCandidate(
                key="notice_chunk:2",
                source_type="时效通知",
                content="正文命中",
                doc_title="强命中归档通知",
                notice_id=90,
                notice_chunk_id=2,
                bm25_score=ARCHIVE_FALLBACK_MIN_BM25_SCORE + 0.5,
                vector_score=0.2,
                is_expired=True,
            ),
            RetrievalCandidate(
                key="notice_chunk:3",
                source_type="时效通知",
                content="弱命中归档",
                doc_title="弱命中归档通知",
                notice_id=91,
                notice_chunk_id=3,
                bm25_score=0.8,
                vector_score=0.5,
                is_expired=True,
            ),
        ]
        filtered = _filter_degraded_archive_candidates(degraded_candidates)
        assert [c.notice_chunk_id for c in filtered] == [1, 2]

        # 6. G3 search_notices_and_calendar(only_active=True) 在证据池已有高分正式政策或含“本学期”时抑制兜底
        registry = build_default_registry()
        ctx = ToolContext(
            db=session,
            retriever=high_arch_retriever,
            version_resolver=VersionResolver(),
        )
        state_with_policy = AgentState(
            question="缓考办理流程是什么",
            slots=QuerySlots(intent="process_query"),
        )
        state_with_policy.add_evidence(
            [
                Evidence(
                    index=1,
                    source_type="正式政策",
                    content="缓考办理流程与申请材料规定。",
                    doc_title="浙江财经大学本科生缓考管理办法",
                    score=0.88,
                )
            ],
            priority=EVIDENCE_PRIORITY_BROAD,
            source_tool="search_policy",
        )
        res_suppressed = await registry.execute(
            "search_notices_and_calendar",
            {"query": "缓考办理流程", "only_active": True},
            state=state_with_policy,
            context=ctx,
        )
        assert res_suppressed.data["trace"]["notices"][
            "archive_fallback_suppressed_by_policy"
        ] is True

        state_current_term = AgentState(
            question="本学期缓考办理流程通知",
            slots=QuerySlots(intent="notice_query"),
        )
        res_term = await registry.execute(
            "search_notices_and_calendar",
            {"query": "缓考办理流程", "only_active": True},
            state=state_current_term,
            context=ctx,
        )
        assert res_term.data["trace"]["notices"][
            "archive_fallback_suppressed_by_policy"
        ] is True
