"""G0–G3 问答编排、SSE 流式事件与失败降级。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.notice import ProcessChecklist
from app.models.qa import QaRecord, QaSession
from app.services.agent.planner_executor import PlannerExecutor
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.grounding.citation_verifier import (
    CITATION_RE,
    append_answer_limitations,
    build_all_citations,
    build_unverified_citations,
    verify_citations,
)
from app.services.ingestion.chunker import estimate_token_count
from app.services.llm.client import CallMetadata
from app.services.qa.ablation import AblationConfig, resolve_mode
from app.services.qa.prompts import (
    build_g0_messages,
    build_g1_messages,
    build_g2_messages,
    build_g3_messages,
    format_version_context,
)
from app.services.retrieval.bm25_index import bm25_index
from app.services.retrieval.hybrid_retriever import HybridRetriever, RetrievalError
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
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
PROCESS_KEYWORDS = {
    "缓考申请": ("缓考",),
    "勤工助学申请": ("勤工助学", "勤工俭学"),
    "成绩证明开具": ("成绩证明", "成绩单"),
    "休学办理": ("休学",),
    "复学办理": ("复学",),
    "奖助学金申请": ("奖助学金", "奖学金", "助学金", "资助"),
    "转专业申请": ("转专业", "专业分流", "大类分流"),
    "综合测评与评优": ("综合测评", "评优", "评奖评优", "荣誉称号", "优秀学生"),
    "学生违纪申诉": ("违纪", "申诉", "处分"),
    "补考与重修办理": ("补考", "重修"),
}


@dataclass(slots=True)
class StreamEvent:
    event: str
    data: dict[str, Any]


@dataclass(slots=True)
class PipelineHooks:
    on_trace: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    on_citations: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None
    on_clarification: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    on_token: Callable[[str], Awaitable[None]] | None = None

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


@dataclass(slots=True)
class GenerationResult:
    answer: str
    metadata: CallMetadata
    interrupted: bool = False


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


class QAService:
    """统一编排槽位、版本过滤、检索、Agent、生成与引用校验。"""

    def __init__(
        self,
        *,
        deepseek: Any,
        embedding: Any,
        reranker: Any,
        bm25: Any = bm25_index,
        retriever_factory: Any = HybridRetriever,
        version_resolver: VersionResolver | None = None,
        registry_factory: Callable[[], Any] = build_default_registry,
        agent_max_steps: int = 4,
    ) -> None:
        self.deepseek = deepseek
        self.embedding = embedding
        self.reranker = reranker
        self.bm25 = bm25
        self.retriever_factory = retriever_factory
        self.version_resolver = version_resolver or VersionResolver()
        self.registry_factory = registry_factory
        self.agent_max_steps = agent_max_steps

    async def ask(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        user_id: int | None = None,
        clarification_asked: bool = False,
        ablation: str | AblationConfig | None = None,
        persist: bool = True,
    ) -> QAResult:
        started = time.perf_counter()
        question = question.strip()
        slots = extract_slots(
            question,
            grade_hint=grade,
            student_type_hint=student_type,
        )
        qa_session: QaSession | None = None
        if persist:
            qa_session = await self._resolve_session(
                db,
                session_id=session_id,
                user_id=user_id,
                question=question,
            )
            effective_clarification = (
                clarification_asked
                or await self._has_prior_clarification(db, qa_session.id)
            )
            prior_context = await self._load_prior_context(db, qa_session.id)
        else:
            effective_clarification = clarification_asked
            prior_context = []

        outcome = await self._execute(
            db,
            question=question,
            mode=mode,
            slots=slots,
            clarification_asked=effective_clarification,
            prior_context=prior_context,
            hooks=None,
            stream_tokens=False,
            ablation=ablation,
        )
        if qa_session is None:
            return _build_qaresult(
                outcome,
                metrics=_result_metrics(outcome, started),
                mode=str(outcome.trace.get("execution_mode", mode)),
                session_id=None,
                record_id=None,
            )
        return await self._persist(
            db,
            qa_session=qa_session,
            question=question,
            mode=str(outcome.trace.get("execution_mode", mode)),
            slots=slots,
            outcome=outcome,
            started=started,
        )

    async def evaluate(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        grade: str | None = None,
        student_type: str | None = None,
        clarification_asked: bool = False,
        ablation: str | AblationConfig | None = None,
    ) -> EvalQAResult:
        """内部评测入口：单轮执行且不写入 qa_sessions/qa_records。"""

        started = time.perf_counter()
        normalized_question = question.strip()
        slots = extract_slots(
            normalized_question,
            grade_hint=grade,
            student_type_hint=student_type,
        )
        outcome = await self._execute(
            db,
            question=normalized_question,
            mode=mode,
            slots=slots,
            clarification_asked=clarification_asked,
            prior_context=[],
            hooks=None,
            stream_tokens=False,
            ablation=ablation,
        )
        return _build_eval_result(
            question=normalized_question,
            mode=mode,
            outcome=outcome,
            started=started,
        )

    async def stream_ask(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        user_id: int | None = None,
        clarification_asked: bool = False,
        ablation: str | AblationConfig | None = None,
        persist: bool = True,
    ) -> AsyncIterator[StreamEvent]:
        """以队列桥接流水线回调，实时产出标准 SSE 事件。"""

        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        async def push(kind: str, data: Any) -> None:
            await queue.put((kind, data))

        async def runner() -> None:
            try:
                started = time.perf_counter()
                normalized_question = question.strip()
                slots = extract_slots(
                    normalized_question,
                    grade_hint=grade,
                    student_type_hint=student_type,
                )
                qa_session: QaSession | None = None
                if persist:
                    qa_session = await self._resolve_session(
                        db,
                        session_id=session_id,
                        user_id=user_id,
                        question=normalized_question,
                    )
                    effective_clarification = (
                        clarification_asked
                        or await self._has_prior_clarification(db, qa_session.id)
                    )
                    prior_context = await self._load_prior_context(db, qa_session.id)
                else:
                    effective_clarification = clarification_asked
                    prior_context = []
                hooks = PipelineHooks(
                    on_trace=lambda data: push("trace", data),
                    on_citations=lambda data: push("citations", {"citations": data}),
                    on_clarification=lambda data: push("clarification", data),
                    on_token=lambda data: push("token", {"delta": data}),
                )
                outcome = await self._execute(
                    db,
                    question=normalized_question,
                    mode=mode,
                    slots=slots,
                    clarification_asked=effective_clarification,
                    prior_context=prior_context,
                    hooks=hooks,
                    stream_tokens=True,
                    ablation=ablation,
                )
                if qa_session is None:
                    result = _build_qaresult(
                        outcome,
                        metrics=_result_metrics(outcome, started),
                        mode=str(outcome.trace.get("execution_mode", mode)),
                        session_id=None,
                        record_id=None,
                    )
                else:
                    result = await self._persist(
                        db,
                        qa_session=qa_session,
                        question=normalized_question,
                        mode=str(outcome.trace.get("execution_mode", mode)),
                        slots=slots,
                        outcome=outcome,
                        started=started,
                    )
                await queue.put(("__done__", result))
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await db.rollback()
                raise
            except AppError as exc:
                with contextlib.suppress(Exception):
                    await db.rollback()
                await queue.put(("__error__", (exc.code, exc.message)))
            except Exception:
                logger.exception("SSE 问答流水线异常")
                with contextlib.suppress(Exception):
                    await db.rollback()
                await queue.put(("__error__", ("STREAM_ERROR", "流式回答生成失败，请稍后重试")))

        task = asyncio.create_task(runner())
        try:
            while True:
                try:
                    kind, data = await asyncio.wait_for(queue.get(), timeout=15.0)
                except TimeoutError:
                    # SSE 注释帧：防止反向代理因空闲断开长连接。
                    yield StreamEvent("__heartbeat__", {})
                    continue
                if kind == "__done__":
                    yield StreamEvent("done", _done_payload(data))
                    break
                if kind == "__error__":
                    code, message = data
                    yield StreamEvent(
                        "done",
                        {
                            "qa_record_id": None,
                            "session_id": None,
                            "answer": "",
                            "has_version_conflict": False,
                            "is_abstained": True,
                            "latency_ms": 0,
                            "tokens": {"prompt_tokens": 0, "completion_tokens": 0},
                            "degraded": True,
                            "error": {"code": code, "message": message},
                        },
                    )
                    break
                yield StreamEvent(kind, data)
        finally:
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _execute(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        slots: QuerySlots,
        clarification_asked: bool,
        prior_context: list[dict[str, str]],
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        ablation: str | AblationConfig | None = None,
    ) -> PipelineOutcome:
        try:
            resolved = resolve_mode(mode, ablation)
        except ValueError as exc:
            raise AppError(422, "INVALID_MODE", str(exc)) from exc

        execution_mode = resolved.execution_mode
        if execution_mode == "G0":
            outcome = await self._execute_g0(
                question,
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
        elif execution_mode == "G1":
            outcome = await self._execute_g1(
                db,
                question,
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
        elif execution_mode == "G2":
            outcome = await self._execute_g2(
                db,
                question,
                slots,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=resolved.ablation,
            )
        else:
            outcome = await self._execute_g3(
                db,
                question=question,
                slots=slots,
                clarification_asked=clarification_asked,
                prior_context=prior_context,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=resolved.ablation,
            )
        outcome.trace["requested_mode"] = resolved.requested_mode
        outcome.trace["execution_mode"] = execution_mode
        outcome.trace["ablation"] = resolved.ablation.to_trace()
        outcome.trace["fallback_to_g2"] = outcome.fallback_to_g2
        return outcome

    async def _execute_g0(
        self,
        question: str,
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
    ) -> PipelineOutcome:
        trace: dict[str, Any] = {
            "mode": "G0",
            "retrieval": {"enabled": False},
            "model_calls": [],
            "warnings": [],
        }
        await _emit_trace(
            hooks,
            stage="generate",
            status="running",
            summary="调用纯生成模型",
            elapsed_ms=0,
        )
        await _emit_citations(hooks, [])
        try:
            generation = await self._generate_text(
                build_g0_messages(question),
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
            trace["citation_check"] = {
                "mode": "G0",
                "has_valid_citation": False,
            }
            return PipelineOutcome(
                answer=generation.answer,
                citations=[],
                trace=trace,
                calls=[generation.metadata],
                degraded=generation.interrupted,
                warnings=["生成流中断，回答可能不完整。"] if generation.interrupted else [],
            )
        except Exception as exc:
            logger.warning("G0 生成服务不可用：%s", exc)
            if stream_tokens:
                await _emit_text_chunks(hooks, G0_UNAVAILABLE_ANSWER)
            trace["degraded_mode"] = "generation_unavailable_g0"
            return PipelineOutcome(
                answer=G0_UNAVAILABLE_ANSWER,
                citations=[],
                trace=trace,
                is_abstained=True,
                degraded=True,
                warnings=["DeepSeek 生成服务不可用，G0 无法生成回答。"],
            )

    async def _execute_g1(
        self,
        db: AsyncSession,
        question: str,
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
    ) -> PipelineOutcome:
        trace: dict[str, Any] = {
            "mode": "G1",
            "version": {"enabled": False},
            "model_calls": [],
            "warnings": [],
        }
        stage_started = time.perf_counter()
        await _emit_trace(
            hooks,
            stage="prepare",
            status="running",
            summary="G1 纯向量检索",
            elapsed_ms=0,
        )
        bundle = await self._vector_only_retrieval(db, question)
        trace["retrieval"] = bundle.trace
        evidence = bundle.all_evidence
        await _emit_trace(
            hooks,
            stage="retrieval",
            status="completed",
            summary=(
                f"G1 向量召回 {len(evidence)} 条证据；"
                f"检索错误：{bundle.trace.get('error', '无')}"
            ),
            elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
        )
        await _emit_citations(hooks, evidence)
        warnings: list[str] = []
        if not evidence:
            if stream_tokens:
                await _emit_text_chunks(hooks, NO_EVIDENCE_ANSWER)
            trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
            trace["warnings"] = ["G1 纯向量检索未返回证据。"]
            return PipelineOutcome(
                answer=NO_EVIDENCE_ANSWER,
                evidence=[],
                trace=trace,
                is_abstained=True,
                warnings=["G1 纯向量检索未返回证据。"],
            )

        try:
            generation = await self._generate_text(
                build_g1_messages(question, evidence),
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
            answer, citations, warnings, citation_trace, abstained = (
                await self._finalize_generated_answer(
                    generation.answer,
                    evidence,
                    [],
                    hooks=hooks,
                    stream_tokens=stream_tokens,
                )
            )
            if generation.interrupted:
                warnings.append("生成流中断，回答可能不完整。")
            trace["citation_check"] = citation_trace
            return PipelineOutcome(
                answer=answer,
                citations=citations,
                evidence=evidence,
                trace=trace,
                is_abstained=abstained,
                degraded=generation.interrupted,
                warnings=warnings,
                calls=[generation.metadata],
            )
        except Exception as exc:
            logger.warning("G1 生成服务不可用，返回纯检索结果：%s", exc)
            answer = _build_degraded_answer(
                evidence,
                version_context=None,
                process_context=[],
            )
            if stream_tokens:
                await _emit_text_chunks(hooks, answer)
            warning = "DeepSeek 生成服务不可用，已降级返回原文条款。"
            trace["citation_check"] = {
                "mode": "retrieval_only",
                "has_valid_citation": bool(evidence),
            }
            trace["degraded_mode"] = "retrieval_only"
            return PipelineOutcome(
                answer=answer,
                citations=build_all_citations(evidence),
                evidence=evidence,
                trace=trace,
                degraded=True,
                warnings=[warning],
            )

    async def _execute_g2(
        self,
        db: AsyncSession,
        question: str,
        slots: QuerySlots,
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        ablation: AblationConfig | None = None,
    ) -> PipelineOutcome:
        config = ablation or AblationConfig()
        trace: dict[str, Any] = {
            "mode": "G2",
            "model_calls": [],
            "warnings": [],
        }
        stage_started = time.perf_counter()
        retriever = self._build_retriever(
            db,
            include_notices=not config.disable_notices,
            apply_version_filter=not config.disable_version_filter,
        )
        await _emit_trace(
            hooks,
            stage="prepare",
            status="running",
            summary="解析版本并检索证据",
            elapsed_ms=0,
        )
        if config.disable_version_filter:
            version_context = VersionContext()
        else:
            version_context = await self.version_resolver.resolve(
                db,
                slots,
                question=question,
            )
        trace["version"] = version_context.to_trace()
        await _emit_trace(
            hooks,
            stage="version",
            status="completed",
            summary=(
                f"有效文档 {len(version_context.valid_doc_ids)} 个；"
                f"版本冲突：{version_context.version_conflict}"
            ),
            elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
        )
        process_context = await self._load_process_context(db, question, slots)
        if process_context:
            trace["process_checklists"] = process_context
        bundle = await retriever.retrieve(question, slots, version_context)
        trace["retrieval"] = bundle.trace
        evidence = bundle.all_evidence
        await _emit_trace(
            hooks,
            stage="retrieval",
            status="completed",
            summary=(
                f"政策证据 {len(bundle.policy_evidence)} 条，通知证据 "
                f"{len(bundle.notice_evidence)} 条"
            ),
            elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
        )
        await _emit_citations(hooks, evidence)
        warnings = list(version_context.warnings)
        warnings.extend(
            f"通知「{item.doc_title}」已过期，仅可作为历史参考。"
            for item in bundle.notice_evidence
            if item.is_expired
        )
        if not evidence:
            answer = _build_no_evidence_answer(
                version_context=version_context,
                process_context=process_context,
            )
            if stream_tokens:
                await _emit_text_chunks(hooks, answer)
            trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
            return PipelineOutcome(
                answer=answer,
                version_context=version_context,
                process_context=process_context,
                trace=trace,
                has_version_conflict=version_context.version_conflict,
                is_abstained=True,
                warnings=list(dict.fromkeys(warnings)),
            )

        try:
            generation = await self._generate_text(
                build_g2_messages(
                    question,
                    slots,
                    evidence,
                    version_context,
                    process_context,
                ),
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
            answer, citations, warnings, citation_trace, abstained = (
                await self._finalize_generated_answer(
                    generation.answer,
                    evidence,
                    warnings,
                    hooks=hooks,
                    stream_tokens=stream_tokens,
                    verify_citations_enabled=not config.disable_citation_verify,
                )
            )
            if generation.interrupted:
                warnings.append("生成流中断，回答可能不完整。")
            trace["citation_check"] = citation_trace
            return PipelineOutcome(
                answer=answer,
                citations=citations,
                evidence=evidence,
                version_context=version_context,
                process_context=process_context,
                trace=trace,
                has_version_conflict=version_context.version_conflict,
                is_abstained=abstained,
                degraded=generation.interrupted,
                warnings=warnings,
                calls=[generation.metadata],
            )
        except Exception as exc:
            logger.warning("G2 生成服务不可用，返回纯检索结果：%s", exc)
            answer = _build_degraded_answer(
                evidence,
                version_context=version_context,
                process_context=process_context,
            )
            if stream_tokens:
                await _emit_text_chunks(hooks, answer)
            warning = (
                "DeepSeek 生成服务不可用，已降级返回原文条款、版本关系与流程清单。"
            )
            trace["citation_check"] = {
                "mode": "retrieval_only",
                "has_valid_citation": bool(evidence),
            }
            trace["degraded_mode"] = "retrieval_only"
            return PipelineOutcome(
                answer=answer,
                citations=build_all_citations(evidence),
                evidence=evidence,
                version_context=version_context,
                process_context=process_context,
                trace=trace,
                has_version_conflict=version_context.version_conflict,
                degraded=True,
                warnings=list(dict.fromkeys([*warnings, warning])),
            )

    async def _execute_g3(
        self,
        db: AsyncSession,
        *,
        question: str,
        slots: QuerySlots,
        clarification_asked: bool,
        prior_context: list[dict[str, str]],
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        ablation: AblationConfig | None = None,
    ) -> PipelineOutcome:
        config = ablation or AblationConfig()
        trace: dict[str, Any] = {
            "mode": "G3",
            "model_calls": [],
            "warnings": [],
            "fallback_to_g2": False,
        }
        stage_started = time.perf_counter()
        await _emit_trace(
            hooks,
            stage="prepare",
            status="running",
            summary="初始化 G3 Agent",
            elapsed_ms=0,
        )
        if config.disable_version_filter:
            initial_version = VersionContext()
            trace["version"] = initial_version.to_trace()
            await _emit_trace(
                hooks,
                stage="version",
                status="completed",
                summary="版本过滤已消融",
                elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
            )
        else:
            try:
                initial_version = await self.version_resolver.resolve(
                    db,
                    slots,
                    question=question,
                )
                trace["version"] = initial_version.to_trace()
                await _emit_trace(
                    hooks,
                    stage="version",
                    status="completed",
                    summary=f"预解析有效文档 {len(initial_version.valid_doc_ids)} 个",
                    elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
                )
            except Exception:
                initial_version = VersionContext()
                logger.exception("G3 预解析版本失败")

        retriever = self._build_retriever(
            db,
            include_notices=not config.disable_notices,
            apply_version_filter=not config.disable_version_filter,
        )
        tool_context = ToolContext(
            db=db,
            retriever=retriever,
            version_resolver=self.version_resolver,
            disable_version_filter=config.disable_version_filter,
        )
        state = AgentState(
            question=question,
            slots=slots,
            clarification_asked=clarification_asked,
            max_steps=self.agent_max_steps,
        )
        executor = PlannerExecutor(
            deepseek=self.deepseek,
            registry=self.registry_factory(),
            max_steps=self.agent_max_steps,
        )

        async def trace_emitter(data: dict[str, Any]) -> None:
            await _emit_trace(hooks, **data)

        agent_result = await executor.run(
            state,
            context=tool_context,
            prior_context=prior_context,
            trace_emitter=trace_emitter if hooks is not None else None,
        )
        trace["agent"] = agent_result.trace
        calls = list(agent_result.model_calls)

        if agent_result.clarification is not None:
            clarification = agent_result.clarification.to_dict()
            await _emit_clarification(hooks, clarification)
            trace["clarification"] = clarification
            trace["citation_check"] = {
                "mode": "clarification",
                "has_valid_citation": False,
            }
            warning = "关键槽位缺失，已触发单次追问。"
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
            trace["fallback_to_g2"] = True
            trace["fallback_reason"] = agent_result.fallback_reason
            await _emit_trace(
                hooks,
                stage="fallback_to_g2",
                status="completed",
                summary=f"Agent 回退 G2：{agent_result.fallback_reason or '未收敛'}",
                fallback_to_g2=True,
                elapsed_ms=int((time.perf_counter() - stage_started) * 1000),
            )
            g2_outcome = await self._execute_g2(
                db,
                question,
                slots,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=config,
            )
            g2_outcome.trace["agent"] = agent_result.trace
            g2_outcome.trace["fallback_to_g2"] = True
            g2_outcome.trace["fallback_reason"] = agent_result.fallback_reason
            g2_outcome.trace["requested_mode"] = "G3"
            g2_outcome.calls = [*calls, *g2_outcome.calls]
            g2_outcome.fallback_to_g2 = True
            return g2_outcome

        version_context = agent_result.version_context or initial_version
        process_context = agent_result.process_context
        evidence = agent_result.evidence
        warnings = list(version_context.warnings) if version_context else []
        warnings.extend(
            f"通知「{item.doc_title}」已过期，仅可作为历史参考。"
            for item in evidence
            if item.is_expired
        )
        trace["version"] = version_context.to_trace() if version_context else {"enabled": False}
        if process_context:
            trace["process_checklists"] = process_context
        await _emit_citations(hooks, evidence)

        if not evidence and not process_context:
            answer = _build_no_evidence_answer(
                version_context=version_context or VersionContext(),
                process_context=[],
            )
            if stream_tokens:
                await _emit_text_chunks(hooks, answer)
            trace["citation_check"] = {"mode": "no_evidence", "has_valid_citation": False}
            return PipelineOutcome(
                answer=answer,
                version_context=version_context,
                trace=trace,
                has_version_conflict=bool(
                    version_context and version_context.version_conflict
                ),
                is_abstained=True,
                warnings=list(dict.fromkeys([*warnings, "Agent 未收集到可用证据。"])),
                calls=calls,
            )

        try:
            generation = await self._generate_text(
                build_g3_messages(
                    question,
                    slots,
                    evidence,
                    version_context or VersionContext(),
                    process_context,
                    agent_observations=agent_result.state.observations,
                    prior_context=prior_context,
                ),
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
            calls.append(generation.metadata)
            answer, citations, warnings, citation_trace, abstained = (
                await self._finalize_generated_answer(
                    generation.answer,
                    evidence,
                    warnings,
                    hooks=hooks,
                    stream_tokens=stream_tokens,
                    verify_citations_enabled=not config.disable_citation_verify,
                )
            )
            if generation.interrupted:
                warnings.append("生成流中断，回答可能不完整。")
            trace["citation_check"] = citation_trace
            return PipelineOutcome(
                answer=answer,
                citations=citations,
                evidence=evidence,
                version_context=version_context,
                process_context=process_context,
                trace=trace,
                has_version_conflict=bool(
                    version_context and version_context.version_conflict
                ),
                is_abstained=abstained,
                degraded=generation.interrupted,
                warnings=warnings,
                calls=calls,
            )
        except Exception as exc:
            logger.warning("G3 生成服务不可用，返回 Agent 检索结果：%s", exc)
            answer = _build_degraded_answer(
                evidence,
                version_context=version_context,
                process_context=process_context,
            )
            if stream_tokens:
                await _emit_text_chunks(hooks, answer)
            warning = "DeepSeek 生成服务不可用，已降级返回 Agent 检索原文与流程清单。"
            trace["citation_check"] = {
                "mode": "retrieval_only",
                "has_valid_citation": bool(evidence),
            }
            trace["degraded_mode"] = "retrieval_only"
            return PipelineOutcome(
                answer=answer,
                citations=build_all_citations(evidence),
                evidence=evidence,
                version_context=version_context,
                process_context=process_context,
                trace=trace,
                has_version_conflict=bool(
                    version_context and version_context.version_conflict
                ),
                degraded=True,
                warnings=list(dict.fromkeys([*warnings, warning])),
                calls=calls,
            )

    async def _finalize_generated_answer(
        self,
        raw_answer: str,
        evidence: list[Evidence],
        base_warnings: list[str],
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        verify_citations_enabled: bool = True,
    ) -> tuple[str, list[dict[str, Any]], list[str], dict[str, Any], bool]:
        if not verify_citations_enabled:
            citations = build_unverified_citations(raw_answer, evidence)
            if stream_tokens:
                await _emit_citations_list(hooks, citations)
            return (
                raw_answer.strip(),
                citations,
                list(base_warnings),
                {
                    "mode": "disabled_by_ablation",
                    "has_valid_citation": bool(citations),
                    "referenced_indices": [item["index"] for item in citations],
                },
                _looks_like_abstention(raw_answer),
            )

        verification = verify_citations(raw_answer, evidence)
        warnings = list(
            dict.fromkeys(
                warning
                for warning in [*verification.warnings, *base_warnings]
                if warning
            )
        )
        answer = append_answer_limitations(
            verification.answer,
            warnings=warnings,
        )
        suffix = answer[len(verification.answer) :]
        if stream_tokens and suffix:
            await _emit_text_chunks(hooks, suffix)
        if stream_tokens:
            # 流式阶段先发过全量证据；这里用校验后的权威引用覆盖前端展示。
            await _emit_citations_list(hooks, verification.citations)
        return (
            answer,
            verification.citations,
            warnings,
            verification.to_trace(),
            _looks_like_abstention(verification.answer),
        )

    async def _generate_text(
        self,
        messages: list[dict[str, str]],
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        temperature: float = 0.1,
        max_tokens: int = 1200,
    ) -> GenerationResult:
        started = time.perf_counter()
        if stream_tokens:
            stream_method = getattr(self.deepseek, "stream_chat", None)
            if callable(stream_method):
                parts: list[str] = []
                metadata: CallMetadata | None = None
                try:
                    async for chunk in stream_method(
                        messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    ):
                        delta = getattr(chunk, "delta", "")
                        if delta:
                            parts.append(delta)
                            await _emit_token(hooks, delta)
                        if getattr(chunk, "metadata", None) is not None:
                            metadata = chunk.metadata
                except Exception as exc:
                    if not parts:
                        raise
                    logger.warning("DeepSeek 流式生成中断：%s", exc)
                    note = "\n\n[生成中断，以下内容可能不完整]"
                    await _emit_text_chunks(hooks, note)
                    return GenerationResult(
                        answer="".join(parts) + note,
                        metadata=metadata or _estimated_metadata(
                            self.deepseek,
                            messages,
                            "".join(parts),
                            started,
                        ),
                        interrupted=True,
                    )
                if not parts:
                    raise RuntimeError("DeepSeek 流式返回为空")
                return GenerationResult(
                    answer="".join(parts),
                    metadata=metadata or _estimated_metadata(
                        self.deepseek,
                        messages,
                        "".join(parts),
                        started,
                    ),
                )

        result = await self.deepseek.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        if stream_tokens:
            await _emit_text_chunks(hooks, result.content)
        return GenerationResult(answer=result.content, metadata=result.metadata)

    async def _vector_only_retrieval(
        self,
        db: AsyncSession,
        question: str,
    ) -> RetrievalBundle:
        retriever = self._build_retriever(db)
        try:
            return await retriever.retrieve_vector_only(question)
        except RetrievalError as exc:
            logger.warning("G1 向量检索失败：%s", exc)
            return RetrievalBundle(trace={"mode": "G1_vector_only", "error": str(exc)})

    def _build_retriever(
        self,
        db: AsyncSession,
        *,
        include_notices: bool = True,
        apply_version_filter: bool = True,
    ) -> Any:
        return self.retriever_factory(
            db,
            embedding_client=self.embedding,
            reranker=self.reranker,
            deepseek=self.deepseek,
            bm25=self.bm25,
            include_notices=include_notices,
            apply_version_filter=apply_version_filter,
        )

    async def _resolve_session(
        self,
        db: AsyncSession,
        *,
        session_id: int | None,
        user_id: int | None,
        question: str,
    ) -> QaSession:
        if session_id is not None:
            qa_session = await db.get(QaSession, session_id)
            if qa_session is None:
                raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
            if qa_session.user_id != user_id:
                raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")
            return qa_session

        qa_session = QaSession(
            user_id=user_id,
            title=question[:50] or "新会话",
        )
        db.add(qa_session)
        await db.flush()
        return qa_session

    async def validate_session_access(
        self,
        db: AsyncSession,
        *,
        session_id: int | None,
        user_id: int | None,
    ) -> None:
        """流式响应开始前完成会话归属校验，保证错误可按统一 JSON 返回。"""

        if session_id is None:
            return
        qa_session = await db.get(QaSession, session_id)
        if qa_session is None:
            raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
        if qa_session.user_id != user_id:
            raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")

    async def _load_prior_context(
        self,
        db: AsyncSession,
        session_id: int,
    ) -> list[dict[str, str]]:
        records = list(
            await db.scalars(
                select(QaRecord)
                .where(QaRecord.session_id == session_id)
                .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
                .limit(2)
            )
        )
        return [
            {
                "question": record.question,
                "answer": record.answer[:800],
                "mode": record.mode,
            }
            for record in reversed(records)
        ]

    async def _has_prior_clarification(
        self,
        db: AsyncSession,
        session_id: int,
    ) -> bool:
        latest = await db.scalar(
            select(QaRecord)
            .where(QaRecord.session_id == session_id)
            .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
            .limit(1)
        )
        if latest is None:
            return False
        return bool((latest.trace_json or {}).get("clarification"))

    async def _load_process_context(
        self,
        db: AsyncSession,
        question: str,
        slots: QuerySlots,
    ) -> list[dict[str, Any]]:
        checklists = list(
            await db.scalars(select(ProcessChecklist).order_by(ProcessChecklist.id))
        )
        matched: list[ProcessChecklist] = []
        for checklist in checklists:
            if checklist.process_name in question:
                matched.append(checklist)
                continue
            keywords = PROCESS_KEYWORDS.get(checklist.process_name, ())
            if any(keyword in question for keyword in keywords):
                matched.append(checklist)
                continue
            if slots.policy_topic and slots.policy_topic in checklist.process_name:
                matched.append(checklist)
        return [
            {
                "process_name": checklist.process_name,
                "category": checklist.category,
                "steps": checklist.steps_json,
                "updated_at": checklist.updated_at.isoformat()
                if checklist.updated_at
                else None,
            }
            for checklist in matched[:2]
        ]

    async def _persist(
        self,
        db: AsyncSession,
        *,
        qa_session: QaSession,
        question: str,
        mode: str,
        slots: QuerySlots,
        outcome: PipelineOutcome,
        started: float,
    ) -> QAResult:
        metrics = _result_metrics(outcome, started)
        trace, _, latency_ms, prompt_tokens, completion_tokens = metrics
        record = QaRecord(
            session_id=qa_session.id,
            question=question,
            answer=outcome.answer,
            mode=mode,
            slots_json=slots.to_dict(),
            citations_json=outcome.citations,
            trace_json=trace,
            has_version_conflict=outcome.has_version_conflict,
            is_abstained=outcome.is_abstained,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        db.add(record)
        qa_session.updated_at = datetime.now(UTC)
        if qa_session.title == "新会话":
            qa_session.title = question[:50] or "新会话"
        await db.commit()
        await db.refresh(record)
        return _build_qaresult(
            outcome,
            metrics=metrics,
            mode=mode,
            session_id=qa_session.id,
            record_id=record.id,
        )


def _result_metrics(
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
    trace["model_calls"] = [call.model_dump() for call in outcome.calls]
    trace["fallback_to_g2"] = outcome.fallback_to_g2
    if outcome.clarification:
        trace["clarification"] = outcome.clarification
    return trace, warnings, latency_ms, prompt_tokens, completion_tokens


def _build_qaresult(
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


async def _emit_trace(
    hooks: PipelineHooks | None,
    *,
    stage: str,
    status: str,
    summary: str,
    **extra: Any,
) -> None:
    if hooks is None:
        return
    await hooks.trace(
        {
            "stage": stage,
            "status": status,
            "summary": summary,
            **extra,
        }
    )


async def _emit_citations(
    hooks: PipelineHooks | None,
    evidence: list[Evidence],
) -> None:
    await _emit_citations_list(hooks, build_all_citations(evidence))


async def _emit_citations_list(
    hooks: PipelineHooks | None,
    citations: list[dict[str, Any]],
) -> None:
    if hooks is None:
        return
    await hooks.citations(citations)


async def _emit_clarification(
    hooks: PipelineHooks | None,
    clarification: dict[str, Any],
) -> None:
    if hooks is None:
        return
    await hooks.clarification(clarification)


async def _emit_token(hooks: PipelineHooks | None, delta: str) -> None:
    if hooks is None:
        return
    await hooks.token(delta)


async def _emit_text_chunks(
    hooks: PipelineHooks | None,
    text: str,
    *,
    chunk_size: int = 36,
) -> None:
    if hooks is None or not text:
        return
    for start in range(0, len(text), chunk_size):
        await hooks.token(text[start : start + chunk_size])


def _build_eval_result(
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
    trace["model_calls"] = [call.model_dump() for call in outcome.calls]
    trace["fallback_to_g2"] = outcome.fallback_to_g2

    evidence_by_index = {item.index: item for item in outcome.evidence}
    citations: list[dict[str, Any]] = []
    for citation in outcome.citations:
        enriched = dict(citation)
        evidence = evidence_by_index.get(int(citation.get("index", 0)))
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


def _done_payload(result: QAResult) -> dict[str, Any]:
    return {
        "qa_record_id": result.record_id,
        "record_id": result.record_id,
        "session_id": result.session_id,
        "mode": result.mode,
        "answer": result.answer,
        "has_version_conflict": result.has_version_conflict,
        "is_abstained": result.is_abstained,
        "latency_ms": result.latency_ms,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "tokens": {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
        },
        "degraded": result.degraded,
        "clarification": result.clarification,
        "warnings": result.warnings,
    }


def _estimated_metadata(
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


def _build_degraded_answer(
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
            + _format_process_context(process_context)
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


def _build_no_evidence_answer(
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
            + _format_process_context(process_context)
        )
    return "\n".join(lines)


def _format_process_context(process_context: list[dict[str, Any]]) -> str:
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


def _looks_like_abstention(answer: str) -> bool:
    """识别回答开头的明确拒答/证据不足，避免把局部说明误判为整体拒答。"""

    compact = re.sub(r"[#*>`\s]+", "", answer)
    head = compact[:200]
    if len(compact) >= 80 and CITATION_RE.search(answer):
        # 长回答已有有效引用时，只认开头的明确拒答；
        # “未检索到某窗口”“证据不足”等更可能是局部限制说明。
        return bool(
            re.search(
                r"^(?:根据现有证据.{0,20}(?:无法|不能|不足)|"
                r"(?:无法|不能)(?:回答|提供|给出|确定|确认))",
                head,
            )
        )
    pattern = re.compile(
        r"根据现有证据.{0,20}(无法|不能|不足)|"
        r"^(无法|不能)(回答|提供|给出|确定|确认)|"
        r"证据不足|未检索到|没有足够证据"
    )
    return bool(pattern.search(head))
