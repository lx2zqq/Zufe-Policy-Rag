"""AUTO 路由、零证据升级与 API 默认模式回归测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import test_agent_and_api as api_helpers
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.v1.qa import _request_mode
from app.schemas.qa import AskRequest
from app.services.qa import pipelines
from app.services.qa.ablation import resolve_mode
from app.services.qa.pipelines import PipelineHooks, PipelineOutcome, execute_auto
from app.services.qa.router import (
    ROUTE_ESCALATED_SUMMARY,
    ROUTE_STANDARD_SUMMARY,
    RouteDecision,
    format_route_display_summary,
    route_query,
)
from app.services.qa.service import QAService
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import Evidence, QuerySlots, RetrievalBundle, VersionContext

# 复用 Phase 4 测试的离线语料与脚本化模型，避免重复搭建 API 夹具。
api_db = api_helpers.api_db


def _slots(question: str, student_type: str | None = None) -> QuerySlots:
    return extract_slots(question, student_type_hint=student_type)


def _evidence() -> Evidence:
    return Evidence(
        index=1,
        source_type="正式政策",
        content="第十二条 申请条件。",
        doc_title="浙江财经大学本科学生奖学金评审办法",
        clause_number="第十二条",
        doc_id=1,
        chunk_id=1,
    )


@pytest.mark.parametrize(
    "question, student_type",
    [
        ("本科生奖学金申请条件是什么？", "本科生"),
        ("2026-2027学年第一学期校历怎么安排？", None),
    ],
)
def test_high_frequency_queries_route_to_g2(
    question: str,
    student_type: str | None,
) -> None:
    decision = route_query(question, _slots(question, student_type))
    assert decision.target_mode == "G2"
    assert decision.escalated_from_g2 is False
    assert decision.to_trace()["target_mode"] == "G2"


def test_version_compare_intent_routes_to_g3() -> None:
    question = "勤工助学管理办法新旧版本有什么区别？"
    decision = route_query(question, _slots(question))
    assert decision.target_mode == "G3"
    assert any("compare_policy_versions" in reason for reason in decision.reasons)


def test_process_intent_routes_to_g3() -> None:
    question = "本科生缓考怎么申请，需要什么材料？"
    decision = route_query(question, _slots(question, "本科生"))
    assert decision.target_mode == "G3"
    assert any("get_process_checklist" in reason for reason in decision.reasons)


def test_multi_document_and_clause_locators_route_to_g3() -> None:
    multi_document = (
        "《浙江财经大学本科学生奖学金评定办法》与"
        "《浙江财经大学研究生学业奖学金管理办法》的申请条件分别是什么？"
    )
    clause_locator = "《浙江财经大学本科学生勤工助学管理办法》第十二条原文是什么？"
    assert route_query(multi_document, _slots(multi_document)).target_mode == "G3"
    assert route_query(clause_locator, _slots(clause_locator, "本科生")).target_mode == "G3"


@pytest.mark.parametrize(
    "hint",
    ["区别", "对比", "差异", "同时满足", "兼得", "冲突", "哪份文件"],
)
def test_multi_file_hints_route_to_g3(hint: str) -> None:
    question = f"本科生转专业和研究生转专业有什么{hint}？"
    decision = route_query(question, _slots(question, "本科生"))
    assert decision.target_mode == "G3"


def test_multiturn_reference_routes_to_g3() -> None:
    prior_context = [
        {"role": "user", "content": "硕士研究生奖学金申请条件是什么？"},
        {"role": "assistant", "content": "需满足学业成绩与综合测评条件。"},
    ]
    decision = route_query(
        "那博士呢？",
        _slots("那博士呢？"),
        prior_context=prior_context,
    )
    assert decision.target_mode == "G3"
    assert any("多轮" in reason for reason in decision.reasons)


def test_long_multiturn_question_without_reference_stays_g2() -> None:
    prior_context = [{"role": "user", "content": "前一个问题"}]
    question = (
        "请问学校对于本科生参加学科竞赛获奖后的综合测评加分"
        "具体是如何规定的"
    )
    decision = route_query(question, _slots(question), prior_context=prior_context)
    assert decision.target_mode == "G2"


@pytest.mark.parametrize(
    "question",
    [
        "奖学金申请条件是什么？",
        "推免需要满足哪些条件？",
        "学籍信息在哪里查询？",
        "毕业学分要求是多少？",
    ],
)
def test_missing_identity_slot_routes_to_g3(question: str) -> None:
    decision = route_query(question, _slots(question))
    assert decision.target_mode == "G3"
    assert any("身份槽位" in reason for reason in decision.reasons)


def test_clarification_asked_suppresses_identity_escalation() -> None:
    question = "奖学金申请条件是什么？"
    decision = route_query(question, _slots(question), clarification_asked=True)
    assert decision.target_mode == "G2"


@pytest.mark.parametrize("keyword", ["近年来", "近几年", "近三年", "往届"])
def test_historical_time_keywords_mark_historical_notice_slot(keyword: str) -> None:
    slots = _slots(f"{keyword}转专业有什么要求？")
    assert slots.include_historical_notices is True


def test_admission_stats_query_routes_to_g3_only_with_web_search() -> None:
    question = "近年来信智学院的招生情况"
    slots = _slots(question)
    assert slots.include_historical_notices is True

    enabled = route_query(question, slots, web_search_available=True)
    disabled = route_query(question, slots, web_search_available=False)
    assert enabled.target_mode == "G3"
    assert disabled.target_mode == "G2"

    summary = format_route_display_summary(enabled)
    assert summary
    for term in (
        "G0",
        "G1",
        "G2",
        "G3",
        "Agent",
        "Planner",
        "槽位",
        "compare_policy_versions",
    ):
        assert term not in summary
    assert "历史信息" in summary or "招生录取" in summary


@pytest.mark.parametrize(
    "question",
    [
        "去年信智学院的招生情况",
        "往年转专业通知在哪里看",
        "近三年录取分数线是多少？",
        "2026年浙江省投档线是多少？",
        "学校今年招生人数是多少？",
    ],
)
def test_web_search_enabled_escalates_historical_and_admission_queries(
    question: str,
) -> None:
    slots = _slots(question)
    enabled = route_query(question, slots, web_search_available=True)
    disabled = route_query(question, slots, web_search_available=False)
    assert enabled.target_mode == "G3"
    assert disabled.target_mode == "G2"


@pytest.mark.parametrize(
    ("question", "student_type"),
    [
        ("本科生奖学金申请条件是什么？", "本科生"),
        ("2026-2027学年第一学期校历怎么安排？", None),
    ],
)
def test_web_search_enabled_keeps_unrelated_queries_on_g2(
    question: str,
    student_type: str | None,
) -> None:
    decision = route_query(
        question,
        _slots(question, student_type),
        web_search_available=True,
    )
    assert decision.target_mode == "G2"


@pytest.mark.asyncio
async def test_auto_route_receives_official_web_availability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    g3_calls: list[str] = []

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        g3_calls.append("G3")
        return PipelineOutcome(
            answer="回答[1]。",
            evidence=[_evidence()],
            trace={"mode": "G3"},
        )

    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    monkeypatch.setattr(settings, "official_web_search_enabled", True)
    monkeypatch.setattr(settings, "official_web_search_api_key", "test-key")
    monkeypatch.setattr(settings, "official_web_search_provider", "tavily")
    question = "近年来信智学院的招生情况"

    outcome = await execute_auto(
        SimpleNamespace(disable_web_search=False),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=False,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert g3_calls == ["G3"]
    assert outcome.trace["routing"]["target_mode"] == "G3"


def test_resolve_mode_accepts_auto() -> None:
    resolved = resolve_mode("AUTO")
    assert resolved.execution_mode == "AUTO"
    assert resolved.requested_mode == "AUTO"
    assert resolved.ablation.name is None


def test_request_mode_defaults_students_to_auto_and_allows_admin_override() -> None:
    payload = AskRequest(question="奖学金申请条件是什么？")
    assert payload.mode == "AUTO"
    assert _request_mode(payload, SimpleNamespace(role="student")) == ("AUTO", None)
    admin_payload = AskRequest(question="奖学金申请条件是什么？", mode="G1")
    assert _request_mode(admin_payload, SimpleNamespace(role="admin")) == ("G1", None)


@pytest.mark.asyncio
async def test_auto_escalates_g2_zero_evidence_to_g3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool | None]] = []
    g2_outcome = PipelineOutcome(
        answer="G2 无证据",
        trace={"mode": "G2", "retrieval": {"mode": "fake"}},
    )
    g3_outcome = PipelineOutcome(
        answer="G3 回答[1]。",
        evidence=[_evidence()],
        trace={"mode": "G3"},
    )

    async def fake_g2(*_: Any, **__: Any) -> PipelineOutcome:
        calls.append(("G2", None))
        return g2_outcome

    async def fake_g3(*_: Any, **kwargs: Any) -> PipelineOutcome:
        calls.append(("G3", kwargs.get("allow_fallback_to_g2")))
        assert kwargs.get("allow_fallback_to_g2") is False
        return g3_outcome

    monkeypatch.setattr(pipelines, "execute_g2", fake_g2)
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    trace_events: list[dict[str, Any]] = []

    async def on_trace(data: dict[str, Any]) -> None:
        trace_events.append(data)

    question = "冷门辅修政策是什么？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=True,
        prior_context=[],
        hooks=PipelineHooks(on_trace=on_trace),
        stream_tokens=False,
    )

    assert calls == [("G2", None), ("G3", False)]
    assert outcome is g3_outcome
    assert outcome.trace["mode"] == "G3"
    assert outcome.trace["routing"]["target_mode"] == "G2"
    assert outcome.trace["routing"]["escalated_from_g2"] is True
    assert outcome.trace["auto_escalation"]["used_g3"] is True
    assert any(
        event["stage"] == "routing" and event["status"] == "escalated"
        for event in trace_events
    )


@pytest.mark.asyncio
async def test_auto_g3_failure_reuses_g2_without_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    g2_outcome = PipelineOutcome(
        answer="G2 无证据",
        trace={"mode": "G2", "retrieval": {"mode": "fake"}},
    )

    async def fake_g2(*_: Any, **__: Any) -> PipelineOutcome:
        calls.append("G2")
        return g2_outcome

    async def fake_g3(*_: Any, **kwargs: Any) -> PipelineOutcome:
        calls.append("G3")
        assert kwargs.get("allow_fallback_to_g2") is False
        # 模拟 G3 回退被抑制后仍无证据。
        return PipelineOutcome(answer="G3 无证据", trace={"mode": "G3"})

    monkeypatch.setattr(pipelines, "execute_g2", fake_g2)
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    question = "冷门辅修政策是什么？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=True,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert calls == ["G2", "G3"]
    assert outcome is g2_outcome
    assert outcome.trace["mode"] == "G2"
    assert outcome.trace["routing"]["escalated_from_g2"] is True
    assert outcome.trace["auto_escalation"]["used_g3"] is False


@pytest.mark.asyncio
async def test_auto_g3_exception_reuses_g2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    g2_outcome = PipelineOutcome(
        answer="G2 无证据",
        trace={"mode": "G2", "retrieval": {"mode": "fake"}},
    )

    async def fake_g2(*_: Any, **__: Any) -> PipelineOutcome:
        calls.append("G2")
        return g2_outcome

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        calls.append("G3")
        raise RuntimeError("G3 unavailable")

    monkeypatch.setattr(pipelines, "execute_g2", fake_g2)
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    question = "冷门辅修政策是什么？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=True,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert calls == ["G2", "G3"]
    assert outcome is g2_outcome
    assert outcome.trace["auto_escalation"]["used_g3"] is False


@pytest.mark.asyncio
async def test_auto_skips_escalation_when_g2_has_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g2_outcome = PipelineOutcome(answer="G2 回答", evidence=[_evidence()], trace={"mode": "G2"})

    async def fake_g2(*_: Any, **__: Any) -> PipelineOutcome:
        return g2_outcome

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        raise AssertionError("G2 有证据时不应升级 G3")

    monkeypatch.setattr(pipelines, "execute_g2", fake_g2)
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    question = "冷门辅修政策是什么？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=True,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert outcome is g2_outcome
    assert outcome.trace["routing"]["escalated_from_g2"] is False


@pytest.mark.asyncio
async def test_auto_skips_escalation_on_retrieval_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g2_outcome = PipelineOutcome(
        answer="检索服务异常",
        trace={"mode": "G2", "retrieval": {"error": "vector unavailable"}},
    )

    async def fake_g2(*_: Any, **__: Any) -> PipelineOutcome:
        return g2_outcome

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        raise AssertionError("检索服务异常时不应升级 G3")

    monkeypatch.setattr(pipelines, "execute_g2", fake_g2)
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    question = "冷门辅修政策是什么？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=True,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert outcome is g2_outcome
    assert outcome.trace["routing"]["escalated_from_g2"] is False


@pytest.mark.asyncio
async def test_auto_direct_g3_fallback_records_g2_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        return PipelineOutcome(
            answer="G2 兜底回答",
            trace={"mode": "G2"},
            fallback_to_g2=True,
        )

    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    question = "勤工助学管理办法新旧版本有什么区别？"
    outcome = await execute_auto(
        SimpleNamespace(),
        None,  # type: ignore[arg-type]
        question=question,
        slots=_slots(question),
        clarification_asked=False,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
    )

    assert outcome.trace["routing"]["target_mode"] == "G3"
    assert outcome.trace["auto_execution_mode"] == "G2"


@pytest.mark.asyncio
async def test_auto_g3_fallback_persists_actual_g2_mode(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(api_db)
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(
            ["not json", "still not json", "2020版已废止[1]。"]
        ),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory(
            [api_helpers._policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    async with api_db() as session:
        result = await service.ask(
            session,
            question="勤工助学管理办法新旧版本有什么区别？",
            mode="AUTO",
            student_type="本科生",
            user_id=1,
        )

    assert result.mode == "G2"
    assert result.trace["requested_mode"] == "AUTO"
    assert result.trace["execution_mode"] == "G2"
    assert result.trace["routing"]["target_mode"] == "G3"
    assert result.trace["fallback_to_g2"] is True


@pytest.mark.asyncio
async def test_student_ask_defaults_to_auto_and_executes_g2(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(api_db)
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(["奖学金申请应当满足学业成绩条件[1]。"]),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory(
            [api_helpers._policy_evidence(ids["active"], chunk_id=1)],
            [],
            [],
        ),
    )
    state = {"user": api_helpers._user(1)}
    async with api_helpers._api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/ask",
            json={
                "question": "奖学金申请条件是什么？",
                "student_type": "本科生",
            },
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "G2"
    assert body["trace"]["requested_mode"] == "AUTO"
    assert body["trace"]["execution_mode"] == "G2"
    assert body["trace"]["routing"]["target_mode"] == "G2"


@pytest.mark.asyncio
async def test_student_stream_defaults_to_auto_and_executes_g3(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(api_db)
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(api_helpers._g3_planner_responses()),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory(
            [api_helpers._policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    state = {"user": api_helpers._user(1)}
    async with api_helpers._api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学 2020 版与 2022 版有什么区别？",
                "student_type": "本科生",
            },
        )

    assert response.status_code == 200
    events = api_helpers._parse_sse(response.text)
    routing_events = [
        data
        for name, data in events
        if name == "trace" and data.get("stage") == "routing"
    ]
    assert routing_events
    assert routing_events[0]["requested_mode"] == "AUTO"
    assert routing_events[0]["target_mode"] == "G3"
    assert events[-1][0] == "done"
    assert events[-1][1]["mode"] == "G3"


def test_eval_dry_run_supports_auto_routing() -> None:
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from eval.metrics import summarize_mode
    from eval.run_eval import parse_modes, predict_dry_run

    assert parse_modes("AUTO,G2") == ["AUTO", "G2"]
    record = {
        "id": "auto_001",
        "question": "新旧版本有什么区别？",
        "category": "版本冲突题",
        "is_answerable": True,
        "gold_answer": "新版调整了申请条件。",
        "gold_doc_ids": [1],
        "gold_notice_ids": [],
        "gold_clauses": ["第一条"],
        "expected_source_type": "正式政策",
    }
    prediction = predict_dry_run(record, "AUTO", 42)
    assert prediction["trace"]["requested_mode"] == "AUTO"
    assert prediction["trace"]["execution_mode"] == "G3"
    assert prediction["trace"]["routing"]["target_mode"] == "G3"
    metrics = summarize_mode([prediction], [record])
    assert metrics["routing_g3_rate"] == 1.0
    assert metrics["routing_escalation_count"] == 0

    unanswerable = {
        **record,
        "id": "auto_002",
        "question": "学校是否设有校外教学点？",
        "category": "不可回答题",
        "is_answerable": False,
        "gold_doc_ids": [],
        "gold_clauses": [],
    }
    prediction = predict_dry_run(unanswerable, "AUTO", 42)
    assert prediction["trace"]["execution_mode"] == "G2"
    assert prediction["trace"]["routing"]["escalated_from_g2"] is True


def test_route_display_summary_is_plain_chinese() -> None:
    forbidden = (
        "G0",
        "G1",
        "G2",
        "G3",
        "快路径",
        "未命中复杂定位信号",
        "compare_policy_versions",
        "get_process_checklist",
        "Agent",
        "Planner",
        "槽位",
    )
    standard = route_query("2026-2027学年第一学期校历怎么安排？", _slots("2026-2027学年第一学期校历怎么安排？"))
    standard_text = format_route_display_summary(standard)
    assert standard_text == ROUTE_STANDARD_SUMMARY
    for term in forbidden:
        assert term not in standard_text

    cases = [
        ("勤工助学管理办法新旧版本有什么区别？", "本科生", None),
        ("《浙江财经大学本科学生勤工助学管理办法》第十二条原文是什么？", "本科生", None),
        ("本科生缓考怎么申请，需要什么材料？", "本科生", None),
        ("那博士呢？", None, [{"role": "user", "content": "硕士研究生奖学金申请条件是什么？"}]),
        ("奖学金申请条件是什么？", None, None),
    ]
    for question, student_type, prior in cases:
        decision = route_query(
            question,
            _slots(question, student_type),
            prior_context=prior,
        )
        summary = format_route_display_summary(decision)
        assert summary
        for term in forbidden:
            assert term not in summary

    escalated = RouteDecision(
        target_mode="G2",
        reasons=["G2 零证据触发低置信度升级"],
        escalated_from_g2=True,
    )
    assert format_route_display_summary(escalated) == ROUTE_ESCALATED_SUMMARY


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("Planner 模型不可用", "规划服务暂不可用"),
        ("Planner 连续 2 次输出非法 JSON", "规划输出格式异常"),
        ("工具参数连续校验失败", "检索参数异常"),
        ("工具连续执行失败", "检索调用异常"),
        ("达到最大步数且未收集到有效证据", "未定位到足够依据"),
        ("Agent 未收集到可用于回答的证据", "未定位到足够依据"),
    ],
)
def test_fallback_display_reason_is_plain_chinese(reason: str, expected: str) -> None:
    display = pipelines._format_fallback_display_reason(reason)

    assert display == expected
    for term in ("Planner", "Agent", "JSON", "G2", "G3"):
        assert term not in display


@pytest.mark.asyncio
async def test_stream_and_session_history_share_unified_trace_steps(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(api_db)
    notice = api_helpers._notice_evidence(ids["active_notice"])
    notice.index = 1
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(["秋季学期报到时间见校历[1]。"]),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory([], [notice], []),
    )
    state = {"user": api_helpers._user(1, "admin")}
    async with api_helpers._api_client(api_db, state, qa_service=service) as client:
        stream_resp = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "2026-2027学年第一学期校历怎么安排？",
                "mode": "AUTO",
                "student_type": "本科生",
            },
        )
        assert stream_resp.status_code == 200
        events = api_helpers._parse_sse(stream_resp.text)
        trace_events = [data for name, data in events if name == "trace"]
        done = events[-1][1]
        session_id = done["session_id"]
        assert session_id is not None

        assert all(ev.get("stage") != "prepare" for ev in trace_events)
        version_events = [ev for ev in trace_events if ev.get("stage") == "version"]
        assert version_events
        assert version_events[0]["summary"].startswith("按当前身份筛定现行政策范围（")
        assert "版本冲突：" not in version_events[0]["summary"]
        assert "有效文档" not in version_events[0]["summary"]

        retrieval_events = [ev for ev in trace_events if ev.get("stage") == "retrieval"]
        assert retrieval_events
        assert retrieval_events[0]["summary"] == "检索到候选通知 1 条"

        citation_events = [ev for ev in trace_events if ev.get("stage") == "citation_check"]
        assert citation_events
        assert citation_events[0]["status"] == "completed"
        assert "已核验 1 条原文引用" in citation_events[0]["summary"]

        history_resp = await client.get(f"/api/v1/qa/sessions/{session_id}")
        assert history_resp.status_code == 200
        history_steps = history_resp.json()["records"][-1]["trace"]["steps"]
        assert len(history_steps) == len(trace_events)
        for live_ev, persisted in zip(trace_events, history_steps, strict=True):
            assert persisted["stage"] == live_ev["stage"]
            assert persisted["title"] == live_ev["title"]
            assert persisted["status"] == live_ev["status"]
            assert persisted["summary"] == live_ev["summary"]


@pytest.mark.asyncio
async def test_step_elapsed_ms_measures_individual_step_duration() -> None:
    import asyncio

    class SlowVersionResolver:
        async def resolve(self, *_args: Any, **_kwargs: Any) -> VersionContext:
            await asyncio.sleep(0.06)
            return VersionContext(valid_doc_ids=[1])

    class FastRetriever:
        async def retrieve(self, *_args: Any, **_kwargs: Any) -> RetrievalBundle:
            return RetrievalBundle(
                policy_evidence=[_evidence()],
                trace={"mode": "fast"},
            )

    class FakeDb:
        async def scalars(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            return []

    host = SimpleNamespace(
        deepseek=api_helpers.ScriptedDeepSeek(["奖学金申请应当满足学业成绩条件[1]。"]),
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=lambda *_a, **_kw: FastRetriever(),
        version_resolver=SlowVersionResolver(),
        registry_factory=lambda: None,
        agent_max_steps=4,
    )
    outcome = await pipelines.execute_g2(
        host,  # type: ignore[arg-type]
        FakeDb(),  # type: ignore[arg-type]
        "奖学金申请条件是什么？",
        _slots("奖学金申请条件是什么？", "本科生"),
        hooks=None,
        stream_tokens=False,
    )
    steps_by_stage = {step["stage"]: step for step in outcome.trace["steps"]}
    assert steps_by_stage["version"]["elapsed_ms"] >= 45
    assert steps_by_stage["retrieval"]["elapsed_ms"] < steps_by_stage["version"]["elapsed_ms"]


@pytest.mark.asyncio
async def test_planner_executor_trace_summaries_are_plain_chinese(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    import json

    from app.services.agent.planner_executor import PlannerExecutor
    from app.services.agent.state import AgentState
    from app.services.agent.tools import ToolContext, build_default_registry
    from app.services.retrieval.version_resolver import VersionResolver

    class FailingDeepSeek:
        async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("llm down")

    def _assert_plain_chinese(result: Any) -> None:
        forbidden = ("Planner", "Agent", "JSON", "Schema", "G2", "G3", "  ")
        for step in result.state.trace_steps:
            assert step.summary
            for term in forbidden:
                assert term not in step.summary, (term, step.summary)
        if result.fallback_reason:
            for term in forbidden:
                assert term not in result.fallback_reason, (term, result.fallback_reason)

    ids = await api_helpers._seed_corpus(api_db)
    registry = build_default_registry()
    async with api_db() as session:
        context = ToolContext(
            db=session,
            retriever=api_helpers.FakeRetriever(
                [api_helpers._policy_evidence(ids["old"], chunk_id=3)], [], []
            ),
            version_resolver=VersionResolver(),
        )

        # 1. 正常检索后 final 结束
        final_res = await PlannerExecutor(
            deepseek=api_helpers.ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "检索政策",
                            "action": "tool",
                            "tool_name": "search_policy",
                            "tool_args": {"query": "勤工助学", "top_k": 3},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "thought": "依据足够",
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
            AgentState(question="勤工助学", slots=_slots("勤工助学", "本科生")),
            context=context,
        )
        _assert_plain_chinese(final_res)
        assert final_res.state.trace_steps[-1].summary == "已收集足够依据，准备生成回答"

        # 2. LLM 调用异常
        llm_err_res = await PlannerExecutor(
            deepseek=FailingDeepSeek(),
            registry=registry,
        ).run(
            AgentState(question="勤工助学", slots=_slots("勤工助学", "本科生")),
            context=context,
        )
        _assert_plain_chinese(llm_err_res)
        assert llm_err_res.fallback_to_g2 is True
        assert llm_err_res.fallback_reason == "规划服务暂不可用"

        # 3. 连续非法 JSON/Schema
        invalid_json_res = await PlannerExecutor(
            deepseek=api_helpers.ScriptedDeepSeek(["not json", "still not json"]),
            registry=registry,
        ).run(
            AgentState(question="勤工助学", slots=_slots("勤工助学", "本科生")),
            context=context,
        )
        _assert_plain_chinese(invalid_json_res)
        assert invalid_json_res.fallback_to_g2 is True
        assert invalid_json_res.fallback_reason == "规划输出格式异常"

        # 4. 连续工具参数校验失败
        bad_tool_payload = json.dumps(
            {
                "thought": "越界参数",
                "action": "tool",
                "tool_name": "search_policy",
                "tool_args": {"query": "勤工助学", "top_k": 99},
            },
            ensure_ascii=False,
        )
        tool_err_res = await PlannerExecutor(
            deepseek=api_helpers.ScriptedDeepSeek([bad_tool_payload, bad_tool_payload]),
            registry=registry,
        ).run(
            AgentState(question="勤工助学", slots=_slots("勤工助学", "本科生")),
            context=context,
        )
        _assert_plain_chinese(tool_err_res)
        assert tool_err_res.fallback_to_g2 is True
        assert tool_err_res.fallback_reason == "检索参数异常"

        # 5. 直接 final 但无任何证据
        empty_final_res = await PlannerExecutor(
            deepseek=api_helpers.ScriptedDeepSeek(
                [
                    json.dumps(
                        {
                            "thought": "直接结束",
                            "action": "final",
                            "tool_name": None,
                            "tool_args": {},
                        },
                        ensure_ascii=False,
                    )
                ]
            ),
            registry=registry,
        ).run(
            AgentState(question="勤工助学", slots=_slots("勤工助学", "本科生")),
            context=ToolContext(
                db=session,
                retriever=api_helpers.FakeRetriever([], [], []),
                version_resolver=VersionResolver(),
            ),
        )
        _assert_plain_chinese(empty_final_res)
        assert empty_final_res.fallback_to_g2 is True
        assert empty_final_res.fallback_reason == "未收集到可用于回答的依据"


@pytest.mark.asyncio
async def test_auto_g2_zero_evidence_escalates_to_g3_empty_without_fallback_noise(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    import json

    await api_helpers._seed_corpus(api_db)
    calls: list[str] = []
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(
            [
                json.dumps(
                    {
                        "thought": "广域查政策",
                        "action": "tool",
                        "tool_name": "search_policy",
                        "tool_args": {"query": "校园卡收费标准"},
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "thought": "广域查通知",
                        "action": "tool",
                        "tool_name": "search_notices_and_calendar",
                        "tool_args": {"query": "校园卡收费标准"},
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "thought": "无依据结束",
                        "action": "final",
                        "tool_name": None,
                        "tool_args": {},
                    },
                    ensure_ascii=False,
                ),
            ]
        ),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory([], [], calls),
    )
    async with api_db() as session:
        result = await service.ask(
            session,
            question="校园卡收费标准是多少？",
            mode="AUTO",
            student_type="本科生",
            user_id=1,
        )

    assert result.mode == "G2"
    assert result.is_abstained is True
    assert result.trace["routing"]["escalated_from_g2"] is True
    assert result.trace["fallback_to_g2"] is False
    assert result.trace.get("fallback_suppressed") is not True
    assert calls.count("retrieve") == 1
    steps = result.trace["steps"]
    retrieval_steps = [step for step in steps if step.get("stage") == "retrieval"]
    assert retrieval_steps and all(step["status"] == "empty" for step in retrieval_steps)
    tool_steps = [step for step in steps if step.get("phase") == "tool"]
    assert [step["status"] for step in tool_steps] == ["empty", "empty"]
    assert not any(
        step.get("phase") == "fallback"
        or step.get("stage") in {"fallback_to_g2", "fallback_suppressed"}
        for step in steps
    )


@pytest.mark.asyncio
async def test_g3_fallback_stream_event_includes_display_reason(
    api_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(api_db)
    service = QAService(
        deepseek=api_helpers.ScriptedDeepSeek(
            ["not json", "still not json", "2020版已废止[1]。"]
        ),
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory(
            [api_helpers._policy_evidence(ids["old"], chunk_id=3)],
            [],
            [],
        ),
    )
    state = {"user": api_helpers._user(1, "admin")}
    async with api_helpers._api_client(api_db, state, qa_service=service) as client:
        response = await client.post(
            "/api/v1/qa/stream",
            json={
                "question": "勤工助学管理办法新旧版本有什么区别？",
                "mode": "G3",
                "student_type": "本科生",
            },
        )
    assert response.status_code == 200
    events = api_helpers._parse_sse(response.text)
    fallback_events = [
        data
        for name, data in events
        if name == "trace" and data.get("stage") == "fallback_to_g2"
    ]
    assert len(fallback_events) == 1
    assert fallback_events[0]["fallback_reason"] == "规划输出格式异常"


@pytest.mark.parametrize(
    "question",
    [
        "奖学金有多少钱",
        "本科生有哪些奖学金？",
        "各类补助标准是多少？",
        "助学金分几档？",
    ],
)
def test_broad_summary_and_amount_queries_route_to_g3(question: str) -> None:
    decision = route_query(question, _slots(question, "本科生"))
    assert decision.target_mode == "G3"
    assert any("跨条款汇总" in reason for reason in decision.reasons)
    summary = format_route_display_summary(decision)
    assert "汇总" in summary
    for term in ("G0", "G1", "G2", "G3", "Agent", "Planner", "槽位"):
        assert term not in summary


@pytest.mark.parametrize(
    "question",
    [
        "文华奖学金的评选名额和奖励金额分别是多少？",
        "优秀学生一等奖学金的评选比例和奖励金额是多少？",
        "单项奖学金的评选比例和奖励金额是多少？",
        "校级优秀毕业生的评选比例是多少？",
        "校园网的收费标准是多少？",
    ],
)
def test_single_point_fact_and_unanswerable_queries_stay_g2(question: str) -> None:
    decision = route_query(question, _slots(question, "本科生"))
    assert decision.target_mode == "G2"


async def _seed_large_policy_doc(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int]:
    from app.models.policy import PolicyChunk, PolicyDocument

    async with factory() as session:
        doc = PolicyDocument(
            title="浙江财经大学本科学生违纪处分办法",
            source_portal="open",
            category="本科生管理类",
            source_url="https://open.zufe.edu.cn/info/discipline.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="9" * 64,
        )
        session.add(doc)
        await session.flush()
        chunks = [
            PolicyChunk(
                document_id=doc.id,
                clause_number=f"第{idx + 1}条",
                section_title="第一章",
                content=f"第{idx + 1}条 违纪处分相关规定内容。",
                chunk_index=idx,
                metadata_json={},
            )
            for idx in range(15)
        ]
        session.add_all(chunks)
        await session.commit()
        return doc.id, chunks[0].id


@pytest.mark.asyncio
async def test_sparse_g2_hit_on_large_doc_defers_generation_and_escalates(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc_id, chunk_id = await _seed_large_policy_doc(api_db)
    sparse_hit = Evidence(
        index=1,
        source_type="正式政策",
        content="第一条 违纪处分规定。",
        doc_title="浙江财经大学本科学生违纪处分办法",
        clause_number="第一条",
        doc_id=doc_id,
        chunk_id=chunk_id,
    )
    g3_calls: list[bool | None] = []
    streamed_tokens: list[str] = []

    async def fake_g3(*_: Any, **kwargs: Any) -> PipelineOutcome:
        g3_calls.append(kwargs.get("allow_fallback_to_g2"))
        return PipelineOutcome(
            answer="G3 补读回答[1][2][3]。",
            evidence=[
                sparse_hit,
                Evidence(
                    index=2,
                    source_type="正式政策",
                    content="第二条 处分影响。",
                    doc_title="浙江财经大学本科学生违纪处分办法",
                    clause_number="第二条",
                    doc_id=doc_id,
                    chunk_id=chunk_id + 1,
                ),
                Evidence(
                    index=3,
                    source_type="正式政策",
                    content="第三条 处分解除。",
                    doc_title="浙江财经大学本科学生违纪处分办法",
                    clause_number="第三条",
                    doc_id=doc_id,
                    chunk_id=chunk_id + 2,
                ),
            ],
            trace={"mode": "G3"},
        )

    async def on_token(delta: str) -> None:
        streamed_tokens.append(delta)

    deepseek = api_helpers.ScriptedDeepSeek(["不应由 G2 生成。"])
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    host = SimpleNamespace(
        deepseek=deepseek,
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=api_helpers._retriever_factory([sparse_hit], [], []),
        version_resolver=api_helpers.VersionResolver(),
        registry_factory=api_helpers.build_default_registry,
        agent_max_steps=4,
    )
    question = "本科生违纪处分会有什么后果？"
    async with api_db() as session:
        outcome = await execute_auto(
            host,  # type: ignore[arg-type]
            session,
            question=question,
            slots=_slots(question, "本科生"),
            clarification_asked=False,
            prior_context=[],
            hooks=PipelineHooks(on_token=on_token),
            stream_tokens=True,
        )

    assert g3_calls == [False]
    assert deepseek.calls == []
    assert streamed_tokens == []
    assert outcome.trace["routing"]["escalated_from_g2"] is True
    assert outcome.trace["auto_escalation"]["used_g3"] is True
    assert outcome.trace["auto_escalation"]["g2_evidence_count"] == 1
    assert outcome.trace["auto_escalation"]["g3_evidence_count"] == 3
    assert outcome.trace["auto_execution_mode"] == "G3"


@pytest.mark.asyncio
async def test_sparse_g2_escalation_reuses_deferred_g2_when_g3_empty(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc_id, chunk_id = await _seed_large_policy_doc(api_db)
    sparse_hit = Evidence(
        index=1,
        source_type="正式政策",
        content="第一条 违纪处分规定。",
        doc_title="浙江财经大学本科学生违纪处分办法",
        clause_number="第一条",
        doc_id=doc_id,
        chunk_id=chunk_id,
    )
    retriever_calls: list[str] = []

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        return PipelineOutcome(answer="G3 无证据", trace={"mode": "G3"})

    deepseek = api_helpers.ScriptedDeepSeek(["违纪处分规定如下[1]。"])
    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    host = SimpleNamespace(
        deepseek=deepseek,
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=api_helpers._retriever_factory(
            [sparse_hit], [], retriever_calls
        ),
        version_resolver=api_helpers.VersionResolver(),
        registry_factory=api_helpers.build_default_registry,
        agent_max_steps=4,
    )
    question = "本科生违纪处分会有什么后果？"
    async with api_db() as session:
        outcome = await execute_auto(
            host,  # type: ignore[arg-type]
            session,
            question=question,
            slots=_slots(question, "本科生"),
            clarification_asked=False,
            prior_context=[],
            hooks=None,
            stream_tokens=False,
        )

    assert retriever_calls == ["retrieve"]
    assert len(deepseek.calls) == 1
    assert outcome.answer == "违纪处分规定如下[1]。"
    assert len(outcome.citations) == 1
    assert outcome.trace["routing"]["escalated_from_g2"] is True
    assert outcome.trace["auto_escalation"]["used_g3"] is False
    assert outcome.trace["auto_escalation"]["g2_evidence_count"] == 1
    assert outcome.trace["auto_execution_mode"] == "G2"


@pytest.mark.asyncio
async def test_narrow_fact_on_large_doc_skips_sparse_escalation(
    api_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc_id, chunk_id = await _seed_large_policy_doc(api_db)
    sparse_hit = Evidence(
        index=1,
        source_type="正式政策",
        content="第九条 校级优秀毕业生评选比例为10%。",
        doc_title="浙江财经大学本科学生违纪处分办法",
        clause_number="第九条",
        doc_id=doc_id,
        chunk_id=chunk_id,
    )

    async def fake_g3(*_: Any, **__: Any) -> PipelineOutcome:
        raise AssertionError("窄事实单点题不应触发稀疏升级 G3")

    monkeypatch.setattr(pipelines, "execute_g3", fake_g3)
    host = SimpleNamespace(
        deepseek=api_helpers.ScriptedDeepSeek(["评选比例为10%[1]。"]),
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=api_helpers._retriever_factory([sparse_hit], [], []),
        version_resolver=api_helpers.VersionResolver(),
        registry_factory=api_helpers.build_default_registry,
        agent_max_steps=4,
    )
    question = "校级优秀毕业生的评选比例是多少？"
    async with api_db() as session:
        outcome = await execute_auto(
            host,  # type: ignore[arg-type]
            session,
            question=question,
            slots=_slots(question, "本科生"),
            clarification_asked=False,
            prior_context=[],
            hooks=None,
            stream_tokens=False,
        )

    assert outcome.trace["routing"]["escalated_from_g2"] is False
    assert outcome.trace["auto_execution_mode"] == "G2"
