"""Phase 17：拒答判定、机构简称扩展、Planner 结束文案与通知摘要回归测试。"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.services.agent.planner_executor import PlannerExecutor
from app.services.agent.prompts import build_planner_messages
from app.services.agent.schemas import PlannerDecision
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult
from app.services.qa.pipelines import finalize_generated_answer
from app.services.qa.prompts import build_g2_messages
from app.services.qa.service import _looks_like_abstention
from app.services.retrieval.entity_aliases import (
    expand_query_with_aliases,
    extract_entity_aliases,
)
from app.services.retrieval.hybrid_retriever import _expand_query_with_aliases
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)


def _evidence(index: int = 1) -> Evidence:
    return Evidence(
        index=index,
        source_type="正式政策",
        content="2024年浙江省普通类招生计划为120人。",
        doc_title="浙江财经大学本科招生工作管理办法",
        clause_number="第一条",
        doc_id=1,
    )


@pytest.mark.asyncio
async def test_partial_cited_answer_is_not_abstention() -> None:
    answer = (
        "现有证据未包含完整分省统计，以下为部分可确认信息："
        "2024年浙江省普通类招生计划为120人[1]，其他省份请以官方公布为准。"
    )

    assert _looks_like_abstention(answer, has_valid_citations=True) is False

    _, citations, _, _, abstained = await finalize_generated_answer(
        answer,
        [_evidence()],
        [],
        hooks=None,
        stream_tokens=False,
    )
    assert citations
    assert abstained is False


@pytest.mark.asyncio
async def test_pure_cited_refusal_remains_abstention() -> None:
    answer = "现有编号证据中没有国家助学贷款截止日期的相关规定，无法给出确切时间[1]。"

    assert _looks_like_abstention(answer, has_valid_citations=True) is True

    _, citations, _, _, abstained = await finalize_generated_answer(
        answer,
        [_evidence()],
        [],
        hooks=None,
        stream_tokens=False,
    )
    assert citations
    assert abstained is True


@pytest.mark.asyncio
async def test_punctuated_refusal_without_citation_abstains_without_citation_warnings() -> None:
    answer = (
        "当前收录的学校政策与通知中，未找到关于“前年（2024年）”浙财大事件”"
        "的公开记录，无法据此作答。"
    )

    assert _looks_like_abstention(answer) is True

    _, citations, warnings, _, abstained = await finalize_generated_answer(
        answer,
        [_evidence()],
        [],
        hooks=None,
        stream_tokens=False,
    )
    assert citations == []
    assert abstained is True
    assert "部分结论缺少原文引用，请以引用原文为准。" not in warnings
    assert "回答未引用任何有效证据。" not in warnings


def test_extract_entity_aliases_maps_xinzhi_college() -> None:
    aliases = extract_entity_aliases("信智学院转专业情况怎么样")

    assert aliases == {"信智学院": "信息技术与人工智能学院"}
    expanded = expand_query_with_aliases("信智学院转专业情况怎么样")
    assert "信息技术与人工智能学院" in expanded
    assert expand_query_with_aliases("转专业情况怎么样") == "转专业情况怎么样"


def test_hybrid_retriever_query_expansion_only_on_alias_hit() -> None:
    trace: dict[str, Any] = {}
    expanded = _expand_query_with_aliases("信智学院转专业情况怎么样", trace)
    assert "信息技术与人工智能学院" in expanded
    assert trace["entity_aliases"] == {"信智学院": "信息技术与人工智能学院"}

    plain_trace: dict[str, Any] = {}
    assert _expand_query_with_aliases("转专业情况怎么样", plain_trace) == "转专业情况怎么样"
    assert plain_trace == {}


def test_planner_payload_injects_resolved_aliases_and_qa_prompt_uses_official_name() -> None:
    state = AgentState(question="信智学院转专业情况怎么样", slots=QuerySlots())
    payload = json.loads(
        build_planner_messages(state, build_default_registry())[1]["content"]
    )
    assert payload["resolved_aliases"] == {"信智学院": "信息技术与人工智能学院"}

    messages = build_g2_messages(
        "信智学院转专业情况怎么样",
        QuerySlots(),
        [],
        VersionContext(),
        [],
    )
    user_content = messages[1]["content"]
    assert "信智学院" in user_content
    assert "信息技术与人工智能学院" in user_content


class _FinalDeepSeek:
    is_configured = True
    model = "fake-deepseek"

    def __init__(self, response: str) -> None:
        self.response = response

    async def chat(
        self,
        _messages: list[dict[str, str]],
        **_kwargs: Any,
    ) -> ChatResult:
        return ChatResult(
            content=self.response,
            metadata=CallMetadata(provider="deepseek", model=self.model),
        )


@pytest.mark.asyncio
async def test_planner_final_insufficient_evidence_trace_summary() -> None:
    decision = PlannerDecision.model_validate(
        {
            "thought": "所有渠道已查完但依据不足",
            "action": "final",
            "tool_name": None,
            "tool_args": {},
            "evidence_sufficient": False,
        }
    )
    assert decision.evidence_sufficient is False

    state = AgentState(
        question="2026年浙江省录取分数线是多少？",
        slots=QuerySlots(),
        evidence_pool=[_evidence()],
    )
    context = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=None,
        version_resolver=None,  # type: ignore[arg-type]
        disable_web_search=True,
    )
    result = await PlannerExecutor(
        deepseek=_FinalDeepSeek(
            json.dumps(
                {
                    "thought": "所有渠道已查完但依据不足",
                    "action": "final",
                    "tool_name": None,
                    "tool_args": {},
                    "evidence_sufficient": False,
                },
                ensure_ascii=False,
            )
        ),
        registry=build_default_registry(),
    ).run(state, context=context)

    assert result.state.trace_steps[-1].summary == "已完成检索，现有依据不足以直接回答"


class _NoticesRetriever:
    def __init__(self, evidence: list[Evidence]) -> None:
        self.evidence = evidence

    async def retrieve_notices_only(
        self,
        *_args: Any,
        **_kwargs: Any,
    ) -> RetrievalBundle:
        return RetrievalBundle(notice_evidence=self.evidence)


class _EmptyDb:
    async def scalars(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []


@pytest.mark.asyncio
async def test_notice_tool_summary_uses_converged_wording() -> None:
    registry = build_default_registry()
    context = ToolContext(
        db=_EmptyDb(),  # type: ignore[arg-type]
        retriever=_NoticesRetriever(
            [
                Evidence(
                    index=1,
                    source_type="时效通知",
                    content="转专业报名通知。",
                    doc_title="关于开展转专业工作的通知",
                )
            ]
        ),
        version_resolver=None,  # type: ignore[arg-type]
    )
    hit_res = await registry.execute(
        "search_notices_and_calendar",
        {"query": "转专业通知"},
        state=AgentState(question="转专业通知", slots=QuerySlots()),
        context=context,
    )
    assert hit_res.status == "ok"
    assert hit_res.summary == "检索到 1 条候选通知"

    empty_context = ToolContext(
        db=_EmptyDb(),  # type: ignore[arg-type]
        retriever=_NoticesRetriever([]),
        version_resolver=None,  # type: ignore[arg-type]
    )
    empty_res = await registry.execute(
        "search_notices_and_calendar",
        {"query": "转专业通知"},
        state=AgentState(question="转专业通知", slots=QuerySlots()),
        context=empty_context,
    )
    assert empty_res.status == "empty"
    assert empty_res.summary == "未找到相关通知"
