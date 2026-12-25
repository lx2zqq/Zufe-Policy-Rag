"""Phase 12.2：通知切片、切片检索与学期归档清理。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.core.database import get_db
from app.main import create_app
from app.models import (
    Base,
    NoticeChunk,
    NoticeSnapshot,
    ProcessChecklist,
    User,
)
from app.services.admin import notice_lifecycle as lifecycle_module
from app.services.admin.notice_lifecycle import (
    execute_semester_rollover,
    preview_semester_rollover,
)
from app.services.embedding.service import embed_notice_snapshots
from app.services.ingestion.notice_chunker import (
    ensure_notice_chunks,
    replace_notice_chunks,
)
from app.services.llm import EmbeddingOutcome
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.retrieval.bm25_index import BM25Index
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.types import QuerySlots

CURRENT_START = date(2026, 9, 1)
ARCHIVE_START = date(2026, 2, 20)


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


class FakeEmbeddingClient:
    is_configured = True

    async def embed_texts(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
    ) -> EmbeddingOutcome:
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


class FakeReranker:
    is_configured = True

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int,
    ) -> RerankOutcome:
        return RerankOutcome(
            items=[
                RerankItem(index=index, score=1.0 - index * 0.01)
                for index in range(len(documents))
            ],
            metadata=CallMetadata(provider="fake", model="fake-reranker"),
        )


class FakeBM25:
    def __init__(self) -> None:
        self.calls = 0

    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        self.calls += 1

    def health(self) -> dict[str, Any]:
        return {"status": "ready", "notices": 0, "rebuilt_at": "fake"}


def _long_content() -> str:
    paragraphs = [
        f"第{index}条 关于勤工助学岗位申请与材料提交的说明。"
        + "申请材料包括岗位申请表、家庭经济困难证明与学院审核意见。" * 6
        for index in range(1, 13)
    ]
    table = "\n".join(
        [
            "| 项目 | 说明 |",
            "| --- | --- |",
            *[
                f"| 材料{index} | 勤工助学岗位申请材料第 {index} 项 |"
                for index in range(1, 15)
            ],
        ]
    )
    return "\n\n".join([*paragraphs, table])


def _medium_content() -> str:
    """约 900 字且无条款编号，确保按自然段切成多个切片。"""

    return "\n\n".join(
        [
            "勤工助学岗位申请需要提交岗位申请表、家庭经济困难证明与学院审核意见。"
            * 10,
            "勤工助学岗位申请流程包括个人申请、学院初审、学校复审与结果公示。"
            * 10,
            "勤工助学岗位申请材料应当真实完整，弄虚作假将取消申请资格。" * 10,
        ]
    )


def _notice(
    title: str,
    *,
    notice_type: str = "notice",
    publish_date: date | None,
    content: str | None,
    is_pinned: bool = False,
    keep_forever: bool = False,
    is_expired: bool = False,
    attachment_links: list[Any] | None = None,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="jwc",
        notice_type=notice_type,
        source_url=f"https://jwc.zufe.edu.cn/info/{title}.htm",
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 4, tzinfo=UTC),
        content=content,
        attachment_links=attachment_links or [],
        is_expired=is_expired,
        is_pinned=is_pinned,
        keep_forever=keep_forever,
        embedding=None,
    )


async def _chunk_count(session: AsyncSession, notice_id: int) -> int:
    return int(
        await session.scalar(
            select(func.count(NoticeChunk.id)).where(
                NoticeChunk.notice_id == notice_id
            )
        )
        or 0
    )


async def _seed_lifecycle(factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with factory() as session:
        old = _notice(
            "往届勤工助学通知",
            publish_date=date(2025, 10, 1),
            content="往届勤工助学岗位申请通知正文。",
        )
        previous = _notice(
            "上学期奖学金通知",
            publish_date=date(2026, 3, 1),
            content="上学期奖学金评审通知正文。",
        )
        current = _notice(
            "本学期选课通知",
            publish_date=date(2026, 10, 1),
            content="本学期选课安排通知正文。",
        )
        pinned = _notice(
            "长期保留的资助通知",
            publish_date=date(2025, 5, 1),
            content="长期保留的资助政策通知正文。",
            keep_forever=True,
        )
        referenced = _notice(
            "被办事清单引用的通知",
            publish_date=date(2025, 6, 1),
            content="被办事清单引用的勤工助学通知正文。",
        )
        guide = _notice(
            "长期办事指南",
            notice_type="guide",
            publish_date=date(2024, 1, 1),
            content="办事指南正文。",
        )
        calendar = _notice(
            "2024-2025学年校历",
            notice_type="calendar",
            publish_date=date(2024, 4, 1),
            content="校历正文。",
        )
        session.add_all([old, previous, current, pinned, referenced, guide, calendar])
        await session.flush()
        for notice in (old, previous, current, pinned, referenced, guide, calendar):
            await replace_notice_chunks(session, notice)
        old_chunk_count = await _chunk_count(session, old.id)
        previous_chunk_count = await _chunk_count(session, previous.id)
        session.add(
            ProcessChecklist(
                process_name="勤工助学申请",
                category="学生资助",
                steps_json={"steps": ["提交申请"]},
                source_doc_ids=[],
                source_notice_ids=[referenced.id],
            )
        )
        await session.commit()
        return {
            "old": old.id,
            "previous": previous.id,
            "current": current.id,
            "pinned": pinned.id,
            "referenced": referenced.id,
            "guide": guide.id,
            "calendar": calendar.id,
            "old_chunks": old_chunk_count,
            "previous_chunks": previous_chunk_count,
        }


@pytest.mark.asyncio
async def test_long_notice_chunks_fallback_and_embeddings(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        long_notice = _notice(
            "长通知",
            publish_date=date(2026, 10, 1),
            content=_long_content(),
        )
        empty_notice = _notice(
            "图片通知",
            publish_date=date(2026, 10, 2),
            content=None,
            attachment_links=[
                {"name": "校历原图", "url": "https://jwc.zufe.edu.cn/calendar.jpg"}
            ],
        )
        legacy_notice = _notice(
            "存量通知",
            publish_date=date(2026, 10, 3),
            content="存量通知正文。",
        )
        session.add_all([long_notice, empty_notice, legacy_notice])
        await session.flush()

        long_chunk_count = await replace_notice_chunks(session, long_notice)
        await replace_notice_chunks(session, empty_notice)
        assert await ensure_notice_chunks(session, [legacy_notice.id]) == 1
        assert await ensure_notice_chunks(session, [legacy_notice.id]) == 0
        await session.commit()

        long_chunks = list(
            await session.scalars(
                select(NoticeChunk)
                .where(NoticeChunk.notice_id == long_notice.id)
                .order_by(NoticeChunk.chunk_index)
            )
        )
        empty_chunks = list(
            await session.scalars(
                select(NoticeChunk).where(
                    NoticeChunk.notice_id == empty_notice.id
                )
            )
        )

    assert long_chunk_count == len(long_chunks) > 1
    assert [chunk.chunk_index for chunk in long_chunks] == list(
        range(len(long_chunks))
    )
    assert len(empty_chunks) == 1
    assert "图片通知" in empty_chunks[0].content
    assert "校历原图" in empty_chunks[0].content

    async with full_db() as session:
        total_chunks = int(
            await session.scalar(select(func.count(NoticeChunk.id))) or 0
        )
        stats = await embed_notice_snapshots(
            session,
            client=FakeEmbeddingClient(),  # type: ignore[arg-type]
            notice_ids=[long_notice.id, empty_notice.id, legacy_notice.id],
        )
        missing = int(
            await session.scalar(
                select(func.count(NoticeChunk.id)).where(
                    NoticeChunk.embedding.is_(None)
                )
            )
            or 0
        )

    assert stats.failed == 0
    assert stats.notice_embedded == total_chunks
    assert missing == 0


@pytest.mark.asyncio
async def test_chunk_level_bm25_and_hybrid_notice_retrieval(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        active = _notice(
            "勤工助学岗位申请通知",
            publish_date=date(2026, 10, 1),
            content=_medium_content(),
        )
        expired = _notice(
            "往期勤工助学岗位申请通知",
            publish_date=date(2024, 9, 1),
            content=_medium_content(),
            is_expired=True,
        )
        noise = [
            _notice(
                f"校园网络维护通知{index}",
                publish_date=date(2026, 10, index + 2),
                content=f"关于校园网络维护与宿舍安全检查的通知正文 {index}。",
            )
            for index in range(1, 7)
        ]
        session.add_all([active, expired, *noise])
        await session.flush()
        for notice in (active, expired, *noise):
            await replace_notice_chunks(session, notice)
        await session.commit()

        await embed_notice_snapshots(
            session,
            client=FakeEmbeddingClient(),  # type: ignore[arg-type]
            notice_ids=[active.id, expired.id],
        )
        index = BM25Index()
        await index.rebuild_from_db(session)

        active_count = await _chunk_count(session, active.id)
        expired_count = await _chunk_count(session, expired.id)
        noise_count = sum(
            [await _chunk_count(session, notice.id) for notice in noise]
        )
        assert index.notice_count == active_count + expired_count + noise_count

        hits = index.search_notices("勤工助学 岗位申请", top_k=20)
        assert hits
        assert {hit.entry.notice_id for hit in hits} == {active.id}
        assert all(hit.entry.chunk_id > 0 for hit in hits)

        included = index.search_notices(
            "勤工助学 岗位申请",
            top_k=20,
            include_expired=True,
        )
        assert {hit.entry.notice_id for hit in included} == {active.id, expired.id}

        retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=FakeReranker(),
            deepseek=None,
            bm25=index,
        )
        candidates, trace = await retriever._retrieve_notices(  # noqa: SLF001
            "勤工助学 岗位申请",
            None,
            slots=QuerySlots(intent="notice_query"),
            include_expired=False,
        )

    assert trace["bm25_status"] == "ok"
    assert candidates
    assert all(candidate.notice_id == active.id for candidate in candidates)
    assert all(candidate.notice_chunk_id is not None for candidate in candidates)
    assert all(candidate.is_expired is False for candidate in candidates)


@pytest.mark.asyncio
async def test_vector_notice_query_filters_expired_snapshots() -> None:
    class EmptyResult:
        def all(self) -> list[Any]:
            return []

    class RecordingSession:
        def __init__(self) -> None:
            self.statements: list[str] = []

        async def execute(self, statement: Any) -> EmptyResult:
            self.statements.append(str(statement))
            return EmptyResult()

    session = RecordingSession()
    retriever = HybridRetriever(
        session,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=None,
        deepseek=None,
    )
    candidates = await retriever._vector_notice_candidates(  # noqa: SLF001
        [0.1, 0.2],
        limit=5,
        include_expired=False,
    )

    assert candidates == []
    sql = session.statements[0].lower()
    assert "from notice_chunks join notice_snapshots" in sql
    assert "notice_chunks.embedding is not null" in sql
    assert "notice_snapshots.is_expired is false" in sql


@pytest.mark.asyncio
async def test_semester_rollover_preview_and_execute(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_lifecycle(full_db)
    fake_bm25 = FakeBM25()
    monkeypatch.setattr(lifecycle_module, "bm25_index", fake_bm25)

    async with full_db() as session:
        preview = await preview_semester_rollover(
            session,
            current_semester_start=CURRENT_START,
            archive_before=ARCHIVE_START,
        )
        old_still_exists = await session.get(NoticeSnapshot, ids["old"])
        previous = await session.get(NoticeSnapshot, ids["previous"])

    assert preview.dry_run is True
    assert preview.archive_count == 2  # 上学期奖学金通知 + 2024-2025学年旧校历
    assert preview.delete_count == 1
    assert preview.deleted_chunk_count == ids["old_chunks"]
    assert preview.skipped_pinned_count == 1
    assert preview.skipped_referenced_count == 1
    assert preview.protected_count == 2
    assert set(preview.archived_titles) == {"上学期奖学金通知", "2024-2025学年校历"}
    assert preview.deleted_titles == ["往届勤工助学通知"]
    assert preview.referenced_titles == ["被办事清单引用的通知"]
    assert old_still_exists is not None
    assert previous is not None
    assert previous.is_expired is False

    async with full_db() as session:
        stats = await execute_semester_rollover(
            session,
            current_semester_start=CURRENT_START,
            archive_before=ARCHIVE_START,
        )

    assert stats.dry_run is False
    assert stats.archive_count == 2
    assert stats.delete_count == 1
    assert stats.bm25 is not None
    assert fake_bm25.calls == 1

    async with full_db() as session:
        assert await session.get(NoticeSnapshot, ids["old"]) is None
        assert await _chunk_count(session, ids["old"]) == 0
        previous = await session.get(NoticeSnapshot, ids["previous"])
        assert previous is not None
        assert previous.is_expired is True
        assert await _chunk_count(session, ids["previous"]) == ids["previous_chunks"]

        for key in ("current", "pinned", "referenced", "guide"):
            notice = await session.get(NoticeSnapshot, ids[key])
            assert notice is not None
            assert notice.is_expired is False
            assert await _chunk_count(session, ids[key]) > 0
        # 往学年校历保留不删除，但会被自动归档以避免污染当前学年检索。
        old_calendar = await session.get(NoticeSnapshot, ids["calendar"])
        assert old_calendar is not None
        assert old_calendar.is_expired is True
        assert await _chunk_count(session, ids["calendar"]) > 0


@pytest.mark.asyncio
async def test_semester_rollover_default_archive_only_and_delete_past(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_lifecycle(full_db)

    async with full_db() as session:
        preview = await preview_semester_rollover(
            session,
            current_semester_start=CURRENT_START,
            archive_before=None,
        )

        # 未显式指定删除边界时默认仅归档，不物理删除任何往学年通知。
        assert preview.archive_count == 4
        assert set(preview.archived_titles) == {
            "往届勤工助学通知",
            "上学期奖学金通知",
            "被办事清单引用的通知",
            "2024-2025学年校历",
        }
        assert preview.delete_count == 0
        assert preview.deleted_titles == []
        assert preview.skipped_pinned_count == 1
        assert preview.skipped_referenced_count == 0
        assert preview.protected_count == 2

        # 显式开启 delete_past 后才删除全部往学年普通通知（被引用/长期保留/指南/校历豁免）。
        delete_preview = await preview_semester_rollover(
            session,
            current_semester_start=CURRENT_START,
            archive_before=None,
            delete_past=True,
        )
        assert delete_preview.archive_count == 1  # 2024-2025学年旧校历仅归档不删除
        assert delete_preview.archived_titles == ["2024-2025学年校历"]
        assert delete_preview.delete_count == 2
        assert set(delete_preview.deleted_titles) == {
            "往届勤工助学通知",
            "上学期奖学金通知",
        }
        assert delete_preview.skipped_pinned_count == 1
        assert delete_preview.skipped_referenced_count == 1
        assert delete_preview.protected_count == 2


@asynccontextmanager
async def _admin_client(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    admin = User(
        id=1,
        username="phase122-admin",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
    )
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_semester_rollover_admin_api_dry_run_then_apply(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_lifecycle(full_db)
    fake_bm25 = FakeBM25()
    monkeypatch.setattr(lifecycle_module, "bm25_index", fake_bm25)

    payload = {
        "current_semester_start": CURRENT_START.isoformat(),
        "archive_before": ARCHIVE_START.isoformat(),
    }
    async with _admin_client(full_db) as client:
        safe_preview = await client.post(
            "/api/v1/admin/notices/semester-rollover",
            json={
                "dry_run": True,
                "current_semester_start": CURRENT_START.isoformat(),
            },
        )
        assert safe_preview.status_code == 200, safe_preview.text
        assert safe_preview.json()["archive_count"] == 4
        assert safe_preview.json()["delete_count"] == 0
        assert "仅归档模式" in safe_preview.json()["message"]

        preview = await client.post(
            "/api/v1/admin/notices/semester-rollover",
            json={**payload, "dry_run": True},
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["archive_count"] == 2
        assert preview.json()["delete_count"] == 1
        assert "仅归档模式" not in preview.json()["message"]

        invalid = await client.post(
            "/api/v1/admin/notices/semester-rollover",
            json={
                "dry_run": True,
                "current_semester_start": CURRENT_START.isoformat(),
                "archive_before": "2027-01-01",
            },
        )
        assert invalid.status_code == 422
        assert invalid.json()["code"] == "INVALID_ROLLOVER_RANGE"

        conflict = await client.post(
            "/api/v1/admin/notices/semester-rollover",
            json={
                "dry_run": True,
                "current_semester_start": CURRENT_START.isoformat(),
                "archive_only": True,
                "delete_past": True,
            },
        )
        assert conflict.status_code == 422
        assert conflict.json()["code"] == "INVALID_ROLLOVER_RANGE"

        executed = await client.post(
            "/api/v1/admin/notices/semester-rollover",
            json={**payload, "dry_run": False},
        )
        assert executed.status_code == 200, executed.text
        assert executed.json()["message"].startswith("学年归档与清理完成")

    async with full_db() as session:
        assert await session.get(NoticeSnapshot, ids["old"]) is None
        previous = await session.get(NoticeSnapshot, ids["previous"])
        assert previous is not None
        assert previous.is_expired is True
    assert fake_bm25.calls == 1
