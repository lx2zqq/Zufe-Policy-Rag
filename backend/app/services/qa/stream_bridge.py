"""SSE 流式事件桥接：心跳保活、取消回滚与统一错误载荷。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.core.errors import AppError
from app.services.qa.pipelines import PipelineHooks, QAResult

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

HEARTBEAT_TIMEOUT_SECONDS = 15.0


@dataclass(slots=True)
class StreamEvent:
    event: str
    data: dict[str, Any]


def build_done_payload(result: QAResult) -> dict[str, Any]:
    return {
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


def build_error_payload(code: str, message: str) -> dict[str, Any]:
    return {
        "qa_record_id": None,
        "session_id": None,
        "answer": "",
        "has_version_conflict": False,
        "is_abstained": True,
        "latency_ms": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0},
        "degraded": True,
        "error": {"code": code, "message": message},
    }


async def stream_pipeline_events(
    db: AsyncSession,
    run: Callable[[PipelineHooks], Awaitable[QAResult]],
    *,
    heartbeat_timeout: float = HEARTBEAT_TIMEOUT_SECONDS,
) -> AsyncIterator[StreamEvent]:
    """以队列桥接流水线回调，实时产出标准 SSE 事件并负责取消回滚。"""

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
