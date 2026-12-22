"""自研 Planner–Executor 状态机与失败安全回退。"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from app.services.agent.prompts import build_planner_messages
from app.services.agent.schemas import PlannerDecision
from app.services.agent.state import AgentState, ClarificationRequest
from app.services.agent.tools import (
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
    ToolValidationError,
)
from app.services.llm.client import CallMetadata
from app.services.retrieval.official_web_search import official_web_search_available
from app.services.retrieval.types import (
    Evidence,
    VersionContext,
    summarize_evidence_counts,
)

logger = logging.getLogger(__name__)

TraceEmitter = Callable[[dict[str, Any]], Awaitable[None]]

_TOOL_DISPLAY_NAMES: dict[str, str] = {
    "search_policy": "政策检索",
    "get_policy_clauses": "条款读取",
    "compare_policy_versions": "版本对比",
    "search_notices_and_calendar": "通知检索",
    "search_official_web": "官网实时检索",
    "get_process_checklist": "流程清单查询",
    "ask_clarification": "补充确认",
}


def _tool_display_name(tool_name: str | None) -> str:
    return _TOOL_DISPLAY_NAMES.get(tool_name or "", "检索工具")


@dataclass(slots=True)
class AgentRunResult:
    state: AgentState
    trace: dict[str, Any]
    evidence: list[Evidence]
    version_context: VersionContext | None
    process_context: list[dict[str, Any]]
    clarification: ClarificationRequest | None
    fallback_to_g2: bool
    fallback_reason: str | None
    model_calls: list[CallMetadata] = field(default_factory=list)


class PlannerExecutor:
    """每步由 DeepSeek 规划、严格校验后执行一个工具。"""

    def __init__(
        self,
        *,
        deepseek: Any,
        registry: ToolRegistry,
        max_steps: int = 6,
    ) -> None:
        self.deepseek = deepseek
        self.registry = registry
        self.max_steps = max_steps

    async def run(
        self,
        state: AgentState,
        *,
        context: ToolContext,
        prior_context: list[dict[str, str]] | None = None,
        trace_emitter: TraceEmitter | None = None,
    ) -> AgentRunResult:
        state.max_steps = self.max_steps
        model_calls: list[CallMetadata] = []
        consecutive_invalid_json = 0
        consecutive_tool_errors = 0

        web_search_available = official_web_search_available(context)
        while state.step_count < state.max_steps and not state.final_ready:
            messages = build_planner_messages(
                state,
                self.registry,
                prior_context=prior_context,
                context=context,
            )
            started = time.perf_counter()
            try:
                chat_result = await self.deepseek.chat(
                    messages,
                    temperature=0.0,
                    max_tokens=900,
                    response_format={"type": "json_object"},
                )
                model_calls.append(chat_result.metadata)
            except Exception as exc:
                logger.warning("G3 Planner 调用失败：%s", exc)
                state.add_observation(
                    {
                        "tool_name": "planner",
                        "ok": False,
                        "status": "error",
                        "summary": "Planner 模型调用失败",
                        "error": _summarize_exception(exc),
                    }
                )
                state.add_trace(
                    phase="planner",
                    status="error",
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    summary="分析规划服务调用失败",
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                await _finish_or_fallback(state, "规划服务暂不可用", trace_emitter)
                break

            elapsed_ms = int((time.perf_counter() - started) * 1000)
            try:
                payload = _extract_json_object(chat_result.content)
                decision = PlannerDecision.model_validate(payload)
            except (ValueError, ValidationError) as exc:
                consecutive_invalid_json += 1
                state.invalid_attempts += 1
                state.add_observation(
                    {
                        "tool_name": "planner",
                        "ok": False,
                        "status": "error",
                        "summary": (
                            "Planner 输出不是合法 JSON 或不符合决策 Schema，"
                            "请修正后重新规划"
                        ),
                        "error": _summarize_exception(exc),
                    }
                )
                state.add_trace(
                    phase="planner",
                    status="error",
                    elapsed_ms=elapsed_ms,
                    summary=f"规划结果校验未通过（连续 {consecutive_invalid_json} 次）",
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                if consecutive_invalid_json >= 2:
                    await _finish_or_fallback(state, "规划输出格式异常", trace_emitter)
                    break
                continue

            consecutive_invalid_json = 0
            if decision.action == "final":
                state.final_ready = True
                if state.evidence_pool or state.process_context:
                    state.add_trace(
                        phase="planner",
                        status="ok",
                        elapsed_ms=elapsed_ms,
                        summary=(
                            "已收集足够依据，准备生成回答"
                            if decision.evidence_sufficient
                            else "已完成检索，现有依据不足以直接回答"
                        ),
                        thought=decision.thought,
                    )
                    await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                elif _can_conclude_no_evidence_on_final(
                    state,
                    notices_disabled=context.disable_notices,
                    web_search_available=web_search_available,
                ):
                    state.add_trace(
                        phase="planner",
                        status="ok",
                        elapsed_ms=elapsed_ms,
                        summary="已完成检索，未找到相关依据",
                        thought=decision.thought,
                    )
                    await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                break

            state.step_count += 1
            tool_started = time.perf_counter()
            try:
                tool_result = await self.registry.execute(
                    decision.tool_name or "",
                    decision.tool_args,
                    state=state,
                    context=context,
                )
            except (ToolValidationError, ToolExecutionError) as exc:
                consecutive_tool_errors += 1
                state.invalid_attempts += 1
                state.add_observation(
                    {
                        "tool_name": decision.tool_name or "未知工具",
                        "ok": False,
                        "status": "error",
                        "summary": "工具参数校验或执行失败，请根据错误原因修正后重试",
                        "error": _summarize_exception(exc),
                    }
                )
                tool_label = _tool_display_name(decision.tool_name)
                action_desc = (
                    "参数校验未通过"
                    if isinstance(exc, ToolValidationError)
                    else "执行未通过"
                )
                state.add_trace(
                    phase="tool",
                    status="error",
                    elapsed_ms=int((time.perf_counter() - tool_started) * 1000),
                    summary=f"{tool_label}{action_desc}（连续 {consecutive_tool_errors} 次）",
                    tool_name=decision.tool_name,
                    arguments=decision.tool_args,
                    thought=decision.thought,
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                if consecutive_tool_errors >= 2:
                    fallback_reason = (
                        "检索参数异常"
                        if isinstance(exc, ToolValidationError)
                        else "检索调用异常"
                    )
                    await _finish_or_fallback(state, fallback_reason, trace_emitter)
                    break
                continue
            except Exception as exc:
                logger.exception("G3 工具执行异常：%s", decision.tool_name)
                consecutive_tool_errors += 1
                state.add_observation(
                    {
                        "tool_name": decision.tool_name or "未知工具",
                        "ok": False,
                        "status": "error",
                        "summary": "工具执行异常，请根据错误原因调整参数或改用其他工具",
                        "error": _summarize_exception(exc),
                    }
                )
                tool_label = _tool_display_name(decision.tool_name)
                state.add_trace(
                    phase="tool",
                    status="error",
                    elapsed_ms=int((time.perf_counter() - tool_started) * 1000),
                    summary=f"{tool_label}执行异常",
                    tool_name=decision.tool_name,
                    arguments=decision.tool_args,
                    thought=decision.thought,
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                if consecutive_tool_errors >= 2:
                    await _finish_or_fallback(state, "检索调用异常", trace_emitter)
                    break
                continue

            if tool_result.status == "error":
                consecutive_tool_errors += 1
                state.add_trace(
                    phase="tool",
                    status="error",
                    elapsed_ms=int((time.perf_counter() - tool_started) * 1000),
                    summary=tool_result.summary,
                    tool_name=decision.tool_name,
                    arguments=decision.tool_args,
                    thought=decision.thought,
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
                if consecutive_tool_errors >= 2:
                    await _finish_or_fallback(state, "检索调用异常", trace_emitter)
                    break
                continue

            consecutive_tool_errors = 0
            phase = "clarification" if tool_result.tool_name == "ask_clarification" else "tool"
            state.add_trace(
                phase=phase,
                status=tool_result.status,
                elapsed_ms=int((time.perf_counter() - tool_started) * 1000),
                summary=tool_result.summary,
                tool_name=decision.tool_name,
                arguments=decision.tool_args,
                thought=decision.thought,
            )
            await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
            if state.final_ready:
                break

        if state.clarification is not None:
            return _build_result(state, model_calls)

        if not state.final_ready:
            if state.evidence_pool or state.process_context:
                state.final_ready = True
                state.add_trace(
                    phase="planner",
                    status="ok",
                    elapsed_ms=0,
                    summary="已完成多轮检索，基于已收集依据准备生成回答",
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
            elif _can_conclude_no_evidence_on_max_steps(
                state,
                notices_disabled=context.disable_notices,
                web_search_available=web_search_available,
            ):
                state.final_ready = True
                state.add_trace(
                    phase="planner",
                    status="ok",
                    elapsed_ms=0,
                    summary="已完成多轮检索，未找到相关依据",
                )
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
            else:
                state.mark_fallback("达到最大步数且未收集到有效证据")
                await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
        elif (
            not state.fallback_to_g2
            and not state.evidence_pool
            and not state.process_context
            and not _can_conclude_no_evidence_on_final(
                state,
                notices_disabled=context.disable_notices,
                web_search_available=web_search_available,
            )
        ):
            state.mark_fallback("未收集到可用于回答的依据")
            await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)

        return _build_result(state, model_calls)


def _has_unresolved_retrieval_error(state: AgentState) -> bool:
    """检查政策、通知与官网检索最后一次调用是否仍处于错误状态。"""

    latest_status: dict[str, str] = {}
    for step in state.trace_steps:
        if step.phase == "tool" and step.tool_name in {
            "search_policy",
            "search_notices_and_calendar",
            "search_official_web",
        }:
            latest_status[step.tool_name] = step.status
    return any(status == "error" for status in latest_status.values())


def _has_clean_policy_search(state: AgentState) -> bool:
    return any(
        step.phase == "tool"
        and step.tool_name == "search_policy"
        and step.status == "empty"
        and step.arguments.get("doc_id") is None
        for step in state.trace_steps
    )


def _has_clean_notice_search(state: AgentState) -> bool:
    for step in state.trace_steps:
        if step.phase != "tool" or step.tool_name != "search_notices_and_calendar":
            continue
        if step.status == "skipped":
            return True
        if step.status != "empty" or step.arguments.get("notice_type") is not None:
            continue
        # 明确询问往期时必须实际检索过 only_active=false 的归档通知，才能按无依据收敛。
        if state.slots.include_historical_notices and (
            step.arguments.get("only_active") is not False
        ):
            continue
        return True
    return False


def _has_clean_web_search(state: AgentState) -> bool:
    return any(
        step.phase == "tool"
        and step.tool_name == "search_official_web"
        and step.status in {"empty", "skipped"}
        for step in state.trace_steps
    )


def _has_completed_no_evidence_searches(
    state: AgentState,
    *,
    notices_disabled: bool = False,
    web_search_available: bool = False,
) -> bool:
    return (
        _has_clean_policy_search(state)
        and (notices_disabled or _has_clean_notice_search(state))
        and (not web_search_available or _has_clean_web_search(state))
    )


def _can_conclude_no_evidence_on_final(
    state: AgentState,
    *,
    notices_disabled: bool = False,
    web_search_available: bool = False,
) -> bool:
    return not _has_unresolved_retrieval_error(state) and (
        _has_completed_no_evidence_searches(
            state,
            notices_disabled=notices_disabled,
            web_search_available=web_search_available,
        )
    )


def _can_conclude_no_evidence_on_max_steps(
    state: AgentState,
    *,
    notices_disabled: bool = False,
    web_search_available: bool = False,
) -> bool:
    return (
        not any(step.status == "error" for step in state.trace_steps)
        and _has_completed_no_evidence_searches(
            state,
            notices_disabled=notices_disabled,
            web_search_available=web_search_available,
        )
    )


def _build_result(
    state: AgentState,
    model_calls: list[CallMetadata],
) -> AgentRunResult:
    state.renumber_evidence()
    return AgentRunResult(
        state=state,
        trace=state.to_trace(),
        evidence=state.evidence_pool,
        version_context=state.version_context,
        process_context=state.process_context,
        clarification=state.clarification,
        fallback_to_g2=state.fallback_to_g2,
        fallback_reason=state.fallback_reason,
        model_calls=model_calls,
    )


async def _finish_or_fallback(
    state: AgentState,
    reason: str,
    trace_emitter: TraceEmitter | None,
) -> None:
    """异常退出时若已有实质证据则直接作答，避免丢弃已收集的精准检索结果。"""

    if state.evidence_pool or state.process_context:
        state.fallback_to_g2 = False
        state.fallback_reason = None
        state.final_ready = True
        state.add_trace(
            phase="planner",
            status="ok",
            elapsed_ms=0,
            summary="已完成多轮检索，基于已收集依据准备生成回答",
        )
        await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)
        return
    state.mark_fallback(reason)
    await _emit_agent_trace(state, state.trace_steps[-1], trace_emitter)


async def _emit_agent_trace(
    state: AgentState,
    step: Any,
    emitter: TraceEmitter | None,
) -> None:
    if emitter is None:
        return
    await emitter(
        {
            "stage": "agent_step",
            "step": step.step,
            "phase": step.phase,
            "status": step.status,
            "tool_name": step.tool_name,
            "elapsed_ms": step.elapsed_ms,
            "summary": step.summary,
            "step_count": state.step_count,
            "fallback_to_g2": state.fallback_to_g2,
            "evidence_counts": summarize_evidence_counts(state.evidence_pool),
        }
    )


def _summarize_exception(exc: Exception, *, limit: int = 600) -> str:
    """把校验错误压缩成 Planner 下一轮可直接修正的提示。"""

    if isinstance(exc, ValidationError):
        messages = []
        for error in exc.errors():
            location = ".".join(str(part) for part in error.get("loc", ())) or "决策"
            messages.append(f"{location}：{error.get('msg', '取值不合法')}")
        text = "；".join(messages) or str(exc)
    else:
        text = str(exc) or exc.__class__.__name__
    return text[:limit]


def _extract_json_object(content: str) -> dict[str, Any]:
    stripped = content.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`").strip()
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        start = stripped.find("{")
        end = stripped.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Planner 未返回 JSON 对象") from None
        try:
            parsed = json.loads(stripped[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("Planner JSON 解析失败") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Planner 输出不是 JSON 对象")
    return parsed
