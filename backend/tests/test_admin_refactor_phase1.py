"""管理端重构 Phase 1：规则物理删除、通知自动索引、反馈补全与关系分页。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.main import create_app
from app.models import (
    Base,
    Feedback,
    NoticeChunk,
    PolicyDocument,
    PolicyEvaluation,
    PolicyRelation,
    PolicyRule,
    QaRecord,
    QaSession,
    User,
)
from app.services.llm import EmbeddingOutcome
from app.services.llm.client import CallMetadata


@pytest_asyncio.fixture
async def full_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


class _FakeBM25:
    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        return None


class _FakeEmbedding:
    is_configured = True

    async def embed_texts(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
    ) -> EmbeddingOutcome:
        return EmbeddingOutcome(
            vectors=[[0.1, 0.2] for _ in texts],
            metadata=CallMetadata(
                provider="zhipu",
                model="fake-embedding",
                prompt_tokens=len(texts),
            ),
            request_count=1,
        )


class _BrokenEmbedding:
    is_configured = True

    async def embed_texts(self, texts: list[str], *, batch_size: int = 16) -> EmbeddingOutcome:
        raise RuntimeError("模拟搜索服务不可用")


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
    state: dict[str, Any],
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    app.state.llm_clients = state.get("llm_clients")
    state["app"] = app

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


def _user(user_id: int, username: str, role: str = "student") -> User:
    return User(
        id=user_id,
        username=username,
        password_hash="not-used",
        role=role,
        grade=None,
        student_type="本科生",
        is_active=True,
    )


def test_alembic_revision_ids_fit_version_num_column() -> None:
    """alembic_version.version_num 默认为 varchar(32)，修订号不得超长。"""

    config = Config()
    config.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "alembic"),
    )
    revisions = [revision.revision for revision in ScriptDirectory.from_config(config).walk_revisions()]
    assert revisions
    assert all(len(revision) <= 32 for revision in revisions)


def _rule(rule_key: str = "defer_exam") -> PolicyRule:
    return PolicyRule(
        rule_key=rule_key,
        revision=1,
        title="缓考核对",
        scenario="defer_exam",
        subject_scope={},
        input_schema_json={"fields": []},
        expression_json={"type": "all", "conditions": []},
        sources_json=[],
        actions_json={},
        status="active",
    )


@pytest.mark.asyncio
async def test_delete_rule_keeps_evaluation_snapshot_and_readable(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    state: dict[str, Any] = {"user": _user(1, "admin", "admin")}
    async with full_db() as session:
        session.add_all([_user(1, "admin", "admin"), _user(2, "student")])
        rule = _rule()
        session.add(rule)
        await session.flush()
        evaluation = PolicyEvaluation(
            user_id=2,
            rule_id=rule.id,
            input_json={},
            overall_status="satisfied",
            is_draft=False,
            result_summary="符合条件",
            rule_snapshot_json={
                "rule_key": "defer_exam",
                "revision": 1,
                "title": "缓考核对快照",
                "scenario": "defer_exam",
                "sources": [],
            },
        )
        session.add(evaluation)
        await session.commit()
        rule_id = rule.id
        evaluation_id = evaluation.id

    async with _api_client(full_db, state) as client:
        deleted = await client.delete(f"/api/v1/admin/assistance/rules/{rule_id}")
        assert deleted.status_code == 204, deleted.text

        async with full_db() as session:
            assert await session.get(PolicyRule, rule_id) is None
            stored = await session.get(PolicyEvaluation, evaluation_id)
            assert stored is not None
            assert stored.rule_id is None
            assert stored.rule_snapshot_json["title"] == "缓考核对快照"

        state["user"] = _user(2, "student")
        listing = await client.get("/api/v1/assistance/evaluations")
        assert listing.status_code == 200, listing.text
        assert listing.json()[0]["rule_id"] is None
        detail = await client.get(f"/api/v1/assistance/evaluations/{evaluation_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["title"] == "缓考核对快照"

        missing = await client.delete(f"/api/v1/admin/assistance/rules/{rule_id}")
        assert missing.status_code == 403


@pytest.mark.asyncio
async def test_create_and_patch_notice_update_embeddings_with_graceful_failure(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    state: dict[str, Any] = {
        "user": _user(1, "admin", "admin"),
        "llm_clients": SimpleNamespace(embedding=_FakeEmbedding()),
    }
    payload = {
        "title": "测试新建通知",
        "notice_type": "notice",
        "source_portal": "jwc",
        "source_url": "https://jwc.zufe.edu.cn/info/manual-notice.htm",
        "publish_date": "2026-10-01",
        "content": "第一条 新建通知正文内容。\n第二条 补充说明。",
        "attachment_links": [],
        "is_expired": False,
        "is_pinned": False,
    }
    async with _api_client(full_db, state) as client:
        created = await client.post("/api/v1/admin/notices", json=payload)
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["warnings"] == []
        notice_id = body["notice"]["id"]

        async with full_db() as session:
            chunks = list(
                await session.scalars(
                    select(NoticeChunk).where(NoticeChunk.notice_id == notice_id)
                )
            )
            assert chunks
            assert all(chunk.embedding is not None for chunk in chunks)

        patched = await client.patch(
            f"/api/v1/admin/notices/{notice_id}",
            json={"content": "修改后的正文内容，用于验证自动重建搜索数据。"},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["embedding_cleared"] is True
        assert patched.json()["warnings"] == []
        async with full_db() as session:
            chunks = list(
                await session.scalars(
                    select(NoticeChunk).where(NoticeChunk.notice_id == notice_id)
                )
            )
            assert chunks
            assert all(chunk.embedding is not None for chunk in chunks)

        state["llm_clients"] = SimpleNamespace(embedding=_BrokenEmbedding())
        state["app"].state.llm_clients = state["llm_clients"]
        degraded = await client.patch(
            f"/api/v1/admin/notices/{notice_id}",
            json={"title": "服务异常时仍保留的新标题"},
        )
        assert degraded.status_code == 200, degraded.text
        assert degraded.json()["notice"]["title"] == "服务异常时仍保留的新标题"
        assert degraded.json()["warnings"]

        duplicate = await client.post(
            "/api/v1/admin/notices",
            json={**payload, "title": "重复来源地址"},
        )
        assert duplicate.status_code == 409


@pytest.mark.asyncio
async def test_feedback_list_and_update_include_answer_and_username(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    state: dict[str, Any] = {"user": _user(1, "admin", "admin")}
    async with full_db() as session:
        user = _user(2, "zhangsan")
        session.add(user)
        qa_session = QaSession(user_id=2, title="测试会话")
        session.add(qa_session)
        await session.flush()
        record = QaRecord(
            session_id=qa_session.id,
            question="缓考怎么申请？",
            answer="请先准备证明材料，再向学院提交申请。",
            mode="G2",
            status="completed",
        )
        session.add(record)
        await session.flush()
        named_feedback = Feedback(
            qa_record_id=record.id,
            user_id=2,
            rating="helpful",
            admin_status="pending",
        )
        anonymous_feedback = Feedback(
            qa_record_id=record.id,
            user_id=None,
            rating="unhelpful",
            admin_status="pending",
        )
        session.add_all([named_feedback, anonymous_feedback])
        await session.commit()
        feedback_id = named_feedback.id

    async with _api_client(full_db, state) as client:
        listing = await client.get("/api/v1/admin/feedbacks")
        assert listing.status_code == 200, listing.text
        items = listing.json()["items"]
        assert {item["username"] for item in items} == {"zhangsan", None}
        assert all(
            item["answer"] == "请先准备证明材料，再向学院提交申请。" for item in items
        )

        updated = await client.patch(
            f"/api/v1/admin/feedbacks/{feedback_id}",
            json={"admin_status": "resolved"},
        )
        assert updated.status_code == 200, updated.text
        feedback = updated.json()["feedback"]
        assert feedback["username"] == "zhangsan"
        assert feedback["answer"] == "请先准备证明材料，再向学院提交申请。"


@pytest.mark.asyncio
async def test_policy_relation_list_supports_search_and_pagination(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    state: dict[str, Any] = {"user": _user(1, "admin", "admin")}
    async with full_db() as session:
        docs = [
            PolicyDocument(
                title=title,
                doc_number=f"浙财大〔2025〕{index}号",
                source_portal="open",
                status="effective",
                applicable_grades=["all"],
                applicable_student_types=["本科生"],
                raw_text="正文",
                content_hash=f"{index:064d}",
            )
            for index, title in enumerate(
                ["奖学金管理办法（2025版）", "奖学金管理办法（2020版）", "缓考管理规定"],
                start=1,
            )
        ]
        session.add_all(docs)
        await session.flush()
        session.add_all(
            [
                PolicyRelation(
                    new_doc_id=docs[0].id,
                    old_doc_id=docs[1].id,
                    relation_type="supersedes",
                    evidence_clause="原办法同时废止。",
                ),
                PolicyRelation(
                    new_doc_id=docs[2].id,
                    old_doc_id=docs[1].id,
                    relation_type="amends",
                    evidence_clause="缓考核对依据调整。",
                ),
            ]
        )
        await session.commit()

    async with _api_client(full_db, state) as client:
        search = await client.get(
            "/api/v1/admin/policy-relations",
            params={"keyword": "2025版", "page": 1, "page_size": 1},
        )
        assert search.status_code == 200, search.text
        body = search.json()
        assert body["total"] == 1
        assert body["pages"] == 1
        assert body["page_size"] == 1
        assert body["items"][0]["new_title"] == "奖学金管理办法（2025版）"

        paged = await client.get(
            "/api/v1/admin/policy-relations",
            params={"page": 2, "page_size": 1},
        )
        assert paged.status_code == 200
        assert paged.json()["total"] == 2
        assert paged.json()["pages"] == 2
        assert len(paged.json()["items"]) == 1
