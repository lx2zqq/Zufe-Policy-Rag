"""G0–G3 问答流水线：数据契约、生成执行器与失败降级文案。"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.policy import PolicyChunk
from app.services.agent.planner_executor import PlannerExecutor
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext
from app.services.grounding.citation_verifier import (
    CITATION_RE,
    build_all_citations,
    build_unverified_citations,
    verify_citations,
)
from app.services.ingestion.chunker import estimate_token_count
from app.services.llm.client import CallMetadata
from app.services.qa.ablation import AblationConfig
from app.services.qa.process_matcher import load_process_context
from app.services.qa.prompts import (
    build_g0_messages,
    build_g1_messages,
    build_g2_messages,
    build_g3_messages,
    format_version_context,
)
from app.services.qa.router import (
    RouteDecision,
    format_route_display_summary,
    is_broad_summary_query,
    is_sparse_comprehensive_question,
    route_query,
)
from app.services.retrieval.hybrid_retriever import (
    FULL_DOC_MAX_CHUNKS,
    SPECIFIC_CLAUSE_RE,
    RetrievalError,
)
from app.services.retrieval.official_web_search import official_web_search_available
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
    channel_failed,
    retrieval_channel_statuses,
    retrieval_failure_detail,
    retrieval_trace_failed,
    summarize_evidence_counts,
)
from app.services.retrieval.version_resolver import VersionResolver

logger = logging.getLogger(__name__)

G0_UNAVAILABLE_ANSWER = (
    "当前生成模型暂时不可用。G0 模式未启用检索，无法在缺少证据的情况下提供可靠回答，"
    "请稍后重试，或切换到 G2/G3 模式使用原文检索结果。"
)
NO_EVIDENCE_ANSWER = (
    "未检索到可用于确定性回答的现行有效政策证据。为避免误答，系统不生成结论。"
    "请核对政策名称、年级或学生类别，或通过学校官方渠道进一步确认。"
)
TRUNCATED_ANSWER_NOTE = (
    "\n\n[提示：回答达到生成长度上限，可能未完整呈现，请缩小问题范围或重试]"
)
TRUNCATED_WARNING = "回答内容较长，可能未完整呈现，请缩小问题范围或重试。"
EXTERNAL_WEB_ONLY_WARNING = (
    "当前依据来自学校官网公开页面实时检索，尚未收录至本地核验库，"
    "具体执行请以学校最新通知为准。"
)
EXTERNAL_WEB_WARNING = (
    "部分依据来自学校官网公开页面实时检索，尚未收录至本地核验库，"
    "具体执行请以学校最新通知为准。"
)
_EXTERNAL_WEB_WARNINGS = frozenset(
    {EXTERNAL_WEB_ONLY_WARNING, EXTERNAL_WEB_WARNING}
)
_EXTERNAL_WEB_SOURCE_TYPE = "官网实时检索"
_EXTERNAL_WEB_STATUS = "external_web"
SPARSE_G2_MAX_POLICY_EVIDENCE = 2

_STAGE_TITLES: dict[str, str] = {
    "routing": "智能路由",
    "version": "版本解析",
    "retrieval": "混合检索",
    "citation_check": "引用校验",
    "generate": "生成回答",
    "agent_step": "检索步骤",
    "fallback_to_g2": "回退基础检索",
    "fallback_suppressed": "检索回退",
}

_TOOL_TITLES: dict[str, str] = {
    "search_policy": "检索政策",
    "get_policy_clauses": "读取条款",
    "compare_policy_versions": "版本对比",
    "search_notices_and_calendar": "通知检索",
    "search_official_web": "官网实时检索",
    "get_process_checklist": "流程清单",
    "ask_clarification": "发起追问",
}


def _evidence_warning_map(evidence: list[Evidence]) -> dict[int, list[str]]:
    """按证据编号记录仅在回答实际引用该证据时才触发的时效/来源提示。"""

    warnings_by_index: dict[int, list[str]] = {}
    for item in evidence:
        item_warnings: list[str] = []
        if item.is_expired:
            year_prefix = (
                f"（{item.publish_date[:4]}年发布）"
                if item.publish_date and len(item.publish_date) >= 4
                else ""
            )
            item_warnings.append(
                f"通知「{item.doc_title}」{year_prefix}已归入往期归档，请以教务处最新通知为准。"
            )
        if item.source_type == "官网实时检索" or item.status == "external_web":
            item_warnings.append(EXTERNAL_WEB_WARNING)
        if item_warnings:
            warnings_by_index[item.index] = item_warnings
    return warnings_by_index


def _is_external_web_citation(citation: dict[str, Any]) -> bool:
    return (
        citation.get("source_type") == _EXTERNAL_WEB_SOURCE_TYPE
        or citation.get("status") == _EXTERNAL_WEB_STATUS
    )


def _cited_evidence_warnings(
    citations: list[dict[str, Any]],
    evidence_warnings: dict[int, list[str]] | None,
) -> list[str]:
    """通过 citation.original_index 映射回证据，只保留回答实际引用的提示。"""

    if not evidence_warnings:
        return []
    warnings: list[str] = []
    cited_count = 0
    web_cited_count = 0
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        raw_index = citation.get("original_index", citation.get("index"))
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            continue
        cited_count += 1
        item_warnings = evidence_warnings.get(index, [])
        mapped_to_web = any(
            warning in _EXTERNAL_WEB_WARNINGS for warning in item_warnings
        )
        if _is_external_web_citation(citation) or mapped_to_web:
            web_cited_count += 1
        for warning in item_warnings:
            if warning in _EXTERNAL_WEB_WARNINGS:
                continue
            if warning not in warnings:
                warnings.append(warning)
    if web_cited_count:
        warning = (
            EXTERNAL_WEB_ONLY_WARNING
            if web_cited_count == cited_count
            else EXTERNAL_WEB_WARNING
        )
        if warning not in warnings:
            warnings.append(warning)
    return warnings


_ABSTENTION_CITATION_WARNINGS = frozenset(
    {
        "回答未引用任何有效证据。",
        "部分结论缺少原文引用，请以引用原文为准。",
    }
)


def _compose_warnings(
    base_warnings: list[str],
    verification_warnings: list[str],
    citations: list[dict[str, Any]],
    evidence_warnings: dict[int, list[str]] | None,
    *,
    abstained: bool,
) -> list[str]:
    """合并提示；明确拒答时不附带引用缺失或未采纳证据的时效/来源提醒。"""

    raw_warnings = [*verification_warnings, *base_warnings]
    if abstained:
        raw_warnings = [
            warning
            for warning in raw_warnings
            if warning not in _ABSTENTION_CITATION_WARNINGS
        ]
    else:
        raw_warnings.extend(_cited_evidence_warnings(citations, evidence_warnings))
    return list(dict.fromkeys(warning for warning in raw_warnings if warning))


def _resolve_step_title(
    stage: str,
    phase: str | None = None,
    tool_name: str | None = None,
) -> str:
    if stage == "agent_step":
        if phase == "planner":
            return "规划决策"
        if phase == "clarification":
            return "发起追问"
        if phase == "fallback":
            return "检索回退"
        if tool_name and tool_name in _TOOL_TITLES:
            return _TOOL_TITLES[tool_name]
        return "工具执行"
    return _STAGE_TITLES.get(stage, stage)


def _build_trace_step(
    *,
    stage: str,
    status: str,
    summary: str,
    title: str | None = None,
    elapsed_ms: int | None = None,
    phase: str | None = None,
    tool_name: str | None = None,
    step: int | None = None,
) -> dict[str, Any]:
    resolved_title = title or _resolve_step_title(stage, phase, tool_name)
    entry: dict[str, Any] = {
        "stage": stage,
        "title": resolved_title,
        "summary": summary,
        "status": status,
    }
    if elapsed_ms is not None:
        entry["elapsed_ms"] = elapsed_ms
    if phase is not None:
        entry["phase"] = phase
    if tool_name is not None:
        entry["tool_name"] = tool_name
    if step is not None:
        entry["step"] = step
    return entry


def _record_trace_step(
    collector: list[dict[str, Any]],
    entry: dict[str, Any],
) -> None:
    stage = entry.get("stage")
    status = entry.get("status")
    if stage != "agent_step" and status != "running":
        for idx in range(len(collector) - 1, -1, -1):
            if (
                collector[idx].get("stage") == stage
                and collector[idx].get("status") == "running"
            ):
                collector[idx] = entry
                return
    collector.append(entry)


def _format_version_display_summary(
    version_context: VersionContext,
    slots: QuerySlots,
    *,
    disabled: bool = False,
) -> str:
    if disabled:
        return "未启用版本范围过滤"
    n = len(version_context.valid_doc_ids)
    conflict_suffix = "，检测到同题多版本冲突" if version_context.version_conflict else ""
    if (
        slots.intent in ("version_check", "version_compare")
        or version_context.included_history
    ):
        if version_context.included_history:
            return f"已核查关联政策版本（{n} 份，含历史版本）{conflict_suffix}"
        return f"已核查关联政策版本范围（{n} 份）{conflict_suffix}"
    return f"按当前身份筛定现行政策范围（{n} 份）{conflict_suffix}"


_FALLBACK_INTERNAL_TERMS = ("Planner", "Agent", "JSON", "G2", "G3")


def _format_fallback_display_reason(reason: str | None) -> str:
    """把 Agent 内部回退原因映射为面向用户的自然中文摘要。"""

    if not reason:
        return "未收敛"
    if "Planner 模型不可用" in reason:
        return "规划服务暂不可用"
    if "JSON" in reason:
        return "规划输出格式异常"
    if "工具参数" in reason:
        return "检索参数异常"
    if "工具连续执行失败" in reason:
        return "检索调用异常"
    if "最大步数" in reason or "未收集到" in reason:
        return "未定位到足够依据"
    if not any(term in reason for term in _FALLBACK_INTERNAL_TERMS):
        return reason
    return "检索未收敛"


# 保留既有内部别名，供回归测试直接复用共享检索故障判定逻辑。
_channel_failed = channel_failed
_retrieval_channel_statuses = retrieval_channel_statuses
_retrieval_trace_failed = retrieval_trace_failed
_retrieval_failure_detail = retrieval_failure_detail


def _format_retrieval_display_summary(bundle: RetrievalBundle) -> str:
    if _retrieval_trace_failed(bundle.trace):
        return f"检索异常：{_retrieval_failure_detail(bundle.trace)}"
    policy_count = len(bundle.policy_evidence)
    notice_count = len(bundle.notice_evidence)
    if policy_count > 0 and notice_count > 0:
        return f"检索到候选政策 {policy_count} 条，候选通知 {notice_count} 条"
    if policy_count > 0:
        return f"检索到候选政策 {policy_count} 条"
    if notice_count > 0:
        return f"检索到候选通知 {notice_count} 条"
    return "未命中相关政策或通知依据"


class PipelineHost(Protocol):
    """流水线执行器依赖的服务能力，避免 pipelines 反向导入 service。"""

    deepseek: Any
    embedding: Any
    reranker: Any
    bm25: Any
    retriever_factory: Any
    version_resolver: VersionResolver
    registry_factory: Callable[[], Any]
    agent_max_steps: int


@dataclass(slots=True)
class PipelineHooks:
    on_trace: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    on_citations: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None
    on_clarification: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    on_token: Callable[[str], Awaitable[None]] | None = None
    on_mode: Callable[[str], Awaitable[None]] | None = None

    async def trace(self, data: dict[str, Any]) -> None:
        if self.on_trace is not None:
            await self.on_trace(data)

    async def citations(self, data: list[dict[str, Any]]) -> None:
        if self.on_citations is not None:
            await self.on_citations(data)

    async def clarification(self, data: dict[str, Any]) -> None:
        if self.on_clarification is not None:
            await self.on_clarification(data)

    async def token(self, delta: str) -> None:
        if self.on_token is not None and delta:
            await self.on_token(delta)

    async def mode(self, execution_mode: str) -> None:
        if self.on_mode is not None and execution_mode:
            await self.on_mode(execution_mode)


@dataclass(slots=True)
class GenerationResult:
    answer: str
    metadata: CallMetadata
    interrupted: bool = False
    finish_reason: str | None = None


@dataclass(slots=True)
class PipelineOutcome:
    answer: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    version_context: VersionContext | None = None
    process_context: list[dict[str, Any]] = field(default_factory=list)
    trace: dict[str, Any] = field(default_factory=dict)
    has_version_conflict: bool = False
    is_abstained: bool = False
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    calls: list[CallMetadata] = field(default_factory=list)
    clarification: dict[str, Any] | None = None
    fallback_to_g2: bool = False
    deferred_generation: bool = False
    deferred_escalation_reason: str | None = None


@dataclass(slots=True)
class QAResult:
    """问答服务内部结果，由 API Schema 转换后返回。"""

    answer: str
    citations: list[dict[str, Any]]
    session_id: int | None
    record_id: int | None
    mode: str
    has_version_conflict: bool
    is_abstained: bool
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    trace: dict[str, Any]
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    clarification: dict[str, Any] | None = None


@dataclass(slots=True)
class EvalQAResult:
    """离线评测结果：不落库，保留完整证据与引用，供指标模块使用。"""

    question: str
    requested_mode: str
    execution_mode: str
    answer: str
    citations: list[dict[str, Any]]
    retrieved: list[dict[str, Any]]
    evidence: list[Evidence]
    trace: dict[str, Any]
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    has_version_conflict: bool = False
    is_abstained: bool = False
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)
    clarification: dict[str, Any] | None = None


@dataclass(slots=True)
class AnswerGeneration:
    """统一的生成、引用校验与降级结果。"""

    answer: str
    citations: list[dict[str, Any]]
    warnings: list[str]
    citation_trace: dict[str, Any]
    is_abstained: bool
    degraded: bool
    metadata: CallMetadata | None = None
    degraded_mode: str | None = None
    truncated_by_max_tokens: bool = False


def build_retriever(
    host: PipelineHost,
    db: AsyncSession,
    *,
    include_notices: bool = True,
    apply_version_filter: bool = True,
) -> Any:
    return host.retriever_factory(
        db,
        embedding_client=host.embedding,
        reranker=host.reranker,
        deepseek=host.deepseek,
        bm25=host.bm25,
        include_notices=include_notices,
        apply_version_filter=apply_version_filter,
    )


async def vector_only_retrieval(
    host: PipelineHost,
    db: AsyncSession,
    question: str,
) -> RetrievalBundle:
    retriever = build_retriever(host, db)
    try:
        return await retriever.retrieve_vector_only(question)
    except RetrievalError as exc:
        logger.warning("G1 向量检索失败：%s", exc)
        return RetrievalBundle(trace={"mode": "G1_vector_only", "error": str(exc)})


async def generate_text(
    deepseek: Any,
    messages: list[dict[str, str]],
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    temperature: float = 0.1,
    max_tokens: int | None = None,
) -> GenerationResult:
    started = time.perf_counter()
    effective_max_tokens = (
        settings.deepseek_chat_max_tokens if max_tokens is None else max_tokens
    )
    if stream_tokens:
        stream_method = getattr(deepseek, "stream_chat", None)
        if callable(stream_method):
            parts: list[str] = []
            metadata: CallMetadata | None = None
            finish_reason: str | None = None
            try:
                async for chunk in stream_method(
                    messages,
                    temperature=temperature,
                    max_tokens=effective_max_tokens,
                ):
                    delta = getattr(chunk, "delta", "")
                    if delta:
                        parts.append(delta)
                        await emit_token(hooks, delta)
                    if getattr(chunk, "finish_reason", None):
                        finish_reason = chunk.finish_reason
                    if getattr(chunk, "metadata", None) is not None:
                        metadata = chunk.metadata
            except Exception as exc:
                if not parts:
                    raise
                logger.warning("DeepSeek 流式生成中断：%s", exc)
                note = "\n\n[生成中断，以下内容可能不完整]"
                await emit_text_chunks(hooks, note)
                return GenerationResult(
                    answer="".join(parts) + note,
                    metadata=metadata
                    or estimated_metadata(
                        deepseek,
                        messages,
                        "".join(parts),
                        started,
                    ),
                    interrupted=True,
                    finish_reason=finish_reason,
                )
            if not parts:
                raise RuntimeError("DeepSeek 流式返回为空")
            return GenerationResult(
                answer="".join(parts),
                metadata=metadata
                or estimated_metadata(
                    deepseek,
                    messages,
                    "".join(parts),
                    started,
                ),
                finish_reason=finish_reason,
            )

    result = await deepseek.chat(
        messages,
        temperature=temperature,
        max_tokens=effective_max_tokens,
    )
    if stream_tokens:
        await emit_text_chunks(hooks, result.content)
    return GenerationResult(
        answer=result.content,
        metadata=result.metadata,
        finish_reason=getattr(result, "finish_reason", None),
    )


async def finalize_generated_answer(
    raw_answer: str,
    evidence: list[Evidence],
    base_warnings: list[str],
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    verify_citations_enabled: bool = True,
    trace_steps: list[dict[str, Any]] | None = None,
    evidence_warnings: dict[int, list[str]] | None = None,
) -> tuple[str, list[dict[str, Any]], list[str], dict[str, Any], bool]:
    step_started = time.perf_counter()
    if not verify_citations_enabled:
        citations = build_unverified_citations(raw_answer, evidence)
        await emit_trace(
            hooks,
            stage="citation_check",
            status="skipped",
            summary="未启用引用核验",
            elapsed_ms=int((time.perf_counter() - step_started) * 1000),
            trace_steps=trace_steps,
        )
        if stream_tokens:
            await emit_citations_list(hooks, citations)
        abstained = _looks_like_abstention(
            raw_answer,
            has_valid_citations=bool(citations),
        )
        warnings = _compose_warnings(
            base_warnings,
            [],
            citations,
            evidence_warnings,
            abstained=abstained,
        )
        return (
            raw_answer.strip(),
            citations,
            warnings,
            {
                "mode": "disabled_by_ablation",
                "has_valid_citation": bool(citations),
                "referenced_indices": [item["index"] for item in citations],
            },
            abstained,
        )

    verification = verify_citations(raw_answer, evidence)
    elapsed_ms = int((time.perf_counter() - step_started) * 1000)
    verified_count = len(verification.citations)
    invalid_count = len(verification.invalid_indices)
    if verified_count and invalid_count:
        citation_summary = (
            f"已核验 {verified_count} 条原文引用，已移除 {invalid_count} 个无效编号"
        )
    elif verified_count:
        citation_summary = f"已核验 {verified_count} 条原文引用"
    else:
        citation_summary = "已完成引用核验，回答未引用原文编号"
    await emit_trace(
        hooks,
        stage="citation_check",
        status="completed",
        summary=citation_summary,
        elapsed_ms=elapsed_ms,
        trace_steps=trace_steps,
    )
    # 重编号后的权威引用随 done 事件同步下发；流式阶段保留原始编号证据，避免正文与面板错位。
    abstained = _looks_like_abstention(
        verification.answer,
        has_valid_citations=bool(verification.citations),
    )
    warnings = _compose_warnings(
        base_warnings,
        verification.warnings,
        verification.citations,
        evidence_warnings,
        abstained=abstained,
    )
    return (
        verification.answer,
        verification.citations,
        warnings,
        verification.to_trace(),
        abstained,
    )


async def generate_and_finalize(
    host: PipelineHost,
    messages: list[dict[str, str]],
    evidence: list[Evidence],
    base_warnings: list[str],
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    verify_citations_enabled: bool,
    degraded_warning: str,
    log_label: str,
    fallback_label: str,
    version_context: VersionContext | None,
    process_context: list[dict[str, Any]],
    trace_steps: list[dict[str, Any]] | None = None,
    evidence_warnings: dict[int, list[str]] | None = None,
) -> AnswerGeneration:
    """G1/G2/G3 共用执行器：生成成功后校验引用，生成失败时回退原文条款。"""

    metadata: CallMetadata | None = None
    gen_started = time.perf_counter()
    try:
        generation = await generate_text(
            host.deepseek,
            messages,
            hooks=hooks,
            stream_tokens=stream_tokens,
        )
        metadata = generation.metadata
        truncated = generation.finish_reason == "length"
        raw_answer = generation.answer
        if truncated:
            # 流式已输出的内容无法撤回，只能在末尾追加明确提示。
            raw_answer = f"{raw_answer}{TRUNCATED_ANSWER_NOTE}"
            if stream_tokens:
                await emit_text_chunks(hooks, TRUNCATED_ANSWER_NOTE)
        answer, citations, warnings, citation_trace, abstained = (
            await finalize_generated_answer(
                raw_answer,
                evidence,
                base_warnings,
                hooks=hooks,
                stream_tokens=stream_tokens,
                verify_citations_enabled=verify_citations_enabled,
                trace_steps=trace_steps,
                evidence_warnings=evidence_warnings,
            )
        )
        if generation.interrupted:
            warnings.append("生成流中断，回答可能不完整。")
        if truncated:
            warnings.append(TRUNCATED_WARNING)
            citation_trace["truncated_by_max_tokens"] = True
        return AnswerGeneration(
            answer=answer,
            citations=citations,
            warnings=warnings,
            citation_trace=citation_trace,
            is_abstained=abstained,
            degraded=generation.interrupted,
            metadata=metadata,
            truncated_by_max_tokens=truncated,
        )
    except Exception as exc:
        logger.warning("%s 生成服务不可用，%s：%s", log_label, fallback_label, exc)
        await emit_trace(
            hooks,
            stage="generate",
            status="error",
            summary="生成服务暂不可用，已降级返回原文条款",
            elapsed_ms=int((time.perf_counter() - gen_started) * 1000),
            trace_steps=trace_steps,
        )
        answer = build_degraded_answer(
            evidence,
            version_context=version_context,
            process_context=process_context,
        )
        if stream_tokens:
            await emit_text_chunks(hooks, answer)
        # 降级原文模式会展示全量证据，因此保留全量时效/来源提示。
        all_citations = build_all_citations(evidence)
        all_evidence_warnings = _cited_evidence_warnings(
            all_citations, evidence_warnings
        )
        return AnswerGeneration(
            answer=answer,
            citations=all_citations,
            warnings=list(
                dict.fromkeys(
                    [*base_warnings, *all_evidence_warnings, degraded_warning]
                )
            ),
            citation_trace={
                "mode": "retrieval_only",
                "has_valid_citation": bool(evidence),
            },
            is_abstained=False,
            degraded=True,
            metadata=metadata,
            degraded_mode="retrieval_only",
        )


async def execute_g0(
    host: PipelineHost,
    question: str,
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    trace_steps: list[dict[str, Any]] | None = None,
) -> PipelineOutcome:
    collector = trace_steps if trace_steps is not None else []
    trace: dict[str, Any] = {
        "mode": "G0",
        "retrieval": {"enabled": False},
        "model_calls": [],
        "warnings": [],
    }
    step_started = time.perf_counter()
    await emit_trace(
        hooks,
        stage="generate",
        status="running",
        summary="正在生成回答",
        elapsed_ms=0,
        trace_steps=collector,
    )
    await emit_citations(hooks, [])
    try:
        generation = await generate_text(
            host.deepseek,
            build_g0_messages(question),
            hooks=hooks,
            stream_tokens=stream_tokens,
        )
        await emit_trace(
            hooks,
            stage="generate",
            status="completed",
            summary="已完成纯模型回答生成",
            elapsed_ms=int((time.perf_counter() - step_started) * 1000),
            trace_steps=collector,
        )
        trace["citation_check"] = {
            "mode": "G0",
            "has_valid_citation": False,
        }
        truncated = generation.finish_reason == "length"
        answer = generation.answer
        warnings: list[str] = []
        if truncated:
            answer = f"{answer}{TRUNCATED_ANSWER_NOTE}"
            if stream_tokens:
                await emit_text_chunks(hooks, TRUNCATED_ANSWER_NOTE)
            warnings.append(TRUNCATED_WARNING)
            trace["truncated_by_max_tokens"] = True
        if generation.interrupted:
            warnings.append("生成流中断，回答可能不完整。")
        trace["steps"] = list(collector)
        return PipelineOutcome(
            answer=answer,
            citations=[],
            trace=trace,
            calls=[generation.metadata],
            degraded=generation.interrupted,
            warnings=warnings,
        )
    except Exception as exc:
        logger.warning("G0 生成服务不可用：%s", exc)
        await emit_trace(
            hooks,
            stage="generate",
            status="error",
            summary="生成模型暂不可用",
            elapsed_ms=int((time.perf_counter() - step_started) * 1000),
            trace_steps=collector,
        )
        if stream_tokens:
            await emit_text_chunks(hooks, G0_UNAVAILABLE_ANSWER)
        trace["degraded_mode"] = "generation_unavailable_g0"
        trace["steps"] = list(collector)
        return PipelineOutcome(
            answer=G0_UNAVAILABLE_ANSWER,
            citations=[],
            trace=trace,
            is_abstained=True,
            degraded=True,
            warnings=["生成服务暂不可用，当前模式无法生成回答。"],
        )


async def execute_g1(
    host: PipelineHost,
    db: AsyncSession,
    question: str,
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    trace_steps: list[dict[str, Any]] | None = None,
) -> PipelineOutcome:
    collector = trace_steps if trace_steps is not None else []
    trace: dict[str, Any] = {
        "mode": "G1",
        "version": {"enabled": False},
        "model_calls": [],
        "warnings": [],
    }
    step_started = time.perf_counter()
    bundle = await vector_only_retrieval(host, db, question)
    trace["retrieval"] = bundle.trace
    evidence = bundle.all_evidence
    retrieval_error = bundle.trace.get("error")
    if retrieval_error:
        retrieval_status = "error"
        retrieval_summary = f"向量检索失败：{retrieval_error}"
    elif evidence:
        retrieval_status = "completed"
        retrieval_summary = f"向量检索到 {len(evidence)} 条候选依据"
    else:
        retrieval_status = "empty"
        retrieval_summary = "未找到相关政策依据"
    await emit_trace(
        hooks,
        stage="retrieval",
        status=retrieval_status,
        summary=retrieval_summary,
        elapsed_ms=int((time.perf_counter() - step_started) * 1000),
        evidence_counts=summarize_evidence_counts(evidence),
        trace_steps=collector,
    )
    await emit_citations(hooks, evidence)
    if not evidence:
        await emit_trace(
            hooks,
            stage="citation_check",
            status="skipped",
            summary="未命中可用依据，跳过引用核验",
            elapsed_ms=0,
            trace_steps=collector,
        )
        if stream_tokens:
            await emit_text_chunks(hooks, NO_EVIDENCE_ANSWER)
        trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
        trace["warnings"] = ["未检索到可用于回答的政策依据。"]
        trace["steps"] = list(collector)
        return PipelineOutcome(
            answer=NO_EVIDENCE_ANSWER,
            evidence=[],
            trace=trace,
            is_abstained=True,
            warnings=["未检索到可用于回答的政策依据。"],
        )

    generated = await generate_and_finalize(
        host,
        build_g1_messages(question, evidence),
        evidence,
        [],
        hooks=hooks,
        stream_tokens=stream_tokens,
        verify_citations_enabled=True,
        degraded_warning="生成服务暂不可用，已改为返回检索到的原文条款。",
        log_label="G1",
        fallback_label="返回纯检索结果",
        version_context=None,
        process_context=[],
        trace_steps=collector,
    )
    trace["citation_check"] = generated.citation_trace
    if generated.truncated_by_max_tokens:
        trace["truncated_by_max_tokens"] = True
    if generated.degraded_mode:
        trace["degraded_mode"] = generated.degraded_mode
    trace["steps"] = list(collector)
    return PipelineOutcome(
        answer=generated.answer,
        citations=generated.citations,
        evidence=evidence,
        trace=trace,
        is_abstained=generated.is_abstained,
        degraded=generated.degraded,
        warnings=generated.warnings,
        calls=(
            [generated.metadata]
            if generated.metadata is not None and generated.degraded_mode is None
            else []
        ),
    )


async def _max_hit_document_chunk_count(
    db: AsyncSession | None,
    evidence: list[Evidence],
) -> int:
    """查询命中政策所属文档的最大切片数，兼容未实现 execute 的简化测试桩。"""

    if db is None or not callable(getattr(db, "execute", None)):
        return 0
    doc_ids = sorted({item.doc_id for item in evidence if item.doc_id is not None})
    if not doc_ids:
        return 0
    try:
        rows = (
            await db.execute(
                select(PolicyChunk.document_id, func.count(PolicyChunk.id))
                .where(PolicyChunk.document_id.in_(doc_ids))
                .group_by(PolicyChunk.document_id)
            )
        ).all()
    except Exception:
        logger.debug("查询命中文档切片总数失败，跳过大文档稀疏升级判定", exc_info=True)
        return 0
    return max((int(count) for _, count in rows if count is not None), default=0)


async def _evaluate_sparse_g2_escalation(
    db: AsyncSession | None,
    *,
    question: str,
    slots: QuerySlots,
    policy_evidence: list[Evidence],
    notice_evidence: list[Evidence],
    retrieval_trace: dict[str, Any] | None,
) -> str | None:
    """G2 仅命中极少政策条款且有跨条款/大文档补读价值时返回升级原因。"""

    if slots.intent != "policy_qa":
        return None
    if notice_evidence:
        return None
    if not (1 <= len(policy_evidence) <= SPARSE_G2_MAX_POLICY_EVIDENCE):
        return None
    if SPECIFIC_CLAUSE_RE.search(question):
        return None
    policy_trace = (
        (retrieval_trace or {}).get("policy")
        if isinstance(retrieval_trace, dict)
        else None
    )
    if isinstance(policy_trace, dict) and policy_trace.get("anchor_completion") == "full_document":
        return None

    if is_broad_summary_query(question, slots):
        return (
            f"G2 仅命中 {len(policy_evidence)} 条条款，"
            "宽泛汇总类问题触发深度检索补全"
        )

    if is_sparse_comprehensive_question(question, slots):
        raw_max_chunks = 0
        if isinstance(policy_trace, dict):
            raw_max_chunks = policy_trace.get("max_hit_doc_chunks") or 0
        if not raw_max_chunks and isinstance(retrieval_trace, dict):
            raw_max_chunks = retrieval_trace.get("max_hit_doc_chunks") or 0
        max_chunks = (
            int(raw_max_chunks)
            if isinstance(raw_max_chunks, (int, float))
            else 0
        )
        if max_chunks <= 0:
            max_chunks = await _max_hit_document_chunk_count(db, policy_evidence)
        if max_chunks > FULL_DOC_MAX_CHUNKS:
            return (
                f"G2 仅命中大文档的 {len(policy_evidence)} 条条款"
                f"（文档共 {max_chunks} 条），触发深度检索补读"
            )
    return None


async def _complete_g2_generation(
    host: PipelineHost,
    outcome: PipelineOutcome,
    *,
    question: str,
    slots: QuerySlots,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    config: AblationConfig,
    trace_steps: list[dict[str, Any]],
) -> PipelineOutcome:
    """对 G2 已召回证据执行引用下发、生成与校验（支持升级失败后延迟补完）。"""

    evidence = outcome.evidence
    version_context = outcome.version_context or VersionContext()
    process_context = outcome.process_context
    await emit_citations(hooks, evidence)
    generated = await generate_and_finalize(
        host,
        build_g2_messages(
            question,
            slots,
            evidence,
            version_context,
            process_context,
        ),
        evidence,
        list(outcome.warnings),
        hooks=hooks,
        stream_tokens=stream_tokens,
        verify_citations_enabled=not config.disable_citation_verify,
        degraded_warning=(
            "生成服务暂不可用，已改为返回检索到的原文条款、版本关系与流程清单。"
        ),
        log_label="G2",
        fallback_label="返回纯检索结果",
        version_context=version_context,
        process_context=process_context,
        trace_steps=trace_steps,
        evidence_warnings=_evidence_warning_map(evidence),
    )
    outcome.trace["citation_check"] = generated.citation_trace
    if generated.truncated_by_max_tokens:
        outcome.trace["truncated_by_max_tokens"] = True
    if generated.degraded_mode:
        outcome.trace["degraded_mode"] = generated.degraded_mode
    outcome.trace["steps"] = list(trace_steps)
    outcome.answer = generated.answer
    outcome.citations = generated.citations
    outcome.is_abstained = generated.is_abstained
    outcome.degraded = generated.degraded
    outcome.warnings = generated.warnings
    outcome.calls = (
        [generated.metadata]
        if generated.metadata is not None and generated.degraded_mode is None
        else []
    )
    outcome.deferred_generation = False
    outcome.deferred_escalation_reason = None
    return outcome


async def execute_g2(
    host: PipelineHost,
    db: AsyncSession,
    question: str,
    slots: QuerySlots,
    *,
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    ablation: AblationConfig | None = None,
    emit_no_evidence: bool = True,
    allow_sparse_escalation: bool = False,
    trace_steps: list[dict[str, Any]] | None = None,
) -> PipelineOutcome:
    config = ablation or AblationConfig()
    collector = trace_steps if trace_steps is not None else []
    trace: dict[str, Any] = {
        "mode": "G2",
        "model_calls": [],
        "warnings": [],
    }
    step_started = time.perf_counter()
    retriever = build_retriever(
        host,
        db,
        include_notices=not config.disable_notices,
        apply_version_filter=not config.disable_version_filter,
    )
    if config.disable_version_filter:
        version_context = VersionContext()
    else:
        version_context = await host.version_resolver.resolve(
            db,
            slots,
            question=question,
        )
    trace["version"] = version_context.to_trace()
    await emit_trace(
        hooks,
        stage="version",
        status="completed",
        summary=_format_version_display_summary(
            version_context,
            slots,
            disabled=config.disable_version_filter,
        ),
        elapsed_ms=int((time.perf_counter() - step_started) * 1000),
        trace_steps=collector,
    )
    step_started = time.perf_counter()
    process_context = await load_process_context(db, question, slots)
    if process_context:
        trace["process_checklists"] = process_context
    bundle = await retriever.retrieve(question, slots, version_context)
    trace["retrieval"] = bundle.trace
    evidence = bundle.all_evidence
    if _retrieval_trace_failed(bundle.trace):
        retrieval_status = "error"
    elif evidence:
        retrieval_status = "completed"
    else:
        retrieval_status = "empty"
    await emit_trace(
        hooks,
        stage="retrieval",
        status=retrieval_status,
        summary=_format_retrieval_display_summary(bundle),
        elapsed_ms=int((time.perf_counter() - step_started) * 1000),
        evidence_counts=summarize_evidence_counts(evidence),
        trace_steps=collector,
    )
    warnings = list(version_context.warnings)
    if not evidence:
        await emit_citations(hooks, evidence)
        answer = build_no_evidence_answer(
            version_context=version_context,
            process_context=process_context,
        )
        if emit_no_evidence:
            await emit_trace(
                hooks,
                stage="citation_check",
                status="skipped",
                summary="未命中可用依据，跳过引用核验",
                elapsed_ms=0,
                trace_steps=collector,
            )
        if stream_tokens and emit_no_evidence:
            await emit_text_chunks(hooks, answer)
        trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
        trace["steps"] = list(collector)
        return PipelineOutcome(
            answer=answer,
            version_context=version_context,
            process_context=process_context,
            trace=trace,
            has_version_conflict=version_context.version_conflict,
            is_abstained=True,
            warnings=list(dict.fromkeys(warnings)),
        )

    outcome = PipelineOutcome(
        evidence=evidence,
        version_context=version_context,
        process_context=process_context,
        trace=trace,
        has_version_conflict=version_context.version_conflict,
        warnings=warnings,
    )
    if allow_sparse_escalation and not _retrieval_trace_failed(bundle.trace):
        escalation_reason = await _evaluate_sparse_g2_escalation(
            db,
            question=question,
            slots=slots,
            policy_evidence=bundle.policy_evidence,
            notice_evidence=bundle.notice_evidence,
            retrieval_trace=bundle.trace,
        )
        if escalation_reason:
            # 延后引用下发与生成，避免升级 G3 时出现 SSE 双重吐字与重复 LLM 调用。
            trace["steps"] = list(collector)
            outcome.deferred_generation = True
            outcome.deferred_escalation_reason = escalation_reason
            return outcome

    return await _complete_g2_generation(
        host,
        outcome,
        question=question,
        slots=slots,
        hooks=hooks,
        stream_tokens=stream_tokens,
        config=config,
        trace_steps=collector,
    )


async def execute_g3(
    host: PipelineHost,
    db: AsyncSession,
    *,
    question: str,
    slots: QuerySlots,
    clarification_asked: bool,
    prior_context: list[dict[str, str]],
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    ablation: AblationConfig | None = None,
    allow_fallback_to_g2: bool = True,
    emit_no_evidence: bool = True,
    trace_steps: list[dict[str, Any]] | None = None,
) -> PipelineOutcome:
    config = ablation or AblationConfig()
    collector = trace_steps if trace_steps is not None else []
    trace: dict[str, Any] = {
        "mode": "G3",
        "model_calls": [],
        "warnings": [],
        "fallback_to_g2": False,
    }
    step_started = time.perf_counter()
    if config.disable_version_filter:
        initial_version = VersionContext()
        trace["version"] = initial_version.to_trace()
        await emit_trace(
            hooks,
            stage="version",
            status="completed",
            summary=_format_version_display_summary(
                initial_version,
                slots,
                disabled=True,
            ),
            elapsed_ms=int((time.perf_counter() - step_started) * 1000),
            trace_steps=collector,
        )
    else:
        try:
            initial_version = await host.version_resolver.resolve(
                db,
                slots,
                question=question,
            )
            trace["version"] = initial_version.to_trace()
            await emit_trace(
                hooks,
                stage="version",
                status="completed",
                summary=_format_version_display_summary(initial_version, slots),
                elapsed_ms=int((time.perf_counter() - step_started) * 1000),
                trace_steps=collector,
            )
        except Exception:
            initial_version = VersionContext()
            logger.exception("G3 预解析版本失败")
            await emit_trace(
                hooks,
                stage="version",
                status="error",
                summary="版本范围预解析失败，将由深度检索继续定位",
                elapsed_ms=int((time.perf_counter() - step_started) * 1000),
                trace_steps=collector,
            )

    retriever = build_retriever(
        host,
        db,
        include_notices=not config.disable_notices,
        apply_version_filter=not config.disable_version_filter,
    )
    tool_context = ToolContext(
        db=db,
        retriever=retriever,
        version_resolver=host.version_resolver,
        disable_version_filter=config.disable_version_filter,
        disable_notices=config.disable_notices,
        disable_web_search=bool(getattr(host, "disable_web_search", False)),
    )
    state = AgentState(
        question=question,
        slots=slots,
        clarification_asked=clarification_asked,
        max_steps=host.agent_max_steps,
        version_context=initial_version,
    )
    executor = PlannerExecutor(
        deepseek=host.deepseek,
        registry=host.registry_factory(),
        max_steps=host.agent_max_steps,
    )

    async def trace_emitter(data: dict[str, Any]) -> None:
        await emit_trace(hooks, trace_steps=collector, **data)

    agent_result = await executor.run(
        state,
        context=tool_context,
        prior_context=prior_context,
        trace_emitter=trace_emitter,
    )
    trace["agent"] = agent_result.trace
    calls = list(agent_result.model_calls)

    if agent_result.clarification is not None:
        clarification = agent_result.clarification.to_dict()
        await emit_clarification(hooks, clarification)
        trace["clarification"] = clarification
        trace["citation_check"] = {
            "mode": "clarification",
            "has_valid_citation": False,
        }
        trace["steps"] = list(collector)
        warning = "需要你补充一项信息后继续。"
        return PipelineOutcome(
            answer=clarification["question"],
            citations=[],
            version_context=initial_version,
            trace=trace,
            has_version_conflict=initial_version.version_conflict,
            warnings=[warning],
            calls=calls,
            clarification=clarification,
        )

    if agent_result.fallback_to_g2:
        trace["fallback_reason"] = agent_result.fallback_reason
        if allow_fallback_to_g2:
            await emit_mode(hooks, "G2")
            trace["fallback_to_g2"] = True
            await emit_trace(
                hooks,
                stage="fallback_to_g2",
                status="completed",
                summary=(
                    "深度检索未收敛，切换标准检索继续查询"
                    f"（{_format_fallback_display_reason(agent_result.fallback_reason)}）"
                ),
                fallback_to_g2=True,
                fallback_reason=_format_fallback_display_reason(
                    agent_result.fallback_reason
                ),
                elapsed_ms=0,
                trace_steps=collector,
            )
            g2_outcome = await execute_g2(
                host,
                db,
                question,
                slots,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=config,
                trace_steps=collector,
            )
            g2_outcome.trace["agent"] = agent_result.trace
            g2_outcome.trace["fallback_to_g2"] = True
            g2_outcome.trace["fallback_reason"] = agent_result.fallback_reason
            g2_outcome.trace["requested_mode"] = "G3"
            g2_outcome.trace["steps"] = list(collector)
            g2_outcome.calls = [*calls, *g2_outcome.calls]
            g2_outcome.fallback_to_g2 = True
            return g2_outcome
        # AUTO 升级路径禁止 G3 -> G2 再回跑，避免 G2 -> G3 -> G2 死循环。
        trace["fallback_suppressed"] = True
        # Agent 内部虽标记回退，但实际未执行 G2，实时与历史轨迹都不应误显示“已回退”。
        agent_result.trace["fallback_to_g2"] = False
        agent_result.trace["fallback_suppressed"] = True
        collector[:] = [
            step
            for step in collector
            if not (
                step.get("stage") == "agent_step"
                and step.get("phase") == "fallback"
            )
        ]
        agent_result.trace["steps"] = [
            step
            for step in agent_result.trace.get("steps", [])
            if step.get("phase") != "fallback"
        ]
        await emit_trace(
            hooks,
            stage="fallback_suppressed",
            status="completed",
            summary=(
                "深度检索未命中补充依据"
                f"（{_format_fallback_display_reason(agent_result.fallback_reason)}）"
            ),
            fallback_to_g2=False,
            elapsed_ms=0,
            trace_steps=collector,
        )

    version_context = agent_result.version_context or initial_version
    process_context = agent_result.process_context
    evidence = agent_result.evidence
    warnings = list(version_context.warnings) if version_context else []
    trace["version"] = version_context.to_trace() if version_context else {"enabled": False}
    if process_context:
        trace["process_checklists"] = process_context
    await emit_citations(hooks, evidence)

    if not evidence and not process_context:
        answer = build_no_evidence_answer(
            version_context=version_context or VersionContext(),
            process_context=[],
        )
        if emit_no_evidence:
            await emit_trace(
                hooks,
                stage="citation_check",
                status="skipped",
                summary="未命中可用依据，跳过引用核验",
                elapsed_ms=0,
                trace_steps=collector,
            )
        if stream_tokens and emit_no_evidence:
            await emit_text_chunks(hooks, answer)
        trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
        trace["steps"] = list(collector)
        return PipelineOutcome(
            answer=answer,
            version_context=version_context,
            trace=trace,
            has_version_conflict=bool(
                version_context and version_context.version_conflict
            ),
            is_abstained=True,
            warnings=list(dict.fromkeys(warnings)),
            calls=calls,
        )

    generated = await generate_and_finalize(
        host,
        build_g3_messages(
            question,
            slots,
            evidence,
            version_context or VersionContext(),
            process_context,
            agent_observations=agent_result.state.observations,
            prior_context=prior_context,
        ),
        evidence,
        warnings,
        hooks=hooks,
        stream_tokens=stream_tokens,
        verify_citations_enabled=not config.disable_citation_verify,
        degraded_warning=(
            "生成服务暂不可用，已改为返回检索到的原文条款与流程清单。"
        ),
        log_label="G3",
        fallback_label="返回 Agent 检索结果",
        version_context=version_context,
        process_context=process_context,
        trace_steps=collector,
        evidence_warnings=_evidence_warning_map(evidence),
    )
    if generated.metadata is not None:
        calls.append(generated.metadata)
    trace["citation_check"] = generated.citation_trace
    if generated.truncated_by_max_tokens:
        trace["truncated_by_max_tokens"] = True
    if generated.degraded_mode:
        trace["degraded_mode"] = generated.degraded_mode
    trace["steps"] = list(collector)
    return PipelineOutcome(
        answer=generated.answer,
        citations=generated.citations,
        evidence=evidence,
        version_context=version_context,
        process_context=process_context,
        trace=trace,
        has_version_conflict=bool(
            version_context and version_context.version_conflict
        ),
        is_abstained=generated.is_abstained,
        degraded=generated.degraded,
        warnings=generated.warnings,
        calls=calls,
    )


async def execute_auto(
    host: PipelineHost,
    db: AsyncSession,
    *,
    question: str,
    slots: QuerySlots,
    clarification_asked: bool,
    prior_context: list[dict[str, str]],
    hooks: PipelineHooks | None,
    stream_tokens: bool,
    ablation: AblationConfig | None = None,
    route_decision: RouteDecision | None = None,
    trace_steps: list[dict[str, Any]] | None = None,
) -> PipelineOutcome:
    """按前置路由执行 G2/G3，并在 G2 零证据时最多升级一次 G3。"""

    collector = trace_steps if trace_steps is not None else []
    route_started = time.perf_counter()
    decision = route_decision or route_query(
        question,
        slots,
        prior_context=prior_context,
        clarification_asked=clarification_asked,
        web_search_available=official_web_search_available(host),
    )
    await emit_mode(hooks, decision.target_mode)
    await emit_trace(
        hooks,
        stage="routing",
        status="completed",
        summary=format_route_display_summary(decision),
        elapsed_ms=int((time.perf_counter() - route_started) * 1000),
        target_mode=decision.target_mode,
        reasons=decision.reasons,
        escalated_from_g2=decision.escalated_from_g2,
        requested_mode="AUTO",
        trace_steps=collector,
    )

    if decision.target_mode == "G3":
        outcome = await execute_g3(
            host,
            db,
            question=question,
            slots=slots,
            clarification_asked=clarification_asked,
            prior_context=prior_context,
            hooks=hooks,
            stream_tokens=stream_tokens,
            ablation=ablation,
            trace_steps=collector,
        )
        outcome.trace["routing"] = decision.to_trace()
        # G3 内部回退时实际由 G2 兜底，落库与评测统计应记为 G2。
        outcome.trace["auto_execution_mode"] = (
            "G2" if outcome.fallback_to_g2 else "G3"
        )
        outcome.trace["steps"] = list(collector)
        return outcome

    outcome = await execute_g2(
        host,
        db,
        question,
        slots,
        hooks=hooks,
        stream_tokens=stream_tokens,
        ablation=ablation,
        # AUTO 先抑制零证据文案与稀疏命中生成，升级失败时再统一输出，避免双重吐字。
        emit_no_evidence=False,
        allow_sparse_escalation=True,
        trace_steps=collector,
    )

    escalation_reason: str | None = None
    if not outcome.clarification and not _retrieval_failed(outcome):
        if not outcome.evidence:
            escalation_reason = "G2 零证据触发低置信度升级，调用 G3 Agent 重查"
        elif outcome.deferred_escalation_reason:
            escalation_reason = outcome.deferred_escalation_reason
        else:
            policy_ev = [
                item for item in outcome.evidence if item.source_type == "正式政策"
            ]
            notice_ev = [
                item for item in outcome.evidence if item.source_type != "正式政策"
            ]
            escalation_reason = await _evaluate_sparse_g2_escalation(
                db,
                question=question,
                slots=slots,
                policy_evidence=policy_ev,
                notice_evidence=notice_ev,
                retrieval_trace=outcome.trace.get("retrieval"),
            )

    if escalation_reason is None:
        if outcome.deferred_generation and outcome.evidence:
            outcome = await _complete_g2_generation(
                host,
                outcome,
                question=question,
                slots=slots,
                hooks=hooks,
                stream_tokens=stream_tokens,
                config=ablation or AblationConfig(),
                trace_steps=collector,
            )
        if (
            _retrieval_failed(outcome)
            and not outcome.evidence
            and not outcome.clarification
        ):
            await emit_trace(
                hooks,
                stage="citation_check",
                status="skipped",
                summary="检索异常，跳过引用核验",
                elapsed_ms=0,
                trace_steps=collector,
            )
        if stream_tokens and not outcome.evidence:
            await emit_text_chunks(hooks, outcome.answer)
        outcome.trace["routing"] = decision.to_trace()
        outcome.trace["auto_execution_mode"] = "G2"
        outcome.trace["steps"] = list(collector)
        return outcome

    g2_evidence_count = len(outcome.evidence)
    decision.escalated_from_g2 = True
    decision.reasons.append(escalation_reason)
    await emit_mode(hooks, "G3")
    await emit_trace(
        hooks,
        stage="routing",
        status="escalated",
        summary=format_route_display_summary(decision),
        elapsed_ms=0,
        target_mode=decision.target_mode,
        reasons=decision.reasons,
        escalated_from_g2=True,
        requested_mode="AUTO",
        trace_steps=collector,
    )

    g3_outcome: PipelineOutcome | None = None
    try:
        g3_outcome = await execute_g3(
            host,
            db,
            question=question,
            slots=slots,
            clarification_asked=clarification_asked,
            prior_context=prior_context,
            hooks=hooks,
            stream_tokens=stream_tokens,
            ablation=ablation,
            # 防死循环：升级后的 G3 不得再回退重跑 G2。
            allow_fallback_to_g2=False,
            emit_no_evidence=False,
            trace_steps=collector,
        )
    except Exception:
        logger.exception("AUTO 升级 G3 失败，复用初次 G2 结果")

    if g3_outcome is not None and (
        g3_outcome.evidence
        or g3_outcome.process_context
        or g3_outcome.clarification
    ):
        if (
            stream_tokens
            and not g3_outcome.evidence
            and g3_outcome.clarification is None
        ):
            await emit_text_chunks(hooks, g3_outcome.answer)
        g3_outcome.trace["routing"] = decision.to_trace()
        g3_outcome.trace["auto_escalation"] = {
            "escalated": True,
            "used_g3": True,
            "reason": escalation_reason,
            "g2_evidence_count": g2_evidence_count,
            "g3_evidence_count": len(g3_outcome.evidence),
        }
        g3_outcome.trace["auto_execution_mode"] = (
            "G2" if g3_outcome.fallback_to_g2 else "G3"
        )
        g3_outcome.trace["steps"] = list(collector)
        return g3_outcome

    # G3 仍失败或无证据：复用初次 G2 结果（若之前延迟了生成则补完生成），绝不重跑检索。
    await emit_mode(hooks, "G2")
    if outcome.evidence and outcome.deferred_generation:
        outcome = await _complete_g2_generation(
            host,
            outcome,
            question=question,
            slots=slots,
            hooks=hooks,
            stream_tokens=stream_tokens,
            config=ablation or AblationConfig(),
            trace_steps=collector,
        )
    elif not outcome.evidence:
        await emit_trace(
            hooks,
            stage="citation_check",
            status="skipped",
            summary="未命中可用依据，跳过引用核验",
            elapsed_ms=0,
            trace_steps=collector,
        )
        if stream_tokens:
            await emit_text_chunks(hooks, outcome.answer)
    if g3_outcome is not None:
        outcome.calls = [*outcome.calls, *g3_outcome.calls]
    outcome.trace["routing"] = decision.to_trace()
    outcome.trace["auto_escalation"] = {
        "escalated": True,
        "used_g3": False,
        "reason": "G3 未返回有效证据，复用初次 G2 结果",
        "g2_evidence_count": g2_evidence_count,
        "g3_evidence_count": len(g3_outcome.evidence) if g3_outcome else 0,
    }
    outcome.trace["auto_execution_mode"] = "G2"
    outcome.trace["steps"] = list(collector)
    return outcome


def _retrieval_failed(outcome: PipelineOutcome) -> bool:
    return _retrieval_trace_failed(outcome.trace.get("retrieval"))


async def emit_trace(
    hooks: PipelineHooks | None,
    *,
    stage: str,
    status: str,
    summary: str,
    trace_steps: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> None:
    phase = extra.get("phase") if isinstance(extra.get("phase"), str) else None
    tool_name = extra.get("tool_name") if isinstance(extra.get("tool_name"), str) else None
    step = extra.get("step") if isinstance(extra.get("step"), int) else None
    elapsed_ms = extra.get("elapsed_ms") if isinstance(extra.get("elapsed_ms"), int) else None
    title = _resolve_step_title(stage, phase, tool_name)
    if trace_steps is not None:
        _record_trace_step(
            trace_steps,
            _build_trace_step(
                stage=stage,
                status=status,
                summary=summary,
                title=title,
                elapsed_ms=elapsed_ms,
                phase=phase,
                tool_name=tool_name,
                step=step,
            ),
        )
    if hooks is None:
        return
    await hooks.trace(
        {
            "stage": stage,
            "title": title,
            "status": status,
            "summary": summary,
            **extra,
        }
    )


async def emit_citations(
    hooks: PipelineHooks | None,
    evidence: list[Evidence],
) -> None:
    await emit_citations_list(hooks, build_all_citations(evidence))


async def emit_citations_list(
    hooks: PipelineHooks | None,
    citations: list[dict[str, Any]],
) -> None:
    if hooks is None:
        return
    await hooks.citations(citations)


async def emit_clarification(
    hooks: PipelineHooks | None,
    clarification: dict[str, Any],
) -> None:
    if hooks is None:
        return
    await hooks.clarification(clarification)


async def emit_token(hooks: PipelineHooks | None, delta: str) -> None:
    if hooks is None:
        return
    await hooks.token(delta)


async def emit_mode(hooks: PipelineHooks | None, mode: str) -> None:
    if hooks is None or not mode:
        return
    await hooks.mode(mode)


async def emit_text_chunks(
    hooks: PipelineHooks | None,
    text: str,
    *,
    chunk_size: int = 36,
) -> None:
    if hooks is None or not text:
        return
    for start in range(0, len(text), chunk_size):
        await hooks.token(text[start : start + chunk_size])


def build_result_metrics(
    outcome: PipelineOutcome,
    started: float,
) -> tuple[dict[str, Any], list[str], int, int, int]:
    prompt_tokens = sum(call.prompt_tokens for call in outcome.calls)
    completion_tokens = sum(call.completion_tokens for call in outcome.calls)
    latency_ms = int((time.perf_counter() - started) * 1000)
    warnings = list(dict.fromkeys(warning for warning in outcome.warnings if warning))
    trace = outcome.trace
    trace["warnings"] = warnings
    trace["degraded"] = outcome.degraded
    trace["latency_ms"] = latency_ms
    trace["prompt_tokens"] = prompt_tokens
    trace["completion_tokens"] = completion_tokens
    trace["citation_count"] = len(outcome.citations)
    trace["evidence_counts"] = summarize_evidence_counts(outcome.evidence)
    trace["model_calls"] = [call.model_dump() for call in outcome.calls]
    trace["fallback_to_g2"] = outcome.fallback_to_g2
    if outcome.clarification:
        trace["clarification"] = outcome.clarification
    return trace, warnings, latency_ms, prompt_tokens, completion_tokens


def build_qaresult(
    outcome: PipelineOutcome,
    *,
    metrics: tuple[dict[str, Any], list[str], int, int, int],
    mode: str,
    session_id: int | None,
    record_id: int | None,
) -> QAResult:
    trace, warnings, latency_ms, prompt_tokens, completion_tokens = metrics
    return QAResult(
        answer=outcome.answer,
        citations=outcome.citations,
        session_id=session_id,
        record_id=record_id,
        mode=mode,
        has_version_conflict=outcome.has_version_conflict,
        is_abstained=outcome.is_abstained,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        trace=trace,
        degraded=outcome.degraded,
        warnings=warnings,
        clarification=outcome.clarification,
    )


def build_eval_result(
    *,
    question: str,
    mode: str,
    outcome: PipelineOutcome,
    started: float,
) -> EvalQAResult:
    prompt_tokens = sum(call.prompt_tokens for call in outcome.calls)
    completion_tokens = sum(call.completion_tokens for call in outcome.calls)
    latency_ms = int((time.perf_counter() - started) * 1000)
    warnings = list(dict.fromkeys(warning for warning in outcome.warnings if warning))
    trace = dict(outcome.trace)
    trace["warnings"] = warnings
    trace["degraded"] = outcome.degraded
    trace["latency_ms"] = latency_ms
    trace["prompt_tokens"] = prompt_tokens
    trace["completion_tokens"] = completion_tokens
    trace["citation_count"] = len(outcome.citations)
    trace["evidence_counts"] = summarize_evidence_counts(outcome.evidence)
    trace["model_calls"] = [call.model_dump() for call in outcome.calls]
    trace["fallback_to_g2"] = outcome.fallback_to_g2

    evidence_by_index = {item.index: item for item in outcome.evidence}
    citations: list[dict[str, Any]] = []
    for citation in outcome.citations:
        enriched = dict(citation)
        # 引用已连续重编号时，仍按 original_index 回查完整证据元数据。
        raw_index = citation.get("original_index", citation.get("index", 0))
        try:
            evidence = evidence_by_index.get(int(raw_index))
        except (TypeError, ValueError):
            evidence = None
        if evidence is not None:
            enriched.update(
                {
                    "doc_id": evidence.doc_id,
                    "notice_id": evidence.notice_id,
                    "source_type": evidence.source_type,
                    "clause_number": evidence.clause_number,
                    "status": evidence.status,
                    "is_expired": evidence.is_expired,
                    "source_portal": evidence.source_portal,
                }
            )
        citations.append(enriched)

    return EvalQAResult(
        question=question,
        requested_mode=str(trace.get("requested_mode", mode)),
        execution_mode=str(trace.get("execution_mode", mode)),
        answer=outcome.answer,
        citations=citations,
        retrieved=[
            {
                "rank": rank,
                "doc_id": item.doc_id,
                "notice_id": item.notice_id,
                "source_type": item.source_type,
                "doc_title": item.doc_title,
                "doc_number": item.doc_number,
                "clause_number": item.clause_number,
                "status": item.status,
                "is_expired": item.is_expired,
            }
            for rank, item in enumerate(outcome.evidence, start=1)
        ],
        evidence=outcome.evidence,
        trace=trace,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        has_version_conflict=outcome.has_version_conflict,
        is_abstained=outcome.is_abstained,
        degraded=outcome.degraded,
        warnings=warnings,
        clarification=outcome.clarification,
    )


def estimated_metadata(
    deepseek: Any,
    messages: list[dict[str, str]],
    answer: str,
    started: float,
) -> CallMetadata:
    prompt_text = "\n".join(message.get("content", "") for message in messages)
    return CallMetadata(
        provider="deepseek",
        model=getattr(deepseek, "model", "deepseek-chat"),
        latency_ms=int((time.perf_counter() - started) * 1000),
        prompt_tokens=estimate_token_count(prompt_text),
        completion_tokens=estimate_token_count(answer) if answer else 0,
        fallback_used=False,
    )


def build_degraded_answer(
    evidence: list[Evidence],
    *,
    version_context: VersionContext | None,
    process_context: list[dict[str, Any]],
) -> str:
    lines = [
        "当前生成模型暂时不可用，以下直接返回检索到的原文、版本信息与预置流程清单，"
        "未进行生成式归纳。"
    ]
    if version_context is not None:
        lines.append(
            "\n版本信息：\n" + format_version_context(version_context, evidence)
        )
    if process_context:
        lines.append(
            "\n预置流程清单（仅作办理参考）：\n"
            + format_process_context(process_context)
        )
    lines.append("\n原文证据：")
    for item in evidence:
        clause = f"，{item.clause_number}" if item.clause_number else ""
        lines.append(
            f"[{item.index}] 《{item.doc_title}》{clause}（{item.status}）：{item.content}"
        )
        if item.source_url:
            lines.append(f"    原文链接：{item.source_url}")
    return "\n".join(lines)


def build_no_evidence_answer(
    *,
    version_context: VersionContext,
    process_context: list[dict[str, Any]],
) -> str:
    lines = [NO_EVIDENCE_ANSWER]
    if version_context.warnings:
        lines.append(
            "\n版本提示：\n" + "\n".join(f"- {item}" for item in version_context.warnings)
        )
    if process_context:
        lines.append(
            "\n预置流程清单（仅作办理参考，缺失字段保持“未在公开材料中找到”）：\n"
            + format_process_context(process_context)
        )
    return "\n".join(lines)


def format_process_context(process_context: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in process_context:
        steps = item.get("steps") or {}
        lines.append(f"- {item.get('process_name')}：")
        if isinstance(steps, dict):
            for key, value in steps.items():
                if isinstance(value, list):
                    value = "；".join(str(entry) for entry in value)
                lines.append(f"  - {key}：{value}")
        else:
            lines.append(f"  - {steps}")
    return "\n".join(lines)


_IDENTITY_HINT_RE = re.compile(r"^该项政策主要适用于[^。]*以下内容供参考。?")
_HEADING_PREFIX_RE = re.compile(r"^(?:核心结论|结论)[:：]?")
_ABSTENTION_LEAD_RE = re.compile(
    r"^(?:"
    r"根据现有证据.{0,20}(?:无法|不能|不足)|"
    r"(?:无法|不能)(?:回答|提供|给出|确定|确认)|"
    r"无法据此(?:作答|回答|确认|判断)|"
    r"(?:当前|目前|本地)?收录的?(?:学校)?(?:政策|通知|制度|规定|公开材料)"
    r"(?:与通知)?中?[，,：:]?(?:没有|未(?:找到|检索到|收录|查到))|"
    r"未(?:找到|查到|查询到)(?:关于|有关)[^。；;！!？?]{0,60}?"
    r"(?:的)?(?:公开)?(?:记录|信息|资料|说明)|"
    r"(?:根据)?现有(?:编号)?(?:政策)?证据(?:中)?"
    r"(?:没有|并未|未(?:找到|检索到|提及|包含|规定|载明|明确))"
    r")"
)
_ABSTENTION_LOCAL_RE = re.compile(
    r"根据现有证据.{0,20}(无法|不能|不足)|"
    r"^(无法|不能)(回答|提供|给出|确定|确认)|"
    r"无法据此(?:作答|回答|确认|判断)|"
    r"未(?:找到|查到|查询到)(?:关于|有关)[^。；;！!？?]{0,60}?"
    r"(?:的)?(?:公开)?(?:记录|信息|资料|说明)|"
    r"证据不足|未检索到|没有足够证据|"
    r"未(?:找到|查到|查询到)(?:相关|对应|适用)|未收录(?:相关|该)"
)
# 仅在明确声明“部分可确认”或正文给出可核实数据时，才把局部缺失说明视为有效作答。
_PARTIAL_ANSWER_RE = re.compile(
    r"部分(?:可确认|可核实)|"
    r"以下(?:为|是)?部分(?:可确认|确认|信息|数据)|"
    r"仅能确认|仅可确认"
)
_PARTIAL_LIMITATION_RE = re.compile(
    r"部分(?:可确认|可核实|信息|数据|统计|结果|内容|省份|地区)|"
    r"以下(?:为|是|仅)?部分|未包含完整|未包含全部|未覆盖完整|"
    r"尚未完整|不够完整|不完整|仅能确认|仅可确认|"
    r"仅(?:包含|覆盖|列出|提供)部分"
)
_SUBSTANTIVE_DATA_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|％|人|名|元|万元|亿|个|项|条|次|天|周|年|月|日|学分|分|小时|档|类)|"
    r"百分之[零〇一二三四五六七八九十百\d]+|"
    r"第[零〇一二三四五六七八九十百\d]+(?:条|款|项|章)"
)


_ARCHIVED_SCOPE_RE = re.compile(r"现行(?:有效)?|当期|最新")
_ARCHIVED_REFERENCE_RE = re.compile(
    r"往期归档|历史参考|历史信息|曾载明|曾提及|发布的《"
)


def _is_partial_cited_answer(answer: str, lead: str) -> bool:
    """带有效引用的局部局限说明是否仍给出了可确认事实/数据。"""

    if not _PARTIAL_LIMITATION_RE.search(lead):
        return False
    if _PARTIAL_ANSWER_RE.search(lead):
        return True
    stripped = CITATION_RE.sub("", answer)
    return bool(_SUBSTANTIVE_DATA_RE.search(stripped))


def _is_archived_reference_cited_answer(answer: str, lead: str) -> bool:
    """带有效引用的归档参考回答（仅声明无现行版本但给出历史通知事实）不视作拒答。"""

    if not _ARCHIVED_SCOPE_RE.search(lead):
        return False
    if not _ARCHIVED_REFERENCE_RE.search(answer):
        return False
    stripped = CITATION_RE.sub("", answer)
    return bool(_SUBSTANTIVE_DATA_RE.search(stripped))


def _looks_like_abstention(
    answer: str,
    *,
    has_valid_citations: bool | None = None,
) -> bool:
    """识别回答开头的明确拒答/证据不足，避免把局部说明或归档参考误判为整体拒答。"""

    compact = re.sub(r"[#*>`\s]+", "", answer)
    # 剥离身份差异提示与开篇标题，让真正的结论句位于 lead 首位。
    normalized = _IDENTITY_HINT_RE.sub("", compact, count=1)
    normalized = _HEADING_PREFIX_RE.sub("", normalized, count=1)
    lead = normalized[:160]
    cited = (
        bool(has_valid_citations)
        if has_valid_citations is not None
        else bool(CITATION_RE.search(answer))
    )
    # 只认剥离前缀后的开篇结论，避免把末尾“注意事项”里的局部缺失误判为拒答。
    if _ABSTENTION_LEAD_RE.match(lead):
        if cited and (
            _is_partial_cited_answer(answer, lead)
            or _is_archived_reference_cited_answer(answer, lead)
        ):
            # 局部可确认信息或附带时效提醒的往期归档参考属于有效作答而非整体拒答。
            return False
        return True
    if len(compact) >= 80 and (cited or CITATION_RE.search(answer)):
        # 长回答已有有效引用时，只认开头的明确拒答；
        # “未检索到某窗口”“证据不足”等更可能是局部限制说明。
        return False
    if cited and _PARTIAL_LIMITATION_RE.search(compact[:200]):
        return False
    return bool(_ABSTENTION_LOCAL_RE.search(compact[:200]))
