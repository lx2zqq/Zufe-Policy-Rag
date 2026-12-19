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
from app.models.notice import NoticeChunk, NoticeSnapshot
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord, QaSession
from app.schemas.qa import AskRequest
from app.services.embedding.service import embed_missing
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult, ChatStreamChunk
from app.services.llm.zhipu import EmbeddingOutcome
from app.services.qa.rate_limit import QaRateLimiter
from app.services.qa.service import QAService
from app.services.qa.session_store import (
    read_prior_context,
    recover_orphaned_streaming_records,
)
from app.services.qa.stream_bridge import subscribe_run_events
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

        # 完成后继续访问续流接口，回放 trace 步骤并返回终态 done。
        service.stream_manager._runs.pop(run.record_id, None)
        terminal_response = await client.get(f"/api/v1/qa/records/{run.record_id}/stream")
        assert terminal_response.status_code == 200
        terminal_events = api_helpers._parse_sse(terminal_response.text)
        terminal_names = [name for name, _ in terminal_events]
        assert terminal_names[0] == "session"
        assert "trace" in terminal_names[1:-1]
        assert terminal_names[-1] == "done"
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


@pytest.mark.asyncio
async def test_shutdown_marks_active_stream_failed_not_aborted(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    owner = api_helpers._user(1, "admin")

    async with stream_db() as db:
        run = await service.start_stream(
            db,
            question="勤工助学申请截止日期是什么时候？",
            mode="G2",
            user_id=owner.id,
            student_type="本科生",
        )
    await asyncio.wait_for(deepseek.first_emitted.wait(), timeout=2.0)

    received: list[tuple[str, dict[str, Any]]] = []

    async def consume() -> None:
        async for event in subscribe_run_events(run):
            received.append((event.event, event.data))

    consumer_task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)

    await service.stream_manager.shutdown()
    await asyncio.wait_for(consumer_task, timeout=2.0)

    assert deepseek.cancelled.is_set()
    assert received[-1][0] == "done"
    assert received[-1][1]["status"] == "failed"
    assert received[-1][1]["error"] == {
        "code": "STREAM_INTERRUPTED",
        "message": "服务重启，流式回答已中断，请重试",
    }
    assert received[-1][1]["evidence_counts"]["total"] >= 1

    async with stream_db() as db:
        record = await db.get(QaRecord, run.record_id)
        assert record is not None
        assert record.status == "failed"
        assert record.error_message == "服务重启，流式回答已中断，请重试"
        assert record.answer == "第一段"


@pytest.mark.asyncio
async def test_terminal_resume_replays_persisted_trace_steps(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    owner = api_helpers._user(1, "admin")
    async with stream_db() as db:
        record = QaRecord(
            session_id=ids["session"],
            question="历史 trace 回放问题",
            answer="已落库完整回答[1]。",
            mode="G2",
            status="completed",
            citations_json=[],
            trace_json={
                "steps": [
                    {
                        "stage": "routing",
                        "title": "智能路由",
                        "status": "completed",
                        "summary": "常规政策与通知查询，使用标准检索",
                    },
                    {
                        "stage": "agent_step",
                        "phase": "fallback",
                        "title": "检索回退",
                        "status": "completed",
                        "summary": "应被抑制的回退步骤",
                    },
                    {
                        "stage": "fallback_suppressed",
                        "title": "检索回退",
                        "status": "completed",
                        "summary": "已抑制",
                    },
                    {
                        "stage": "retrieval",
                        "title": "混合检索",
                        "status": "completed",
                        "summary": "命中政策依据 1 条",
                    },
                ],
                "fallback_suppressed": True,
                "evidence_counts": {"policy": 1, "notice": 0, "total": 1},
            },
        )
        db.add(record)
        await db.commit()
        record_id = record.id

    service = QAService(deepseek=None, embedding=None, reranker=None)
    state: dict[str, Any] = {"user": owner}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        response = await client.get(f"/api/v1/qa/records/{record_id}/stream")

    assert response.status_code == 200
    events = api_helpers._parse_sse(response.text)
    assert [name for name, _ in events] == ["session", "trace", "trace", "done"]
    assert [(data["stage"], data["summary"]) for name, data in events if name == "trace"] == [
        ("routing", "常规政策与通知查询，使用标准检索"),
        ("retrieval", "命中政策依据 1 条"),
    ]
    assert events[-1][1]["status"] == "completed"
    assert events[-1][1]["answer"] == "已落库完整回答[1]。"


@pytest.mark.asyncio
async def test_auto_mode_routed_to_g2_cancelled_mid_stream_persists_g2(
    stream_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    deepseek = SlowStreamingDeepSeek()
    service = _build_slow_service(stream_db, deepseek, ids["old"])
    owner = api_helpers._user(1, "admin")

    async with stream_db() as db:
        run = await service.start_stream(
            db,
            question="勤工助学岗位报酬发放时间是什么时候？",
            mode="AUTO",
            user_id=owner.id,
            student_type="本科生",
        )
    await asyncio.wait_for(deepseek.first_emitted.wait(), timeout=2.0)

    state: dict[str, Any] = {"user": owner}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        cancel_resp = await client.post(f"/api/v1/qa/records/{run.record_id}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "aborted"

    async with stream_db() as db:
        record = await db.get(QaRecord, run.record_id)
        assert record is not None
        assert record.status == "aborted"
        assert record.mode == "G2"
        assert record.trace_json["execution_mode"] == "G2"

    await service.stream_manager.shutdown()


@pytest.mark.asyncio
async def test_embed_batch_rollback_continues_without_missing_greenlet() -> None:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=True)

    async with factory() as db:
        doc = PolicyDocument(
            title="向量化回滚测试政策",
            source_portal="open",
            raw_text="测试正文",
            content_hash="embed-rollback-test-hash",
        )
        notice = NoticeSnapshot(
            title="向量化回滚测试通知",
            source_portal="open",
            notice_type="notice",
            source_url="https://example.edu.cn/notice-embed-rollback",
            content="这是一条需要自动补切的通知正文。",
        )
        db.add_all([doc, notice])
        await db.flush()
        db.add_all(
            [
                PolicyChunk(
                    document_id=doc.id,
                    content="第一条政策切片",
                    token_count=4,
                    chunk_index=0,
                ),
                PolicyChunk(
                    document_id=doc.id,
                    content="第二条政策切片",
                    token_count=4,
                    chunk_index=1,
                ),
            ]
        )
        await db.commit()

    class FlakyEmbeddingClient:
        is_configured = True

        def __init__(self) -> None:
            self.calls = 0

        async def embed_texts(
            self,
            texts: list[str],
            *,
            batch_size: int = 16,
        ) -> EmbeddingOutcome:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("模拟首批向量化失败")
            return EmbeddingOutcome(
                vectors=[[0.1, 0.2, 0.3] for _ in texts],
                metadata=CallMetadata(
                    provider="zhipu",
                    model="embedding-3",
                    latency_ms=5,
                    prompt_tokens=8,
                    completion_tokens=0,
                    fallback_used=False,
                ),
                request_count=1,
            )

    try:
        async with factory() as db:
            stats = await embed_missing(
                db,
                client=FlakyEmbeddingClient(),
                batch_size=1,
            )
            assert stats.failed == 1
            assert stats.embedded == 2
            assert stats.policy_embedded == 1
            assert stats.notice_embedded == 1

        async with factory() as db:
            policy_chunks = list(
                await db.scalars(select(PolicyChunk).order_by(PolicyChunk.chunk_index))
            )
            notice_chunks = list(await db.scalars(select(NoticeChunk)))
            assert policy_chunks[0].embedding is None
            assert policy_chunks[1].embedding is not None
            assert len(notice_chunks) == 1
            assert notice_chunks[0].embedding is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_cancel_deleted_record_returns_404_without_missing_greenlet(
    stream_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await api_helpers._seed_corpus(stream_db)
    owner = api_helpers._user(1, "admin")
    async with stream_db() as db:
        record = QaRecord(
            session_id=ids["session"],
            question="并发删除测试问题",
            answer="",
            mode="G2",
            status="streaming",
        )
        db.add(record)
        await db.commit()
        record_id = record.id

    service = QAService(deepseek=None, embedding=None, reranker=None)

    async def simulate_concurrent_delete(
        db: AsyncSession,
        *,
        record_id: int,
    ) -> QaRecord | None:
        db.expire_all()
        return None

    monkeypatch.setattr(service, "cancel_record_stream", simulate_concurrent_delete)

    state: dict[str, Any] = {"user": owner}
    async with api_helpers._api_client(stream_db, state, qa_service=service) as client:
        response = await client.post(f"/api/v1/qa/records/{record_id}/cancel")

    assert response.status_code == 404
    assert response.json()["code"] == "RECORD_NOT_FOUND"
