"""SSE 流式事件桥接：心跳保活、后台解耦缓冲、多订阅续流与取消收口。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.core.errors import AppError
from app.services.qa.pipelines import PipelineHooks, QAResult

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models.qa import QaRecord

logger = logging.getLogger(__name__)

HEARTBEAT_TIMEOUT_SECONDS = 15.0
STREAM_EVICTION_DELAY_SECONDS = 60.0
STREAM_CANCEL_TIMEOUT_SECONDS = 5.0


@dataclass(slots=True)
class StreamEvent:
    event: str
    data: dict[str, Any]


def build_session_payload(*, session_id: int, record_id: int) -> dict[str, Any]:
    return {"session_id": session_id, "record_id": record_id}


def build_done_payload(
    result: QAResult,
    *,
    status: str = "completed",
) -> dict[str, Any]:
    return {
        "status": status,
        "qa_record_id": result.record_id,
        "record_id": result.record_id,
        "session_id": result.session_id,
        "mode": result.mode,
        "answer": result.answer,
        # 与正文同步下发重编号后的权威引用，供前端 done 时校准。
        "citations": result.citations,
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
        "evidence_counts": result.trace.get("evidence_counts")
        or {"policy": 0, "notice": 0, "total": 0},
    }


def build_aborted_payload(
    *,
    session_id: int,
    record_id: int,
    mode: str,
    answer: str,
    citations: list[dict[str, Any]],
    latency_ms: int,
    evidence_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    return {
        "status": "aborted",
        "qa_record_id": record_id,
        "record_id": record_id,
        "session_id": session_id,
        "mode": mode,
        "answer": answer,
        "citations": citations,
        "has_version_conflict": False,
        "is_abstained": False,
        "latency_ms": latency_ms,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0},
        "degraded": False,
        "clarification": None,
        "warnings": [],
        "evidence_counts": evidence_counts
        or {"policy": 0, "notice": 0, "total": 0},
    }


def build_error_payload(
    code: str,
    message: str,
    *,
    session_id: int | None = None,
    record_id: int | None = None,
    answer: str = "",
    citations: list[dict[str, Any]] | None = None,
    mode: str | None = None,
    latency_ms: int = 0,
    evidence_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    return {
        "status": "failed",
        "qa_record_id": record_id,
        "record_id": record_id,
        "session_id": session_id,
        "mode": mode,
        "answer": answer,
        "citations": list(citations or []),
        "has_version_conflict": False,
        "is_abstained": True,
        "latency_ms": latency_ms,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0},
        "degraded": True,
        "clarification": None,
        "warnings": [],
        "evidence_counts": evidence_counts
        or {"policy": 0, "notice": 0, "total": 0},
        "error": {"code": code, "message": message},
    }


def build_terminal_trace_events(record: QaRecord) -> list[StreamEvent]:
    """从数据库终态记录回放 trace 步骤，补齐内存缓冲逐出或重启后的续流展示。"""

    trace = record.trace_json if isinstance(record.trace_json, dict) else {}
    raw_steps = trace.get("steps")
    if not isinstance(raw_steps, list):
        return []
    fallback_suppressed = trace.get("fallback_suppressed") is True
    if record.status == "failed":
        settled_running = "error"
    elif record.status == "aborted":
        settled_running = "skipped"
    else:
        settled_running = "completed"

    events: list[StreamEvent] = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            continue
        stage = raw.get("stage")
        if stage == "fallback_suppressed":
            continue
        if fallback_suppressed and (
            raw.get("phase") == "fallback"
            or (stage == "agent_step" and raw.get("title") == "检索回退")
        ):
            continue
        payload = dict(raw)
        if not isinstance(stage, str) or not stage:
            payload["stage"] = "agent_step"
        if payload.get("status") == "running":
            payload["status"] = settled_running
        events.append(StreamEvent("trace", payload))
    return events


def build_done_payload_from_record(record: QaRecord) -> dict[str, Any]:
    """从数据库终态记录构造标准 done 载荷，供续流时直接收口。"""

    trace = record.trace_json if isinstance(record.trace_json, dict) else {}
    prompt_tokens = int(record.prompt_tokens or 0)
    completion_tokens = int(record.completion_tokens or 0)
    raw_warnings = trace.get("warnings")
    warnings = (
        [item for item in raw_warnings if isinstance(item, str) and item]
        if isinstance(raw_warnings, list)
        else []
    )
    raw_clarification = trace.get("clarification")
    clarification = raw_clarification if isinstance(raw_clarification, dict) else None
    raw_counts = trace.get("evidence_counts")
    evidence_counts = (
        raw_counts
        if isinstance(raw_counts, dict)
        else {"policy": 0, "notice": 0, "total": 0}
    )
    payload: dict[str, Any] = {
        "status": record.status,
        "qa_record_id": record.id,
        "record_id": record.id,
        "session_id": record.session_id,
        "mode": record.mode,
        "answer": record.answer or "",
        "citations": list(record.citations_json or []),
        "has_version_conflict": bool(record.has_version_conflict),
        "is_abstained": bool(record.is_abstained),
        "latency_ms": int(record.latency_ms or 0),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "tokens": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
        "degraded": bool(trace.get("degraded", False)),
        "clarification": clarification,
        "warnings": warnings,
        "evidence_counts": evidence_counts,
    }
    if record.status == "failed":
        raw_error = trace.get("error")
        if isinstance(raw_error, dict) and raw_error.get("message"):
            payload["error"] = {
                "code": str(raw_error.get("code") or "STREAM_ERROR"),
                "message": str(raw_error["message"]),
            }
        else:
            payload["error"] = {
                "code": "STREAM_ERROR",
                "message": record.error_message or "流式回答已中断，请稍后重试",
            }
    return payload


@dataclass
class StreamRun:
    """单条问答记录对应的进程级事件缓冲与多订阅者状态。"""

    record_id: int
    session_id: int
    user_id: int | None
    mode: str
    requested_mode: str
    started_at: float = field(default_factory=time.perf_counter)
    trace_events: list[dict[str, Any]] = field(default_factory=list)
    latest_citations: list[dict[str, Any]] | None = None
    clarification: dict[str, Any] | None = None
    accumulated_text: str = ""
    evidence_counts: dict[str, int] | None = None
    done_event: StreamEvent | None = None
    finished: bool = False
    cancelled: bool = False
    subscribers: set[asyncio.Queue[StreamEvent | None]] = field(default_factory=set)
    task: asyncio.Task[None] | None = None
    finished_signal: asyncio.Event = field(default_factory=asyncio.Event)

    def elapsed_ms(self) -> int:
        return max(0, int((time.perf_counter() - self.started_at) * 1000))

    def record_and_broadcast(self, event: StreamEvent) -> None:
        """同步写入缓冲并扇出至当前全部订阅者（单线程事件循环内无竞态）。"""

        if self.finished:
            return
        if event.event == "trace":
            snapshot = dict(event.data)
            self.trace_events.append(snapshot)
            counts = snapshot.get("evidence_counts")
            if isinstance(counts, dict):
                self.evidence_counts = {
                    "policy": int(counts.get("policy", 0) or 0),
                    "notice": int(counts.get("notice", 0) or 0),
                    "total": int(counts.get("total", 0) or 0),
                }
        elif event.event == "citations":
            raw = event.data.get("citations")
            if isinstance(raw, list):
                self.latest_citations = [dict(item) for item in raw]
        elif event.event == "clarification":
            self.clarification = dict(event.data)
        elif event.event == "token":
            delta = event.data.get("delta")
            if isinstance(delta, str) and delta:
                self.accumulated_text += delta

        for queue in list(self.subscribers):
            queue.put_nowait(event)

    def finish(self, done_event: StreamEvent) -> None:
        """写入终态 done 事件并唤醒所有在线订阅者退出。"""

        if self.finished:
            return
        self.done_event = done_event
        self.finished = True
        for queue in list(self.subscribers):
            queue.put_nowait(done_event)
            queue.put_nowait(None)
        self.subscribers.clear()
        self.finished_signal.set()

    def subscribe(
        self,
    ) -> tuple[list[StreamEvent], asyncio.Queue[StreamEvent | None] | None]:
        """构建回放快照并按需登记实时订阅队列。"""

        replay: list[StreamEvent] = [
            StreamEvent(
                "session",
                build_session_payload(
                    session_id=self.session_id,
                    record_id=self.record_id,
                ),
            )
        ]
        for trace in self.trace_events:
            replay.append(StreamEvent("trace", dict(trace)))
        if self.latest_citations is not None:
            replay.append(
                StreamEvent(
                    "citations",
                    {"citations": [dict(item) for item in self.latest_citations]},
                )
            )
        if self.clarification is not None:
            replay.append(StreamEvent("clarification", dict(self.clarification)))
        if self.accumulated_text:
            replay.append(StreamEvent("token", {"delta": self.accumulated_text}))

        if self.finished:
            if self.done_event is not None:
                replay.append(self.done_event)
            return replay, None

        queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        self.subscribers.add(queue)
        return replay, queue

    def unsubscribe(
        self,
        queue: asyncio.Queue[StreamEvent | None] | None,
    ) -> None:
        """仅移除当前 SSE 订阅者，绝不取消后台生成任务。"""

        if queue is not None:
            self.subscribers.discard(queue)

    def build_persisted_steps(self, settle_status: str) -> list[dict[str, Any]]:
        """将缓冲的流式 trace 事件折叠为与 pipelines 一致的落库步骤列表。"""

        steps: list[dict[str, Any]] = []
        fallback_suppressed = False
        for raw in self.trace_events:
            stage = raw.get("stage")
            if stage == "fallback_suppressed":
                fallback_suppressed = True
                steps = [
                    item
                    for item in steps
                    if item.get("phase") != "fallback"
                    and not (
                        item.get("stage") == "agent_step"
                        and item.get("title") == "检索回退"
                    )
                ]
                continue
            status = raw.get("status")
            entry = dict(raw)
            if stage != "agent_step" and status != "running":
                replaced = False
                for idx in range(len(steps) - 1, -1, -1):
                    if (
                        steps[idx].get("stage") == stage
                        and steps[idx].get("status") == "running"
                    ):
                        steps[idx] = entry
                        replaced = True
                        break
                if replaced:
                    continue
            steps.append(entry)

        if fallback_suppressed:
            steps = [
                item
                for item in steps
                if item.get("phase") != "fallback"
                and not (
                    item.get("stage") == "agent_step"
                    and item.get("title") == "检索回退"
                )
            ]

        for item in steps:
            if item.get("status") == "running":
                item["status"] = settle_status
        return steps


class StreamRunManager:
    """进程级流式生成任务注册表，持有强引用防止任务被 GC。"""

    def __init__(self) -> None:
        self._runs: dict[int, StreamRun] = {}
        self._cleanup_tasks: set[asyncio.Task[None]] = set()

    def register(self, run: StreamRun) -> None:
        self._runs[run.record_id] = run

    def get(self, record_id: int) -> StreamRun | None:
        return self._runs.get(record_id)

    def has_active(self, record_id: int) -> bool:
        run = self._runs.get(record_id)
        return bool(run is not None and not run.finished)

    def active_record_ids(self) -> set[int]:
        return {
            record_id
            for record_id, run in self._runs.items()
            if not run.finished
        }

    def schedule_eviction(
        self,
        record_id: int,
        *,
        delay: float = STREAM_EVICTION_DELAY_SECONDS,
    ) -> None:
        """终态短时保留内存缓冲，覆盖刷新间隙的续流请求后自动回收。"""

        async def evict() -> None:
            try:
                await asyncio.sleep(delay)
                run = self._runs.get(record_id)
                if run is not None and run.finished:
                    self._runs.pop(record_id, None)
            except asyncio.CancelledError:
                return

        task = asyncio.create_task(evict(), name=f"qa-stream-evict-{record_id}")
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    async def cancel(
        self,
        record_id: int,
        *,
        timeout: float = STREAM_CANCEL_TIMEOUT_SECONDS,
    ) -> bool:
        """显式取消后台生成任务并等待其完成 aborted 落库。"""

        run = self._runs.get(record_id)
        if run is None or run.finished:
            return False
        run.cancelled = True
        task = run.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        if not run.finished:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(run.finished_signal.wait(), timeout=1.0)
        return True

    async def cancel_many(
        self,
        record_ids: Iterable[int],
        *,
        timeout: float = STREAM_CANCEL_TIMEOUT_SECONDS,
    ) -> None:
        targets = [
            record_id
            for record_id in dict.fromkeys(int(item) for item in record_ids)
            if self.has_active(record_id)
        ]
        if not targets:
            return
        await asyncio.gather(
            *(self.cancel(record_id, timeout=timeout) for record_id in targets),
            return_exceptions=True,
        )

    async def shutdown(
        self,
        *,
        timeout: float = STREAM_CANCEL_TIMEOUT_SECONDS,
    ) -> None:
        """应用退出时有序取消所有后台流任务与回收定时器。"""

        active_tasks = [
            run.task
            for run in list(self._runs.values())
            if run.task is not None and not run.task.done()
        ]
        for task in active_tasks:
            task.cancel()
        if active_tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*active_tasks, return_exceptions=True),
                    timeout=timeout,
                )
        evict_tasks = list(self._cleanup_tasks)
        for task in evict_tasks:
            task.cancel()
        if evict_tasks:
            await asyncio.gather(*evict_tasks, return_exceptions=True)
        self._runs.clear()


async def subscribe_run_events(
    run: StreamRun,
    *,
    heartbeat_timeout: float = HEARTBEAT_TIMEOUT_SECONDS,
) -> AsyncIterator[StreamEvent]:
    """回放已缓冲事件并实时接续；客户端断开仅注销订阅，不中断后台任务。"""

    replay, queue = run.subscribe()
    try:
        for event in replay:
            yield event
            if event.event == "done":
                return
        if queue is None:
            return
        while True:
            try:
                event = await asyncio.wait_for(
                    queue.get(),
                    timeout=heartbeat_timeout,
                )
            except TimeoutError:
                yield StreamEvent("__heartbeat__", {})
                continue
            if event is None:
                break
            yield event
            if event.event == "done":
                break
    finally:
        run.unsubscribe(queue)


async def stream_pipeline_events(
    db: AsyncSession,
    run: Callable[[PipelineHooks], Awaitable[QAResult]],
    *,
    heartbeat_timeout: float = HEARTBEAT_TIMEOUT_SECONDS,
) -> AsyncIterator[StreamEvent]:
    """以队列桥接流水线回调，供 persist=False 的无状态流式场景复用。"""

    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def push(kind: str, data: Any) -> None:
        await queue.put((kind, data))

    async def runner() -> None:
        hooks = PipelineHooks(
            on_trace=lambda data: push("trace", data),
            on_citations=lambda data: push("citations", {"citations": data}),
            on_clarification=lambda data: push("clarification", data),
            on_token=lambda data: push("token", {"delta": data}),
        )
        try:
            result = await run(hooks)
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
                kind, data = await asyncio.wait_for(
                    queue.get(),
                    timeout=heartbeat_timeout,
                )
            except TimeoutError:
                # SSE 注释帧：防止反向代理因空闲断开长连接。
                yield StreamEvent("__heartbeat__", {})
                continue
            if kind == "__done__":
                yield StreamEvent("done", build_done_payload(data))
                break
            if kind == "__error__":
                code, message = data
                yield StreamEvent("done", build_error_payload(code, message))
                break
            yield StreamEvent(kind, data)
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
