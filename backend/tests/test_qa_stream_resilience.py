"""流式问答解耦、先落库后生成、断连续流、显式取消与重启兜底测试。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1 import qa as qa_module
from app.models.base import Base
from app.models.qa import QaRecord, QaSession
from app.schemas.qa import AskRequest
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult, ChatStreamChunk
from app.services.qa.rate_limit import QaRateLimiter
from app.services.qa.service import QAService
from app.services.qa.session_store import (
    read_prior_context,
    recover_orphaned_streaming_records,
)
from tests import test_agent_and_api as api_helpers


@pytest_asyncio.fixture
async def stream_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


class SlowStreamingDeepSeek:
    """产出首段 token 后阻塞在放行事件上，便于精确模拟刷新断连、续流与取消。"""

    is_configured = True
    model = "slow-stream-test"

    def __init__(self, first_chunk: str = "第一段", rest_chunk: str = "完整结论[1]。") -> None:
        self.first_chunk = first_chunk
        self.rest_chunk = rest_chunk
        self.first_emitted = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        text = f"{self.first_chunk}{self.rest_chunk}"
        return ChatResult(
            content=text,
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=10,
                prompt_tokens=20,
                completion_tokens=10,
                fallback_used=False,
            ),
        )

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        **_: Any,
    ) -> AsyncIterator[ChatStreamChunk]:
        yield ChatStreamChunk(delta=self.first_chunk)
        self.first_emitted.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        yield ChatStreamChunk(delta=self.rest_chunk)
        yield ChatStreamChunk(
            finish_reason="stop",
            metadata=CallMetadata(
                provider="deepseek",
                model=self.model,
                latency_ms=25,
                prompt_tokens=20,
                completion_tokens=12,
                fallback_used=False,
            ),
        )


def _build_slow_service(
    stream_db: async_sessionmaker[AsyncSession],
    deepseek: SlowStreamingDeepSeek,
    policy_id: int,
) -> QAService:
    return QAService(
        deepseek=deepseek,
        embedding=None,
        reranker=None,
        retriever_factory=api_helpers._retriever_factory(
            [api_helpers._policy_evidence(policy_id, chunk_id=3)],
            [],
            [],
        ),
        session_factory=stream_db,
    )


@pytest.mark.asyncio
async def test_client_disconnect_does_not_rollback_and_background_completes(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    user = api_helpers._user(1, "admin")

    async with stream_db() as db:
        response = await qa_module.stream(
            AskRequest(
                question="勤工助学 2020 版还能用吗？",
                mode="G2",
                student_type="本科生",
            ),
            db=db,
            current_user=user,
            service=service,
            rate_limiter=QaRateLimiter(),
        )
        iterator = response.body_iterator
        received_raw: list[str] = []
        session_data: dict[str, Any] | None = None
        async for chunk in iterator:
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
            received_raw.append(text)
            events = api_helpers._parse_sse(text)
            for name, data in events:
                if name == "session":
                    session_data = data
            if any(name == "token" for name, _ in events):
                break
        # 模拟浏览器刷新/网络断开：提前关闭 SSE 响应生成器。
        await iterator.aclose()

    assert session_data is not None
    session_id = int(session_data["session_id"])
    record_id = int(session_data["record_id"])

    # 断连后会话与占位记录仍存在于数据库，且状态为 streaming。
    async with stream_db() as db:
        qa_session = await db.get(QaSession, session_id)
        record = await db.get(QaRecord, record_id)
        assert qa_session is not None
        assert record is not None
        assert record.status == "streaming"

    # 放行后台任务，验证其完整收口落库为 completed。
    run = service.stream_manager.get(record_id)
    assert run is not None and run.task is not None
    deepseek.release.set()
    await asyncio.wait_for(run.task, timeout=2.0)

    async with stream_db() as db:
        record = await db.get(QaRecord, record_id)
        assert record is not None
        assert record.status == "completed"
        assert "第一段" in record.answer
        assert "完整结论[1]" in record.answer

    await service.stream_manager.shutdown()


@pytest.mark.asyncio
async def test_resume_stream_live_completed_and_forbidden(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    owner = api_helpers._user(1, "admin")
    other = api_helpers._user(2, "student")

    async with stream_db() as db:
        run = await service.start_stream(
            db,
            question="勤工助学 2020 版还能用吗？",
            mode="G2",
            user_id=owner.id,
            student_type="本科生",
        )
    await asyncio.wait_for(deepseek.first_emitted.wait(), timeout=2.0)

    state: dict[str, Any] = {"user": other}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        forbidden = await client.get(f"/api/v1/qa/records/{run.record_id}/stream")
        assert forbidden.status_code == 403
        assert forbidden.json()["code"] == "SESSION_FORBIDDEN"

        missing = await client.get("/api/v1/qa/records/999999/stream")
        assert missing.status_code == 404
        assert missing.json()["code"] == "RECORD_NOT_FOUND"

        state["user"] = owner
        resume_task = asyncio.create_task(
            client.get(f"/api/v1/qa/records/{run.record_id}/stream")
        )
        await asyncio.sleep(0.05)
        deepseek.release.set()
        live_response = await asyncio.wait_for(resume_task, timeout=2.0)
        assert live_response.status_code == 200
        live_events = api_helpers._parse_sse(live_response.text)
        live_names = [name for name, _ in live_events]
        assert live_names[0] == "session"
        assert "token" in live_names
        assert live_names[-1] == "done"
        joined_tokens = "".join(
            data.get("delta", "") for name, data in live_events if name == "token"
        )
        assert "第一段" in joined_tokens
        assert "完整结论[1]" in joined_tokens
        assert live_events[-1][1]["status"] == "completed"

        # 完成后继续访问续流接口，直接返回终态 done。
        service.stream_manager._runs.pop(run.record_id, None)
        terminal_response = await client.get(f"/api/v1/qa/records/{run.record_id}/stream")
        assert terminal_response.status_code == 200
        terminal_events = api_helpers._parse_sse(terminal_response.text)
        assert [name for name, _ in terminal_events] == ["session", "done"]
        assert terminal_events[-1][1]["status"] == "completed"
        assert "完整结论[1]" in terminal_events[-1][1]["answer"]

    await service.stream_manager.shutdown()


@pytest.mark.asyncio
async def test_cancel_endpoint_aborts_task_and_enforces_ownership(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    owner = api_helpers._user(1, "admin")
    other = api_helpers._user(2, "student")

    async with stream_db() as db:
        run = await service.start_stream(
            db,
            question="勤工助学 2020 版还能用吗？",
            mode="G2",
            user_id=owner.id,
            student_type="本科生",
        )
    await asyncio.wait_for(deepseek.first_emitted.wait(), timeout=2.0)

    state: dict[str, Any] = {"user": other}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        forbidden = await client.post(f"/api/v1/qa/records/{run.record_id}/cancel")
        assert forbidden.status_code == 403
        assert forbidden.json()["code"] == "SESSION_FORBIDDEN"

        state["user"] = owner
        cancel_response = await client.post(f"/api/v1/qa/records/{run.record_id}/cancel")
        assert cancel_response.status_code == 200
        assert cancel_response.json() == {
            "record_id": run.record_id,
            "session_id": run.session_id,
            "status": "aborted",
        }

    assert deepseek.cancelled.is_set()
    async with stream_db() as db:
        record = await db.get(QaRecord, run.record_id)
        assert record is not None
        assert record.status == "aborted"
        assert record.answer == "第一段"

    await service.stream_manager.shutdown()


@pytest.mark.asyncio
async def test_orphaned_streaming_records_recovered_on_startup_and_queries(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    async with stream_db() as db:
        orphan_1 = QaRecord(
            session_id=ids["session"],
            question="遗留问题1",
            answer="部分内容",
            mode="G2",
            status="streaming",
            trace_json={"steps": [{"stage": "generate", "status": "running", "summary": "生成中"}]},
        )
        orphan_2 = QaRecord(
            session_id=ids["session"],
            question="遗留问题2",
            answer="",
            mode="G2",
            status="streaming",
            trace_json={},
        )
        orphan_3 = QaRecord(
            session_id=ids["session"],
            question="遗留问题3",
            answer="",
            mode="G2",
            status="streaming",
            trace_json={},
        )
        db.add_all([orphan_1, orphan_2, orphan_3])
        await db.commit()
        orphan_ids = [orphan_1.id, orphan_2.id, orphan_3.id]

    # 1. 启动清理 helper（跳过模拟活跃 ID）。
    async with stream_db() as db:
        recovered = await recover_orphaned_streaming_records(
            db,
            active_record_ids={orphan_ids[1], orphan_ids[2]},
        )
        assert recovered == 1
        r1 = await db.get(QaRecord, orphan_ids[0])
        assert r1 is not None and r1.status == "failed"
        assert r1.error_message
        assert r1.trace_json["steps"][0]["status"] == "error"

    # 2. 会话详情兜底恢复 orphan_2。
    state: dict[str, Any] = {"user": api_helpers._user(1, "admin")}
    empty_service = QAService(deepseek=None, embedding=None, reranker=None)
    async with api_helpers._api_client(stream_db, state, qa_service=empty_service) as client:
        session_resp = await client.get(f"/api/v1/qa/sessions/{ids['session']}")
        assert session_resp.status_code == 200
        by_id = {item["id"]: item for item in session_resp.json()["records"]}
        assert by_id[orphan_ids[1]]["status"] == "failed"
        assert by_id[orphan_ids[1]]["error_message"]

        # 3. 续流接口兜底恢复并直接返回 failed 终态。
        async with stream_db() as db:
            r3 = await db.get(QaRecord, orphan_ids[2])
            assert r3 is not None
            r3.status = "streaming"
            await db.commit()
        resume_resp = await client.get(f"/api/v1/qa/records/{orphan_ids[2]}/stream")
        assert resume_resp.status_code == 200
        events = api_helpers._parse_sse(resume_resp.text)
        assert events[-1][0] == "done"
        assert events[-1][1]["status"] == "failed"
        assert events[-1][1]["error"]["code"] == "STREAM_INTERRUPTED"


@pytest.mark.asyncio
async def test_prior_context_excludes_non_completed_and_delete_cancels_active(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    async with stream_db() as db:
        db.add_all(
            [
                QaRecord(
                    session_id=ids["session"],
                    question="进行中问题",
                    answer="占位",
                    mode="G2",
                    status="streaming",
                ),
                QaRecord(
                    session_id=ids["session"],
                    question="失败问题",
                    answer="错误",
                    mode="G2",
                    status="failed",
                ),
            ]
        )
        await db.commit()
        context = await read_prior_context(db, ids["session"])
        assert [item["question"] for item in context] == ["奖学金怎么申请？"]

    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    owner = api_helpers._user(1, "admin")
    async with stream_db() as db:
        run = await service.start_stream(
            db,
            question="待删除会话中的提问",
            mode="G2",
            user_id=owner.id,
            student_type="本科生",
        )
    await asyncio.wait_for(deepseek.first_emitted.wait(), timeout=2.0)

    state: dict[str, Any] = {"user": owner}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        delete_resp = await client.delete(f"/api/v1/qa/sessions/{run.session_id}")
        assert delete_resp.status_code == 204

    assert deepseek.cancelled.is_set()
    async with stream_db() as db:
        assert await db.get(QaSession, run.session_id) is None
        remaining = list(
            await db.scalars(
                select(QaRecord).where(QaRecord.session_id == run.session_id)
            )
        )
        assert remaining == []

    await service.stream_manager.shutdown()


@pytest.mark.asyncio
async def test_ask_and_evaluate_remain_compatible(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek(first_chunk="结论：", rest_chunk="已废止[1]。")
    service = _build_slow_service(stream_db, deepseek, ids["old"])

    async with stream_db() as db:
        eval_result = await service.evaluate(
            db,
            question="勤工助学 2020 版还能用吗？",
            mode="G2",
            student_type="本科生",
        )
        assert "已废止" in eval_result.answer
        count_after_eval = len(list(await db.scalars(select(QaRecord))))
        assert count_after_eval == 2

        ask_result = await service.ask(
            db,
            question="勤工助学 2020 版还能用吗？",
            mode="G2",
            user_id=1,
            student_type="本科生",
            persist=True,
        )
        assert ask_result.record_id is not None
        persisted = await db.get(QaRecord, ask_result.record_id)
        assert persisted is not None
        assert persisted.status == "completed"
