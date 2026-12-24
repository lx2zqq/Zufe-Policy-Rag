"""Phase 12.3：政策 ↔ 通知互转与存量政策清洗重切。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_llm_clients
from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.main import create_app
from app.models import (
    Base,
    NoticeChunk,
    NoticeSnapshot,
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
    PolicyRule,
    ProcessChecklist,
    User,
)
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.ingestion.parser import sha256_text
from app.services.llm import EmbeddingOutcome
from app.services.llm.client import CallMetadata
from app.services.policy_assistance.source_checker import check_sources_payload

ADMIN = User(
    id=1,
    username="admin",
    password_hash="not-used",
    role="admin",
    student_type="本科生",
    is_active=True,
)


class FakeBM25:
    def __init__(self) -> None:
        self.calls = 0

    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        self.calls += 1

    def health(self) -> dict[str, Any]:
        return {"status": "ready", "notices": 0, "rebuilt_at": "fake"}


@pytest.fixture(autouse=True)
def fake_bm25(monkeypatch: pytest.MonkeyPatch) -> FakeBM25:
    """转换与重切路由会重建 BM25，测试中隔离全局索引状态。"""

    fake = FakeBM25()
    monkeypatch.setattr(admin_module, "bm25_index", fake)
    return fake


class FakeEmbeddingClient:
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
        return EmbeddingOutcome(
            vectors=[
                [1.0, float(index % 5 + 1)] for index, _ in enumerate(texts)
            ],
            metadata=CallMetadata(
                provider="zhipu",
                model="fake-embedding",
                prompt_tokens=len(texts),
            ),
        )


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


@asynccontextmanager
async def _client(
    factory: async_sessionmaker[AsyncSession],
    *,
    embedding: Any | None = None,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def override_user() -> User:
        return ADMIN

    clients = SimpleNamespace(
        embedding=embedding or FakeEmbeddingClient(),
        deepseek=None,
    )
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_user
    app.dependency_overrides[get_llm_clients] = lambda: clients
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


def _policy(
    title: str,
    *,
    source_portal: str = "open",
    source_url: str | None = None,
    attachment_url: str | None = None,
    raw_text: str | None = None,
    issue_date: date | None = date(2025, 9, 1),
    status: str = "effective",
) -> PolicyDocument:
    return PolicyDocument(
        title=title,
        source_portal=source_portal,
        category=None,
        source_url=source_url,
        attachment_url=attachment_url,
        issue_date=issue_date,
        effective_date=None,
        status=status,
        applicable_grades=["all"],
        applicable_student_types=["本科生"],
        raw_text=raw_text,
        content_hash=sha256_text(f"{title}|{source_portal}|{raw_text}|{source_url}"),
    )


def _notice(
    title: str,
    *,
    content: str | None,
    source_portal: str = "zufe",
    publish_date: date | None = date(2025, 10, 8),
    attachment_links: list[Any] | None = None,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal=source_portal,
        notice_type="notice",
        source_url=f"https://www.zufe.edu.cn/info/{abs(hash(title))}.htm",
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 4, tzinfo=UTC),
        content=content,
        attachment_links=attachment_links or [],
        is_expired=False,
        is_pinned=False,
        embedding=None,
    )


async def _count(session: AsyncSession, model: type, *conditions: Any) -> int:
    statement = select(func.count(model.id))
    if conditions:
        statement = statement.where(*conditions)
    return int(await session.scalar(statement) or 0)


@pytest.mark.asyncio
async def test_convert_policy_to_notice_preserves_source_portal(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    attachment_url = "https://open.zufe.edu.cn/files/qingong.pdf"
    async with full_db() as session:
        policy = _policy(
            "勤工助学管理办法",
            source_url=None,
            attachment_url=attachment_url,
            raw_text=None,
        )
        previous = _policy("旧版勤工助学办法", status="repealed")
        session.add_all([policy, previous])
        await session.flush()
        session.add_all(
            [
                PolicyChunk(
                    document_id=policy.id,
                    content="第一条 为规范勤工助学岗位管理，制定本办法。",
                    chunk_index=0,
                    metadata_json={},
                ),
                PolicyChunk(
                    document_id=policy.id,
                    content="第二条 申请材料包括岗位申请表与家庭经济困难证明。",
                    chunk_index=1,
                    metadata_json={},
                ),
                PolicyRelation(
                    new_doc_id=policy.id,
                    old_doc_id=previous.id,
                    relation_type="supersedes",
                    evidence_clause="原《旧版勤工助学办法》同时废止。",
                ),
            ]
        )
        await session.commit()
        policy_id = policy.id

    embedding = FakeEmbeddingClient()
    async with _client(full_db, embedding=embedding) as client:
        response = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={"notice_type": "guide", "is_pinned": True},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["source_kind"] == "policy"
    assert data["target_kind"] == "notice"
    assert data["notice"]["source_portal"] == "open"
    assert data["notice"]["source_url"] == attachment_url
    assert data["notice"]["notice_type"] == "guide"
    assert data["notice"]["is_pinned"] is True
    assert data["notice"]["publish_date"] == "2025-09-01"
    assert data["chunk_count"] > 0
    assert embedding.calls > 0

    async with full_db() as session:
        assert await session.get(PolicyDocument, policy_id) is None
        assert await _count(session, PolicyChunk) == 0
        assert await _count(session, PolicyRelation) == 0
        notice = await session.scalar(select(NoticeSnapshot))
        assert notice is not None
        assert notice.source_portal == "open"
        assert notice.attachment_links == [attachment_url]
        assert "第一条" in (notice.content or "")
        chunks = list(
            await session.scalars(
                select(NoticeChunk).where(NoticeChunk.notice_id == notice.id)
            )
        )
        assert len(chunks) == data["chunk_count"]
        assert all(chunk.embedding for chunk in chunks)


@pytest.mark.asyncio
async def test_convert_policy_to_notice_requires_source_url(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        policy = _policy("无链接政策", source_url=None, attachment_url=None)
        session.add(policy)
        await session.commit()
        policy_id = policy.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={"notice_type": "notice"},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "SOURCE_URL_REQUIRED"

    async with full_db() as session:
        assert await session.get(PolicyDocument, policy_id) is not None
        assert await _count(session, NoticeSnapshot) == 0


@pytest.mark.asyncio
async def test_convert_policy_to_notice_rejects_duplicate_source_url(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    source_url = "https://open.zufe.edu.cn/info/dup-convert.htm"
    async with full_db() as session:
        policy = _policy(
            "待转通知的重复链接政策",
            source_url=source_url,
            raw_text="第一条 待转通知正文。",
        )
        existing = _notice("已占用同链接的通知", content="已有通知正文。")
        existing.source_url = source_url
        session.add_all([policy, existing])
        await session.commit()
        policy_id = policy.id
        existing_id = existing.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={"notice_type": "notice"},
        )

    assert response.status_code == 409
    assert response.json()["code"] == "NOTICE_URL_CONFLICT"
    async with full_db() as session:
        assert await session.get(PolicyDocument, policy_id) is not None
        assert await session.get(NoticeSnapshot, existing_id) is not None
        assert await _count(session, NoticeChunk) == 0


@pytest.mark.asyncio
async def test_convert_policy_to_notice_cleans_related_relation_tombstones(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        target = _policy(
            "待转通知的墓碑清理政策",
            source_url="https://open.zufe.edu.cn/info/tombstone-target.htm",
            raw_text="第一条 待转通知正文。",
        )
        other = _policy(
            "关联的另一份政策",
            source_url="https://open.zufe.edu.cn/info/tombstone-other.htm",
            raw_text="第一条 关联政策正文。",
        )
        session.add_all([target, other])
        await session.flush()
        session.add_all(
            [
                PolicyRelationTombstone(
                    new_doc_id=target.id,
                    old_doc_id=other.id,
                    relation_type="supersedes",
                ),
                PolicyRelationTombstone(
                    new_doc_id=other.id,
                    old_doc_id=target.id,
                    relation_type="repeals",
                ),
            ]
        )
        await session.commit()
        target_id = target.id
        other_id = other.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/policies/{target_id}/convert-to-notice",
            json={"notice_type": "notice"},
        )

    assert response.status_code == 200, response.text
    async with full_db() as session:
        assert await session.scalar(select(PolicyRelationTombstone)) is None
        assert await session.get(PolicyDocument, other_id) is not None


@pytest.mark.asyncio
async def test_convert_notice_to_policy_preserves_zufe_and_migrates_checklist(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    first_attachment = "https://www.zufe.edu.cn/files/apply.docx"
    async with full_db() as session:
        notice = _notice(
            "关于开展2025年勤工助学岗位申请的通知",
            content=(
                "浙江财经大学文件\n"
                "浙财大学〔2025〕12号\n"
                "第一条 为规范勤工助学岗位申请，制定本通知。\n"
                "第二条 申请材料包括岗位申请表和家庭经济困难证明。"
            ),
            attachment_links=[
                {"name": "岗位申请表", "url": first_attachment},
                "javascript:alert(1)",
            ],
        )
        session.add(notice)
        await session.flush()
        await replace_notice_chunks(session, notice)
        checklist = ProcessChecklist(
            process_name="勤工助学申请",
            category="学生资助",
            steps_json={"steps": ["提交申请"]},
            source_doc_ids=[],
            source_notice_ids=[notice.id],
        )
        session.add(checklist)
        await session.commit()
        notice_id = notice.id
        checklist_id = checklist.id

    embedding = FakeEmbeddingClient()
    async with _client(full_db, embedding=embedding) as client:
        response = await client.post(
            f"/api/v1/admin/notices/{notice_id}/convert-to-policy",
            json={
                "category": "学生资助",
                "status": "effective",
                "applicable_grades": ["2024"],
            },
        )

    assert response.status_code == 200
    data = response.json()
    assert data["source_kind"] == "notice"
    assert data["target_kind"] == "policy"
    assert data["document"]["source_portal"] == "zufe"
    assert data["document"]["category"] == "学生资助"
    assert data["document"]["status"] == "effective"
    assert data["document"]["applicable_grades"] == ["2024"]
    assert data["document"]["issue_date"] == "2025-10-08"
    assert data["document"]["attachment_url"] == first_attachment
    assert data["chunk_count"] > 0
    assert data["migrated_checklists"] == [checklist_id]
    assert embedding.calls > 0

    async with full_db() as session:
        assert await session.get(NoticeSnapshot, notice_id) is None
        assert await _count(session, NoticeChunk) == 0
        document = await session.scalar(select(PolicyDocument))
        assert document is not None
        assert document.source_portal == "zufe"
        assert document.source_url is not None
        assert document.attachment_url == first_attachment
        chunks = list(
            await session.scalars(
                select(PolicyChunk).where(PolicyChunk.document_id == document.id)
            )
        )
        assert len(chunks) == data["chunk_count"]
        assert all(chunk.embedding for chunk in chunks)
        migrated = await session.get(ProcessChecklist, checklist_id)
        assert migrated is not None
        assert migrated.source_notice_ids == []
        assert migrated.source_doc_ids == [document.id]


@pytest.mark.asyncio
async def test_convert_notice_to_policy_rejects_empty_content(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        notice = _notice("纯图片通知", content=None)
        session.add(notice)
        await session.commit()
        notice_id = notice.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/notices/{notice_id}/convert-to-policy",
            json={},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "NOTICE_CONTENT_EMPTY"

    async with full_db() as session:
        assert await session.get(NoticeSnapshot, notice_id) is not None


@pytest.mark.asyncio
async def test_rechunk_single_and_batch_is_idempotent(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    raw_one = (
        "关于开展勤工助学工作的通知\n"
        "第一条 勤工助学岗位申请材料包括\n"
        "岗位申请表和家庭经济困难证明。\n"
        "第二条 学院初审后报学生处复审。"
    )
    raw_two = "第一条 奖学金评审坚持公开公平公正。\n第二条 公示期不少于五个工作日。"
    async with full_db() as session:
        first = _policy("勤工助学通知", raw_text=raw_one)
        second = _policy("奖学金评审办法", source_portal="jwc", raw_text=raw_two)
        session.add_all([first, second])
        await session.flush()
        session.add_all(
            [
                PolicyChunk(
                    document_id=first.id,
                    content=raw_one,
                    chunk_index=0,
                    metadata_json={},
                ),
                PolicyChunk(
                    document_id=second.id,
                    content=raw_two,
                    chunk_index=0,
                    metadata_json={},
                ),
            ]
        )
        await session.commit()
        first_id, second_id = first.id, second.id

    embedding = FakeEmbeddingClient()
    async with _client(full_db, embedding=embedding) as client:
        single_first = await client.post(
            "/api/v1/admin/policies/rechunk",
            json={"policy_id": first_id},
        )
        assert single_first.status_code == 200
        first_payload = single_first.json()
        assert first_payload["policy_ids"] == [first_id]
        assert first_payload["chunk_count"] > 0
        assert first_payload["embedded_chunks"] == first_payload["chunk_count"]

        async with full_db() as session:
            first_snapshot = list(
                await session.scalars(
                    select(PolicyChunk.content)
                    .where(PolicyChunk.document_id == first_id)
                    .order_by(PolicyChunk.chunk_index)
                )
            )
            first_raw = (
                await session.get(PolicyDocument, first_id)
            ).raw_text
            second_snapshot = list(
                await session.scalars(
                    select(PolicyChunk.content)
                    .where(PolicyChunk.document_id == second_id)
                    .order_by(PolicyChunk.chunk_index)
                )
            )
            second_raw = (
                await session.get(PolicyDocument, second_id)
            ).raw_text

        single_second = await client.post(
            "/api/v1/admin/policies/rechunk",
            json={"policy_id": first_id},
        )
        assert single_second.status_code == 200
        assert single_second.json()["chunk_count"] == first_payload["chunk_count"]

        async with full_db() as session:
            assert (
                list(
                    await session.scalars(
                        select(PolicyChunk.content)
                        .where(PolicyChunk.document_id == first_id)
                        .order_by(PolicyChunk.chunk_index)
                    )
                )
                == first_snapshot
            )
            assert (await session.get(PolicyDocument, first_id)).raw_text == first_raw
            # 单篇重切不影响未指定的政策。
            assert (
                list(
                    await session.scalars(
                        select(PolicyChunk.content)
                        .where(PolicyChunk.document_id == second_id)
                        .order_by(PolicyChunk.chunk_index)
                    )
                )
                == second_snapshot
            )
            assert (await session.get(PolicyDocument, second_id)).raw_text == second_raw

        batch_first = await client.post("/api/v1/admin/policies/rechunk", json={})
        assert batch_first.status_code == 200
        batch_payload = batch_first.json()
        assert sorted(batch_payload["policy_ids"]) == [first_id, second_id]
        # 第二篇重切后会按条款拆成多片，只需保证批量结果稳定且包含两篇。
        assert batch_payload["chunk_count"] >= first_payload["chunk_count"] + 1

        batch_second = await client.post("/api/v1/admin/policies/rechunk", json={})
        assert batch_second.status_code == 200
        assert batch_second.json()["chunk_count"] == batch_payload["chunk_count"]

    async with full_db() as session:
        chunks = list(await session.scalars(select(PolicyChunk)))
        assert len(chunks) == batch_payload["chunk_count"]
        assert all(chunk.embedding for chunk in chunks)


@pytest.mark.asyncio
async def test_rechunk_batch_rollback_does_not_trigger_missing_greenlet(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_one = "第一条 第一篇文档原文内容。"
    raw_two = "第一条 第二篇文档第一条。\n第二条 第二篇文档第二条。"
    async with full_db() as session:
        first = _policy("失败文档", raw_text=raw_one)
        second = _policy("成功文档", source_portal="jwc", raw_text=raw_two)
        session.add_all([first, second])
        await session.flush()
        session.add_all(
            [
                PolicyChunk(
                    document_id=first.id,
                    content="第一篇原切片",
                    chunk_index=0,
                    metadata_json={},
                ),
                PolicyChunk(
                    document_id=second.id,
                    content="第二篇旧切片",
                    chunk_index=0,
                    metadata_json={},
                ),
            ]
        )
        await session.commit()
        first_id, second_id = first.id, second.id

    original_rechunk = admin_module.rechunk_policy_document

    async def flaky_rechunk(session: AsyncSession, document: PolicyDocument) -> int:
        if document.id == first_id:
            raise RuntimeError("模拟重切异常")
        return await original_rechunk(session, document)

    monkeypatch.setattr(admin_module, "rechunk_policy_document", flaky_rechunk)

    async with _client(full_db) as client:
        response = await client.post("/api/v1/admin/policies/rechunk", json={})

    assert response.status_code == 200
    payload = response.json()
    assert payload["policy_ids"] == [second_id]
    assert payload["chunk_count"] > 0
    assert any(f"政策 #{first_id} 重切失败" in warning for warning in payload["warnings"])

    async with full_db() as session:
        first_chunks = list(
            await session.scalars(
                select(PolicyChunk.content)
                .where(PolicyChunk.document_id == first_id)
                .order_by(PolicyChunk.chunk_index)
            )
        )
        second_chunks = list(
            await session.scalars(
                select(PolicyChunk.content)
                .where(PolicyChunk.document_id == second_id)
                .order_by(PolicyChunk.chunk_index)
            )
        )
        assert first_chunks == ["第一篇原切片"]
        assert second_chunks != ["第二篇旧切片"]
        assert any("第二篇文档第二条" in content for content in second_chunks)


@pytest.mark.asyncio
async def test_convert_policy_to_notice_keep_forever_and_url_validation(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        policy = _policy(
            "2026级本科生大类分流与准入实施方案",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26-342.pdf",
            raw_text="浙江财经大学2026级本科生大类分流与准入实施方案正文。",
        )
        session.add(policy)
        await session.commit()
        policy_id = policy.id

    async with _client(full_db) as client:
        bad = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={"notice_type": "notice", "source_url": "javascript:alert(1)"},
        )
        assert bad.status_code == 422

        ok = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={
                "notice_type": "notice",
                "source_portal": "open",
                "is_pinned": False,
                "keep_forever": True,
            },
        )
        assert ok.status_code == 200, ok.text
        notice_data = ok.json()["notice"]
        assert notice_data["is_pinned"] is False
        assert notice_data["keep_forever"] is True
        assert notice_data["is_expired"] is False


@pytest.mark.asyncio
async def test_convert_policy_to_notice_migrates_policy_rule_sources(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        policy = _policy(
            "2026级本科生大类分流与准入实施方案",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26-342-rule.pdf",
            raw_text="实施方案表格正文内容，含准入条件与遴选依据。",
        )
        session.add(policy)
        await session.flush()
        rule = PolicyRule(
            rule_key="major_transfer",
            revision=1,
            title="转专业核对",
            scenario="major_transfer",
            subject_scope={},
            input_schema_json={"fields": []},
            expression_json={"op": "all", "children": []},
            sources_json=[
                {
                    "source_key": "K7368",
                    "kind": "policy",
                    "document_id": policy.id,
                    "notice_id": None,
                    "title": policy.title,
                    "doc_number": policy.doc_number,
                    "clause_number": None,
                    "excerpt": "准入条件",
                    "source_url": policy.source_url,
                    "content_hash": policy.content_hash,
                    "source_label": "正式方案",
                }
            ],
            actions_json={},
            status="active",
        )
        session.add(rule)
        await session.commit()
        policy_id = policy.id
        rule_id = rule.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/policies/{policy_id}/convert-to-notice",
            json={"notice_type": "notice", "keep_forever": True},
        )
        assert response.status_code == 200, response.text
        notice_id = response.json()["notice"]["id"]

    async with full_db() as session:
        migrated_rule = await session.get(PolicyRule, rule_id)
        notice = await session.get(NoticeSnapshot, notice_id)
        assert migrated_rule is not None and notice is not None
        src = migrated_rule.sources_json[0]
        assert src["kind"] == "notice"
        assert src["notice_id"] == notice_id
        assert src["document_id"] is None
        assert src["source_url"] == notice.source_url
        assert src["content_hash"] == notice.content_hash
        check = await check_sources_payload(session, list(migrated_rule.sources_json))
        assert check.ok is True, check.reasons


@pytest.mark.asyncio
async def test_convert_notice_to_policy_migrates_policy_rule_sources(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        notice = _notice(
            "浙江财经大学本科生转专业实施办法",
            content="第一条 为规范转专业管理，制定本办法。\n第二条 申请条件按本办法执行。",
            source_portal="jwc",
        )
        session.add(notice)
        await session.flush()
        await replace_notice_chunks(session, notice)
        notice.content_hash = compute_notice_content_hash(
            notice.title,
            notice.content,
            notice.attachment_links,
        )
        rule = PolicyRule(
            rule_key="major_transfer_notice",
            revision=1,
            title="转专业通知核对",
            scenario="major_transfer",
            subject_scope={},
            input_schema_json={"fields": []},
            expression_json={"op": "all", "children": []},
            sources_json=[
                {
                    "source_key": "N100",
                    "kind": "notice",
                    "document_id": None,
                    "notice_id": notice.id,
                    "title": notice.title,
                    "doc_number": None,
                    "clause_number": "2025-10-08 通知 · 教务处说明",
                    "excerpt": "申请条件",
                    "source_url": notice.source_url,
                    "content_hash": notice.content_hash,
                    "source_label": "教务处通知",
                }
            ],
            actions_json={},
            status="active",
        )
        session.add(rule)
        await session.commit()
        notice_id = notice.id
        rule_id = rule.id

    async with _client(full_db) as client:
        response = await client.post(
            f"/api/v1/admin/notices/{notice_id}/convert-to-policy",
            json={"category": "学籍管理", "status": "effective"},
        )
        assert response.status_code == 200, response.text
        document_id = response.json()["document"]["id"]

    async with full_db() as session:
        migrated_rule = await session.get(PolicyRule, rule_id)
        doc = await session.get(PolicyDocument, document_id)
        assert migrated_rule is not None and doc is not None
        src = migrated_rule.sources_json[0]
        assert src["kind"] == "policy"
        assert src["document_id"] == document_id
        assert src["notice_id"] is None
        assert src["source_url"] == doc.source_url
        assert src["content_hash"] == doc.content_hash
        assert src["clause_number"] is None
        check = await check_sources_payload(session, list(migrated_rule.sources_json))
        assert check.ok is True, check.reasons
