"""G0–G3 问答服务入口：会话、检索、生成与流式回答编排。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError
from app.models.qa import QaRecord, QaSession
from app.services.agent.tools import build_default_registry
from app.services.qa.ablation import AblationConfig, resolve_mode
from app.services.qa.pipelines import (
    EvalQAResult,
    GenerationResult,
    PipelineHooks,
    PipelineOutcome,
    QAResult,
    _looks_like_abstention,
    build_eval_result,
    build_qaresult,
    build_result_metrics,
    build_retriever,
    execute_auto,
    execute_g0,
    execute_g1,
    execute_g2,
    execute_g3,
    finalize_generated_answer,
    generate_text,
    vector_only_retrieval,
)
from app.services.qa.process_matcher import PROCESS_KEYWORDS, load_process_context
from app.services.qa.router import route_query
from app.services.qa.session_store import (
    check_prior_clarification,
    check_session_access,
    create_streaming_qa_record,
    finalize_qa_record,
    mark_qa_record_terminal,
    maybe_refine_session_title,
    persist_qa_record,
    read_prior_context,
    resolve_qa_session,
)
from app.services.qa.stream_bridge import (
    StreamEvent,
    StreamRun,
    StreamRunManager,
    build_aborted_payload,
    build_done_payload,
    build_error_payload,
    stream_pipeline_events,
    subscribe_run_events,
)
from app.services.retrieval.bm25_index import bm25_index
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.official_web_search import official_web_search_available
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import QuerySlots
from app.services.retrieval.version_resolver import VersionResolver

logger = logging.getLogger(__name__)

__all__ = [
    "EvalQAResult",
    "PROCESS_KEYWORDS",
    "QAResult",
    "QAService",
    "StreamEvent",
    "_looks_like_abstention",
]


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
        agent_max_steps: int = 6,
        session_factory: Any = None,
        disable_web_search: bool = False,
    ) -> None:
        self.deepseek = deepseek
        self.embedding = embedding
        self.reranker = reranker
        self.bm25 = bm25
        self.retriever_factory = retriever_factory
        self.version_resolver = version_resolver or VersionResolver()
        self.registry_factory = registry_factory
        self.agent_max_steps = agent_max_steps
        self.disable_web_search = disable_web_search
        # 独立会话工厂供后台标题精炼与流式解耦任务使用，避免阻塞主请求事务。
        self.session_factory = session_factory
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.stream_manager = StreamRunManager()

    async def ask(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        student_type_explicit: bool = False,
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
            student_type_explicit=student_type_explicit,
        )
        qa_session: QaSession | None = None
        if persist:
            qa_session = await resolve_qa_session(
                db,
                session_id=session_id,
                user_id=user_id,
                question=question,
            )
            # 仅当本次请求显式标记为回答追问时才视为已追问，避免新问题/重试被误抑制。
            effective_clarification = clarification_asked
            prior_context = await read_prior_context(db, qa_session.id)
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
            return build_qaresult(
                outcome,
                metrics=build_result_metrics(outcome, started),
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
        return build_eval_result(
            question=normalized_question,
            mode=mode,
            outcome=outcome,
            started=started,
        )

    def _resolve_session_factory(self, db: AsyncSession) -> Any:
        if self.session_factory is not None:
            return self.session_factory
        async_bind = getattr(db, "bind", None)
        if async_bind is not None and hasattr(async_bind, "sync_engine"):
            return async_sessionmaker(
                bind=async_bind,
                class_=AsyncSession,
                expire_on_commit=False,
                autoflush=False,
            )
        from app.core.database import AsyncSessionLocal

        return AsyncSessionLocal

    async def start_stream(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        student_type_explicit: bool = False,
        user_id: int | None = None,
        clarification_asked: bool = False,
        ablation: str | AblationConfig | None = None,
    ) -> StreamRun:
        """先提交占位会话与记录，再启动与 SSE 订阅解耦的后台生成任务。"""

        started = time.perf_counter()
        normalized_question = question.strip()
        try:
            resolved = resolve_mode(mode, ablation)
        except ValueError as exc:
            raise AppError(422, "INVALID_MODE", str(exc)) from exc

        slots = extract_slots(
            normalized_question,
            grade_hint=grade,
            student_type_hint=student_type,
            student_type_explicit=student_type_explicit,
        )
        # qa_records.mode 受 CHECK (mode IN ('G0','G1','G2','G3')) 约束，AUTO 预占位先记 G3。
        initial_mode = (
            "G3" if resolved.execution_mode == "AUTO" else resolved.execution_mode
        )
        qa_session, record = await create_streaming_qa_record(
            db,
            session_id=session_id,
            user_id=user_id,
            question=normalized_question,
            mode=initial_mode,
            slots=slots,
            initial_trace={
                "requested_mode": resolved.requested_mode,
                "execution_mode": initial_mode,
                "clarification_asked": clarification_asked,
            },
        )
        bg_session_factory = self._resolve_session_factory(db)
        run = StreamRun(
            record_id=record.id,
            session_id=qa_session.id,
            user_id=user_id,
            mode=initial_mode,
            requested_mode=resolved.requested_mode,
            started_at=started,
        )
        self.stream_manager.register(run)

        async def _emit(kind: str, data: dict[str, Any]) -> None:
            run.record_and_broadcast(StreamEvent(kind, data))

        async def _update_mode(execution_mode: str) -> None:
            if execution_mode in {"G0", "G1", "G2", "G3"}:
                run.mode = execution_mode

        hooks = PipelineHooks(
            on_trace=lambda data: _emit("trace", data),
            on_citations=lambda data: _emit("citations", {"citations": data}),
            on_clarification=lambda data: _emit("clarification", data),
            on_token=lambda data: _emit("token", {"delta": data}),
            on_mode=_update_mode,
        )

        async def _persist_terminal(
            *,
            status: str,
            error_code: str,
            error_message: str | None,
            settle_status: str,
        ) -> None:
            partial_trace: dict[str, Any] = {
                "requested_mode": run.requested_mode,
                "execution_mode": run.mode,
                "clarification_asked": clarification_asked,
                "steps": run.build_persisted_steps(settle_status),
                "evidence_counts": run.evidence_counts
                or {"policy": 0, "notice": 0, "total": 0},
            }
            if run.clarification is not None:
                partial_trace["clarification"] = run.clarification
            if status == "failed" and error_message:
                partial_trace["error"] = {
                    "code": error_code,
                    "message": error_message,
                }
            try:
                async with bg_session_factory() as cleanup_db:
                    await mark_qa_record_terminal(
                        cleanup_db,
                        record_id=run.record_id,
                        status="aborted" if status == "aborted" else "failed",
                        answer=run.accumulated_text,
                        citations=list(run.latest_citations or []),
                        trace=partial_trace,
                        latency_ms=run.elapsed_ms(),
                        error_message=error_message,
                        mode=run.mode,
                    )
            except Exception:
                logger.exception(
                    "流式问答终态落库失败 record_id=%s status=%s",
                    run.record_id,
                    status,
                )

        async def _background_runner() -> None:
            try:
                async with bg_session_factory() as bg_db:
                    prior_context = await read_prior_context(
                        bg_db,
                        run.session_id,
                        exclude_record_id=run.record_id,
                    )
                    outcome = await self._execute(
                        bg_db,
                        question=normalized_question,
                        mode=mode,
                        slots=slots,
                        clarification_asked=clarification_asked,
                        prior_context=prior_context,
                        hooks=hooks,
                        stream_tokens=True,
                        ablation=ablation,
                    )
                    effective_mode = str(
                        outcome.trace.get("execution_mode", initial_mode)
                    )
                    run.mode = effective_mode
                    metrics = build_result_metrics(outcome, started)
                    trace, _, latency_ms, prompt_tokens, completion_tokens = metrics
                    persisted = await finalize_qa_record(
                        bg_db,
                        record_id=run.record_id,
                        mode=effective_mode,
                        slots=slots,
                        outcome=outcome,
                        trace=trace,
                        latency_ms=latency_ms,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        status="completed",
                    )
                    if persisted is None:
                        run.finish(
                            StreamEvent(
                                "done",
                                build_error_payload(
                                    "RECORD_DELETED",
                                    "会话已被删除",
                                    session_id=run.session_id,
                                    record_id=run.record_id,
                                    mode=effective_mode,
                                    latency_ms=latency_ms,
                                ),
                            )
                        )
                        return
                    result = build_qaresult(
                        outcome,
                        metrics=metrics,
                        mode=effective_mode,
                        session_id=run.session_id,
                        record_id=persisted.id,
                    )
                    run.finish(StreamEvent("done", build_done_payload(result)))
                    self._schedule_title_refinement(
                        session_id=run.session_id,
                        question=normalized_question,
                        session_factory=bg_session_factory,
                    )
            except asyncio.CancelledError:
                if run.cancelled:
                    await _persist_terminal(
                        status="aborted",
                        error_code="STREAM_ABORTED",
                        error_message="已停止生成",
                        settle_status="skipped",
                    )
                    run.finish(
                        StreamEvent(
                            "done",
                            build_aborted_payload(
                                session_id=run.session_id,
                                record_id=run.record_id,
                                mode=run.mode,
                                answer=run.accumulated_text,
                                citations=list(run.latest_citations or []),
                                latency_ms=run.elapsed_ms(),
                                evidence_counts=run.evidence_counts,
                            ),
                        )
                    )
                else:
                    restart_message = "服务重启，流式回答已中断，请重试"
                    await _persist_terminal(
                        status="failed",
                        error_code="STREAM_INTERRUPTED",
                        error_message=restart_message,
                        settle_status="error",
                    )
                    run.finish(
                        StreamEvent(
                            "done",
                            build_error_payload(
                                "STREAM_INTERRUPTED",
                                restart_message,
                                session_id=run.session_id,
                                record_id=run.record_id,
                                answer=run.accumulated_text,
                                citations=run.latest_citations,
                                mode=run.mode,
                                latency_ms=run.elapsed_ms(),
                                evidence_counts=run.evidence_counts,
                            ),
                        )
                    )
            except AppError as exc:
                await _persist_terminal(
                    status="failed",
                    error_code=exc.code,
                    error_message=exc.message,
                    settle_status="error",
                )
                run.finish(
                    StreamEvent(
                        "done",
                        build_error_payload(
                            exc.code,
                            exc.message,
                            session_id=run.session_id,
                            record_id=run.record_id,
                            answer=run.accumulated_text,
                            citations=run.latest_citations,
                            mode=run.mode,
                            latency_ms=run.elapsed_ms(),
                            evidence_counts=run.evidence_counts,
                        ),
                    )
                )
            except Exception:
                logger.exception(
                    "后台 SSE 问答流水线异常 record_id=%s",
                    run.record_id,
                )
                message = "流式回答生成失败，请稍后重试"
                await _persist_terminal(
                    status="failed",
                    error_code="STREAM_ERROR",
                    error_message=message,
                    settle_status="error",
                )
                run.finish(
                    StreamEvent(
                        "done",
                        build_error_payload(
                            "STREAM_ERROR",
                            message,
                            session_id=run.session_id,
                            record_id=run.record_id,
                            answer=run.accumulated_text,
                            citations=run.latest_citations,
                            mode=run.mode,
                            latency_ms=run.elapsed_ms(),
                            evidence_counts=run.evidence_counts,
                        ),
                    )
                )
            finally:
                if not run.finished:
                    run.finish(
                        StreamEvent(
                            "done",
                            build_error_payload(
                                "STREAM_ERROR",
                                "流式回答已中断，请稍后重试",
                                session_id=run.session_id,
                                record_id=run.record_id,
                                answer=run.accumulated_text,
                                citations=run.latest_citations,
                                mode=run.mode,
                                latency_ms=run.elapsed_ms(),
                                evidence_counts=run.evidence_counts,
                            ),
                        )
                    )
                self.stream_manager.schedule_eviction(run.record_id)

        run.task = asyncio.create_task(
            _background_runner(),
            name=f"qa-stream-run-{run.record_id}",
        )
        return run

    async def cancel_record_stream(
        self,
        db: AsyncSession,
        *,
        record_id: int,
    ) -> QaRecord | None:
        """显式取消指定记录的后台流式任务并确保数据库中状态为 aborted。"""

        existing_run = self.stream_manager.get(record_id)
        await self.stream_manager.cancel(record_id)
        db.expire_all()
        record = await db.get(QaRecord, record_id)
        if record is None:
            return None
        if record.status == "streaming":
            record = await mark_qa_record_terminal(
                db,
                record_id=record_id,
                status="aborted",
                answer=record.answer or "",
                citations=list(record.citations_json or []),
                trace=dict(record.trace_json or {}),
                latency_ms=record.latency_ms,
                error_message="已停止生成",
                mode=existing_run.mode if existing_run is not None else None,
            )
        return record

    async def stream_ask(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        student_type_explicit: bool = False,
        user_id: int | None = None,
        clarification_asked: bool = False,
        ablation: str | AblationConfig | None = None,
        persist: bool = True,
    ) -> AsyncIterator[StreamEvent]:
        """以队列桥接流水线回调，实时产出标准 SSE 事件。"""

        if persist:
            run = await self.start_stream(
                db,
                question=question,
                mode=mode,
                session_id=session_id,
                grade=grade,
                student_type=student_type,
                student_type_explicit=student_type_explicit,
                user_id=user_id,
                clarification_asked=clarification_asked,
                ablation=ablation,
            )
            async for event in subscribe_run_events(run):
                yield event
            return

        async def run_ephemeral(hooks: PipelineHooks) -> QAResult:
            started = time.perf_counter()
            normalized_question = question.strip()
            slots = extract_slots(
                normalized_question,
                grade_hint=grade,
                student_type_hint=student_type,
                student_type_explicit=student_type_explicit,
            )
            outcome = await self._execute(
                db,
                question=normalized_question,
                mode=mode,
                slots=slots,
                clarification_asked=clarification_asked,
                prior_context=[],
                hooks=hooks,
                stream_tokens=True,
                ablation=ablation,
            )
            return build_qaresult(
                outcome,
                metrics=build_result_metrics(outcome, started),
                mode=str(outcome.trace.get("execution_mode", mode)),
                session_id=None,
                record_id=None,
            )

        async for event in stream_pipeline_events(db, run_ephemeral):
            yield event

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
        if execution_mode == "AUTO":
            decision = route_query(
                question,
                slots,
                prior_context=prior_context,
                clarification_asked=clarification_asked,
                web_search_available=official_web_search_available(self),
            )
            outcome = await execute_auto(
                self,
                db,
                question=question,
                slots=slots,
                clarification_asked=clarification_asked,
                prior_context=prior_context,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=resolved.ablation,
                route_decision=decision,
            )
            # 落库与响应使用实际执行模式；路由目标仍保留在 trace["routing"]。
            execution_mode = str(
                outcome.trace.get("auto_execution_mode")
                or outcome.trace.get("mode")
                or decision.target_mode
            )
            if execution_mode not in {"G2", "G3"}:
                execution_mode = decision.target_mode
        elif execution_mode == "G0":
            outcome = await execute_g0(
                self,
                question,
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
        elif execution_mode == "G1":
            outcome = await execute_g1(
                self,
                db,
                question,
                hooks=hooks,
                stream_tokens=stream_tokens,
            )
        elif execution_mode == "G2":
            outcome = await execute_g2(
                self,
                db,
                question,
                slots,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=resolved.ablation,
            )
        else:
            outcome = await execute_g3(
                self,
                db,
                question=question,
                slots=slots,
                clarification_asked=clarification_asked,
                prior_context=prior_context,
                hooks=hooks,
                stream_tokens=stream_tokens,
                ablation=resolved.ablation,
            )
            # 显式 G3 发生回退时实际由 G2 完成回答，与 AUTO 路径保持一致。
            if outcome.fallback_to_g2:
                execution_mode = "G2"
        outcome.trace["requested_mode"] = resolved.requested_mode
        outcome.trace["execution_mode"] = execution_mode
        outcome.trace["ablation"] = resolved.ablation.to_trace()
        outcome.trace["fallback_to_g2"] = outcome.fallback_to_g2
        outcome.trace["clarification_asked"] = clarification_asked
        return outcome

    async def _execute_g0(
        self,
        question: str,
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
    ) -> PipelineOutcome:
        return await execute_g0(
            self,
            question,
            hooks=hooks,
            stream_tokens=stream_tokens,
        )

    async def _execute_g1(
        self,
        db: AsyncSession,
        question: str,
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
    ) -> PipelineOutcome:
        return await execute_g1(
            self,
            db,
            question,
            hooks=hooks,
            stream_tokens=stream_tokens,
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
        return await execute_g2(
            self,
            db,
            question,
            slots,
            hooks=hooks,
            stream_tokens=stream_tokens,
            ablation=ablation,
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
        return await execute_g3(
            self,
            db,
            question=question,
            slots=slots,
            clarification_asked=clarification_asked,
            prior_context=prior_context,
            hooks=hooks,
            stream_tokens=stream_tokens,
            ablation=ablation,
        )

    async def _finalize_generated_answer(
        self,
        raw_answer: str,
        evidence: list[Any],
        base_warnings: list[str],
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        verify_citations_enabled: bool = True,
        evidence_warnings: dict[int, list[str]] | None = None,
    ) -> tuple[str, list[dict[str, Any]], list[str], dict[str, Any], bool]:
        return await finalize_generated_answer(
            raw_answer,
            evidence,
            base_warnings,
            hooks=hooks,
            stream_tokens=stream_tokens,
            verify_citations_enabled=verify_citations_enabled,
            evidence_warnings=evidence_warnings,
        )

    async def _generate_text(
        self,
        messages: list[dict[str, str]],
        *,
        hooks: PipelineHooks | None,
        stream_tokens: bool,
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> GenerationResult:
        return await generate_text(
            self.deepseek,
            messages,
            hooks=hooks,
            stream_tokens=stream_tokens,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    async def _vector_only_retrieval(
        self,
        db: AsyncSession,
        question: str,
    ) -> Any:
        return await vector_only_retrieval(self, db, question)

    def _build_retriever(
        self,
        db: AsyncSession,
        *,
        include_notices: bool = True,
        apply_version_filter: bool = True,
    ) -> Any:
        return build_retriever(
            self,
            db,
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
        return await resolve_qa_session(
            db,
            session_id=session_id,
            user_id=user_id,
            question=question,
        )

    async def validate_session_access(
        self,
        db: AsyncSession,
        *,
        session_id: int | None,
        user_id: int | None,
    ) -> None:
        """流式响应开始前完成会话归属校验，保证错误可按统一 JSON 返回。"""

        await check_session_access(
            db,
            session_id=session_id,
            user_id=user_id,
        )

    async def _load_prior_context(
        self,
        db: AsyncSession,
        session_id: int,
    ) -> list[dict[str, str]]:
        return await read_prior_context(db, session_id)

    async def _has_prior_clarification(
        self,
        db: AsyncSession,
        session_id: int,
    ) -> bool:
        return await check_prior_clarification(db, session_id)

    async def _load_process_context(
        self,
        db: AsyncSession,
        question: str,
        slots: QuerySlots,
    ) -> list[dict[str, Any]]:
        return await load_process_context(db, question, slots)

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
        metrics = build_result_metrics(outcome, started)
        trace, _, latency_ms, prompt_tokens, completion_tokens = metrics
        record = await persist_qa_record(
            db,
            qa_session=qa_session,
            question=question,
            mode=mode,
            slots=slots,
            outcome=outcome,
            trace=trace,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        # 首轮落库后在独立 AsyncSession 后台精炼标题，不阻塞 done 事件与取消流程。
        self._schedule_title_refinement(
            session_id=qa_session.id,
            question=question,
        )
        return build_qaresult(
            outcome,
            metrics=metrics,
            mode=mode,
            session_id=qa_session.id,
            record_id=record.id,
        )

    def _schedule_title_refinement(
        self,
        *,
        session_id: int,
        question: str,
        session_factory: Any = None,
    ) -> None:
        effective_factory = self.session_factory or session_factory
        if effective_factory is None:
            return
        if self.deepseek is None or not getattr(self.deepseek, "is_configured", False):
            return

        async def runner() -> None:
            try:
                async with effective_factory() as background_db:
                    qa_session = await background_db.get(QaSession, session_id)
                    if qa_session is None:
                        return
                    await maybe_refine_session_title(
                        background_db,
                        deepseek=self.deepseek,
                        qa_session=qa_session,
                        question=question,
                    )
            except Exception:
                logger.warning("会话标题后台精炼失败，不影响回答结果", exc_info=True)

        task = asyncio.create_task(
            runner(),
            name=f"session-title-refine-{session_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
