"""阶段 3：管理端同步一致性、覆盖标记与安全加固回归测试。"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import (
    get_current_user,
    get_llm_clients,
    get_notice_blocklist_path,
    get_notice_manifest_path,
)
from app.api.v1 import admin as admin_module
from app.core.config import settings
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import hash_password
from app.main import create_app
from app.models.base import Base
from app.models.notice import (
    NoticeChunk,
    NoticeSnapshot,
    ProcessChecklist,
    ProcessChecklistTombstone,
)
from app.models.policy import (
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.models.user import User
from app.schemas.admin import NoticeUpdateRequest
from app.schemas.notices import NoticeAttachment, NoticeAttachmentInput
from app.services.admin import notice_lifecycle
from app.services.admin.notice_lifecycle import execute_semester_rollover
from app.services.admin.notice_refresh import NoticeRefreshService
from app.services.ingestion import image_notices, notice_blocklist, notice_lock, notice_sync
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.metadata_extractor import normalize_doc_number
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.ingestion.notice_sync import (
    SHANGHAI_TZ,
    NoticeSyncInProgressError,
    NoticeSyncService,
)
from app.services.ingestion.relation_extractor import extract_relations


@pytest_asyncio.fixture
async def db_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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

    def health(self) -> dict[str, Any]:
        return {"status": "ready"}


class _DisabledEmbedding:
    is_configured = False


class _FakeDeepSeek:
    is_configured = True

    def __init__(self) -> None:
        self.calls = 0

    async def extract_image_text(self, _data_uri: str, *, title: str) -> str:
        self.calls += 1
        return "不应调用"


def _admin_user() -> User:
    return User(
        id=1,
        username="stage3_admin",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
        is_active=True,
        token_version=1,
    )


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
    *,
    blocklist_path: Path | None = None,
    manifest_path: Path | None = None,
    clients: Any | None = None,
    authenticate: bool = True,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    if authenticate:
        app.dependency_overrides[get_current_user] = _admin_user
    if blocklist_path is not None:
        app.dependency_overrides[get_notice_blocklist_path] = lambda: blocklist_path
    if manifest_path is not None:
        app.dependency_overrides[get_notice_manifest_path] = lambda: manifest_path
    if clients is not None:
        app.dependency_overrides[get_llm_clients] = lambda: clients
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


def _snapshot(
    title: str,
    source_url: str,
    *,
    publish_date: date | None = date(2026, 10, 1),
    content: str | None = None,
    is_expired: bool = False,
    is_pinned: bool = False,
    notice_type: str = "notice",
    attachment_links: list[Any] | None = None,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="zufe",
        notice_type=notice_type,
        source_url=source_url,
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 4, tzinfo=UTC),
        content=content if content is not None else f"{title}正文。",
        attachment_links=attachment_links or [],
        is_expired=is_expired,
        is_pinned=is_pinned,
        embedding=None,
    )


def _manifest_notice(title: str, source_url: str, **overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "title": title,
        "source_portal": "zufe",
        "notice_type": "notice",
        "source_url": source_url,
        "publish_date": "2026-10-01",
        "fetched_at": "2026-12-04T08:00:00+00:00",
        "content": f"{title}正文。",
        "attachment_links": [],
        "is_expired": False,
    }
    item.update(overrides)
    return item


@pytest.mark.asyncio
async def test_semester_rollover_blacklists_deleted_and_marks_archive_override(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_lifecycle, "bm25_index", _FakeBM25())
    deleted_url = "https://www.zufe.edu.cn/info/old-rollover.htm"
    kept_url = "https://www.zufe.edu.cn/info/keep-rollover.htm"
    manifest_path = tmp_path / "manifests" / "notices_manifest.json"
    blocklist_path = tmp_path / "logs" / "ignored_notice_urls.json"
    write_manifest_json(
        manifest_path,
        [
            {"title": "往届通知", "source_url": deleted_url},
            {"title": "保留通知", "source_url": kept_url},
        ],
    )
    async with db_factory() as session:
        old = _snapshot("往届通知", deleted_url, publish_date=date(2025, 10, 1))
        previous = _snapshot("上学期通知", "https://www.zufe.edu.cn/info/prev.htm",
                             publish_date=date(2026, 3, 1))
        session.add_all([old, previous])
        await session.flush()
        await replace_notice_chunks(session, old)
        await session.commit()
        old_id, previous_id = old.id, previous.id

    async with db_factory() as session:
        stats = await execute_semester_rollover(
            session,
            current_semester_start=date(2026, 9, 1),
            archive_before=date(2026, 2, 20),
            blocklist_path=blocklist_path,
            manifest_path=manifest_path,
        )

    assert stats.delete_count == 1
    assert stats.archive_count == 1
    async with db_factory() as session:
        assert await session.get(NoticeSnapshot, old_id) is None
        archived = await session.get(NoticeSnapshot, previous_id)
        assert archived is not None
        assert archived.is_expired is True
        assert archived.is_expired_override is True
        remaining_chunks = int(
            await session.scalar(
                select(func.count(NoticeChunk.id)).where(NoticeChunk.notice_id == old_id)
            )
            or 0
        )
        assert remaining_chunks == 0

    assert json.loads(blocklist_path.read_text(encoding="utf-8")) == [deleted_url]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["source_url"] for item in manifest["items"]] == [kept_url]


@pytest.mark.asyncio
async def test_convert_notice_to_policy_blacklists_and_removes_manifest(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    notice_url = "https://www.zufe.edu.cn/info/convert-me.htm"
    kept_url = "https://www.zufe.edu.cn/info/keep-convert.htm"
    manifest_path = tmp_path / "manifests" / "notices_manifest.json"
    blocklist_path = tmp_path / "logs" / "ignored_notice_urls.json"
    write_manifest_json(
        manifest_path,
        [
            {"title": "待转政策通知", "source_url": notice_url},
            {"title": "保留通知", "source_url": kept_url},
        ],
    )
    async with db_factory() as session:
        notice = _snapshot(
            "关于开展勤工助学岗位申请的通知",
            notice_url,
            content=(
                "浙江财经大学文件\n"
                "浙财大〔2025〕12号\n"
                "第一条 为规范勤工助学岗位申请，制定本通知。\n"
                "第二条 申请材料包括岗位申请表和家庭经济困难证明。"
            ),
        )
        session.add(notice)
        await session.commit()
        notice_id = notice.id

    clients = SimpleNamespace(embedding=_DisabledEmbedding(), deepseek=None)
    async with _api_client(
        db_factory,
        blocklist_path=blocklist_path,
        manifest_path=manifest_path,
        clients=clients,
    ) as client:
        response = await client.post(
            f"/api/v1/admin/notices/{notice_id}/convert-to-policy",
            json={"status": "effective"},
        )

    assert response.status_code == 200, response.text
    assert response.json()["document"]["status"] == "effective"
    async with db_factory() as session:
        assert await session.get(NoticeSnapshot, notice_id) is None
        document = await session.scalar(select(PolicyDocument))
        assert document is not None
        assert document.status_override == "effective"
    assert json.loads(blocklist_path.read_text(encoding="utf-8")) == [notice_url]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["source_url"] for item in manifest["items"]] == [kept_url]


@pytest.mark.asyncio
async def test_delete_notice_file_failure_rolls_back_database_delete(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    notice_url = "https://www.zufe.edu.cn/info/delete-fail.htm"
    manifest_path = tmp_path / "manifests" / "notices_manifest.json"
    write_manifest_json(
        manifest_path,
        [
            {"title": "待删除通知", "source_url": notice_url},
            {"title": "保留通知", "source_url": "https://www.zufe.edu.cn/info/keep.htm"},
        ],
    )
    blocker = tmp_path / "not_a_directory"
    blocker.write_text("file", encoding="utf-8")
    # 黑名单父路径是普通文件，mkdir 会失败，用于验证文件失败时数据库尚未提交。
    bad_blocklist_path = blocker / "ignored_notice_urls.json"
    async with db_factory() as session:
        notice = _snapshot("待删除通知", notice_url)
        session.add(notice)
        await session.commit()
        notice_id = notice.id

    async with _api_client(
        db_factory,
        blocklist_path=bad_blocklist_path,
        manifest_path=manifest_path,
    ) as client:
        response = await client.delete(f"/api/v1/admin/notices/{notice_id}")

    assert response.status_code == 500
    assert response.json()["code"] == "NOTICE_DELETE_FAILED"
    async with db_factory() as session:
        assert await session.get(NoticeSnapshot, notice_id) is not None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["items"]) == 2


def test_notice_governance_paths_support_settings_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocklist = tmp_path / "custom" / "blocklist.json"
    manifest = tmp_path / "custom" / "notices_manifest.json"
    monkeypatch.setattr(settings, "notice_blocklist_path", str(blocklist))
    monkeypatch.setattr(settings, "notice_manifest_path", str(manifest))

    assert notice_blocklist.resolve_notice_blocklist_path() == blocklist.resolve()
    assert notice_blocklist.resolve_notice_manifest_path() == manifest.resolve()


@pytest.mark.asyncio
async def test_patch_notice_sets_expiry_override_and_reingest_respects_it(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    stale_url = "https://www.zufe.edu.cn/info/stale-keep-active.htm"
    expired_url = "https://www.zufe.edu.cn/info/recent-keep-expired.htm"
    auto_url = "https://www.zufe.edu.cn/info/auto-expire.htm"
    async with db_factory() as session:
        stale = _snapshot(
            "旧通知手工恢复",
            stale_url,
            publish_date=date(2023, 1, 1),
            content="旧通知正文。",
        )
        recent = _snapshot(
            "近期通知手工过期",
            expired_url,
            publish_date=date(2026, 10, 1),
            content="近期通知正文。",
        )
        auto = _snapshot(
            "正常自动过期",
            auto_url,
            publish_date=date(2023, 1, 1),
            content="自动过期正文。",
        )
        session.add_all([stale, recent, auto])
        await session.commit()
        stale_id, recent_id, auto_id = stale.id, recent.id, auto.id

    async with _api_client(db_factory) as client:
        first = await client.patch(
            f"/api/v1/admin/notices/{stale_id}",
            json={"is_expired": False},
        )
        second = await client.patch(
            f"/api/v1/admin/notices/{recent_id}",
            json={"is_expired": True},
        )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    manifest = tmp_path / "notices_manifest.json"
    write_manifest_json(
        manifest,
        [
            _manifest_notice(
                "旧通知手工恢复",
                stale_url,
                publish_date="2023-01-01",
                content="旧通知正文。",
            ),
            _manifest_notice(
                "近期通知手工过期",
                expired_url,
                content="近期通知正文。",
            ),
            _manifest_notice(
                "正常自动过期",
                auto_url,
                publish_date="2023-01-01",
                content="自动过期正文。",
            ),
        ],
    )
    async with db_factory() as session:
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()
        stale = await session.get(NoticeSnapshot, stale_id)
        recent = await session.get(NoticeSnapshot, recent_id)
        auto = await session.get(NoticeSnapshot, auto_id)

    assert stale is not None and stale.is_expired is False
    assert stale.is_expired_override is False
    assert recent is not None and recent.is_expired is True
    assert recent.is_expired_override is True
    assert auto is not None and auto.is_expired is True
    assert auto.is_expired_override is None


@pytest.mark.asyncio
async def test_refresh_and_sync_share_operation_lock(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())

    sync_started = asyncio.Event()

    async def blocking_sync_runner(
        _mode: str,
        _since_days: int | None,
        _since_date: date | None,
    ) -> str:
        sync_started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    service = NoticeSyncService(
        runner=blocking_sync_runner,
        state_path=tmp_path / "state.json",
        manifest_path=tmp_path / "manifest.json",
        crawl_status_path=tmp_path / "crawl.json",
        project_root=tmp_path,
    )
    async with db_factory() as session:
        sync_task = asyncio.create_task(
            service.run(session, mode="incremental", since_days=2)
        )
        try:
            await sync_started.wait()
            refresh = NoticeRefreshService(runner=lambda _mode: asyncio.sleep(0))
            with pytest.raises(AppError) as exc_info:
                await refresh.refresh(None, mode="smoke")  # type: ignore[arg-type]
            assert exc_info.value.code == "NOTICE_REFRESH_IN_PROGRESS"
        finally:
            sync_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sync_task

        refresh_started = asyncio.Event()

        async def blocking_refresh_runner(_mode: str) -> str:
            refresh_started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        refresh_service = NoticeRefreshService(runner=blocking_refresh_runner)
        refresh_task = asyncio.create_task(
            refresh_service.refresh(None, mode="smoke")  # type: ignore[arg-type]
        )
        try:
            await refresh_started.wait()
            with pytest.raises(NoticeSyncInProgressError):
                await service.run(session, mode="incremental", since_days=2)
        finally:
            refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await refresh_task

    assert notice_lock.notice_operation_running() is False


@pytest.mark.asyncio
async def test_missing_auth_watermark_keeps_earlier_public_watermark(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())
    auth_path = tmp_path / "zufe_state.json"
    auth_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(notice_sync, "resolve_auth_state_path", lambda: auth_path)
    today = datetime.now(SHANGHAI_TZ).date()
    public_anchor = today - timedelta(days=30)
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps({"last_success_date": public_anchor.isoformat()}),
        encoding="utf-8",
    )
    status_path = tmp_path / "crawl_status.json"
    calls: list[tuple[str, int | None, date | None]] = []

    async def runner(
        mode: str,
        since_days: int | None,
        since_date: date | None,
    ) -> str:
        calls.append((mode, since_days, since_date))
        status_path.write_text(json.dumps({"changed_urls": []}), encoding="utf-8")
        return ""

    service = NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=tmp_path / "notices_manifest.json",
        crawl_status_path=status_path,
        project_root=tmp_path,
    )
    async with db_factory() as session:
        await service.run(session, mode="incremental", since_days=2)

    assert calls == [("incremental", 2, public_anchor - timedelta(days=1))]


def test_relation_extractor_ignores_keywords_inside_titles_and_extracts_supersedes() -> None:
    false_positive = (
        "浙财大〔2023〕438号关于印发《浙江财经大学本科生课程替代、免修及认定规定》的通知"
        "各部门、各单位：《浙江财经大学本科生课程替代、免修及认定规定》已经学校研究通过，"
        "现予以印发，请遵照执行。"
    )
    assert extract_relations(false_positive) == []

    relations = extract_relations(
        "第一条 原《旧版管理办法》（浙财大〔2020〕1号）由本办法替代施行。"
    )
    assert len(relations) == 1
    assert relations[0].relation_type == "supersedes"
    assert relations[0].old_title == "旧版管理办法"
    assert relations[0].old_doc_number == normalize_doc_number("浙财大〔2020〕1号")


def _write_supersede_manifest(tmp_path: Path) -> Path:
    old_file = tmp_path / "old_policy.txt"
    old_file.write_text(
        "浙江财经大学旧版管理办法\n"
        "浙财大〔2020〕1号\n"
        "第一条 为规范管理，制定本办法。\n"
        "2020年1月1日\n",
        encoding="utf-8",
    )
    new_file = tmp_path / "new_policy.txt"
    new_file.write_text(
        "浙江财经大学新版管理办法\n"
        "浙财大〔2025〕1号\n"
        "第一条 本办法自发布之日起施行。\n"
        "第二条 原《旧版管理办法》（浙财大〔2020〕1号）由本办法替代施行。\n"
        "2025年1月1日\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "policies_manifest.json"
    write_manifest_json(
        manifest,
        [
            {
                "title": "旧版管理办法",
                "source_portal": "open",
                "source_url": "https://open.zufe.edu.cn/info/old-supersede.htm",
                "file_path": str(old_file),
                "doc_number": "浙财大〔2020〕1号",
                "issue_date": "2020-01-01",
                "status": "effective",
            },
            {
                "title": "新版管理办法",
                "source_portal": "open",
                "source_url": "https://open.zufe.edu.cn/info/new-supersede.htm",
                "file_path": str(new_file),
                "doc_number": "浙财大〔2025〕1号",
                "issue_date": "2025-01-01",
                "status": "effective",
            },
        ],
    )
    return manifest


@pytest.mark.asyncio
async def test_ingest_supersedes_repeals_old_policy_and_updates_chunk_metadata(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = _write_supersede_manifest(tmp_path)
    async with db_factory() as session:
        stats = await ingest_corpus(
            session,
            policies_manifest=manifest,
            project_root=tmp_path,
        )
        await session.commit()
        documents = {
            document.title: document
            for document in await session.scalars(select(PolicyDocument))
        }
        old_doc = documents["旧版管理办法"]
        relations = list(await session.scalars(select(PolicyRelation)))
        old_chunks = list(
            await session.scalars(
                select(PolicyChunk).where(PolicyChunk.document_id == old_doc.id)
            )
        )

    assert stats.relations_created >= 1
    assert any(relation.relation_type == "supersedes" for relation in relations)
    assert old_doc.status == "repealed"
    assert old_chunks
    assert all(chunk.metadata_json["status"] == "repealed" for chunk in old_chunks)


@pytest.mark.asyncio
async def test_reingest_does_not_override_manual_status_restore(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    manifest = _write_supersede_manifest(tmp_path)
    async with db_factory() as session:
        await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()
        old_doc = await session.scalar(
            select(PolicyDocument).where(PolicyDocument.title == "旧版管理办法")
        )
        assert old_doc is not None
        old_id = old_doc.id

    async with _api_client(db_factory) as client:
        restored = await client.patch(
            f"/api/v1/admin/policies/{old_id}",
            json={"status": "effective"},
        )
    assert restored.status_code == 200, restored.text

    async with db_factory() as session:
        await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()
        old_doc = await session.get(PolicyDocument, old_id)
        assert old_doc is not None
        old_chunks = list(
            await session.scalars(
                select(PolicyChunk).where(PolicyChunk.document_id == old_id)
            )
        )
        assert old_doc.status == "effective"
        assert old_doc.status_override == "effective"
        assert all(chunk.metadata_json["status"] == "effective" for chunk in old_chunks)


@pytest.mark.asyncio
async def test_deleted_relation_tombstone_prevents_sync_resurrection(
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    async with db_factory() as session:
        old_doc = PolicyDocument(
            title="旧版管理办法",
            doc_number="浙财大〔2020〕1号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/tombstone-old.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第一条 旧版管理办法正文。",
            content_hash="a" * 64,
        )
        new_doc = PolicyDocument(
            title="新版管理办法",
            doc_number="浙财大〔2025〕1号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/tombstone-new.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第一条 原《旧版管理办法》（浙财大〔2020〕1号）同时废止。",
            content_hash="b" * 64,
        )
        session.add_all([old_doc, new_doc])
        await session.commit()
        old_id, new_id = old_doc.id, new_doc.id

    async with db_factory() as session:
        first = await ingest_corpus(session)
        await session.commit()
        relation = await session.scalar(select(PolicyRelation))
        assert first.relations_created == 1
        assert relation is not None
        relation_id = relation.id

    async with _api_client(db_factory) as client:
        deleted = await client.delete(f"/api/v1/admin/policy-relations/{relation_id}")
    assert deleted.status_code == 204

    async with db_factory() as session:
        assert await session.scalar(select(PolicyRelation)) is None
        tombstone = await session.scalar(select(PolicyRelationTombstone))
        assert tombstone is not None
        second = await ingest_corpus(session)
        await session.commit()
        assert second.relations_suppressed == 1
        assert second.relations_created == 0
        assert await session.scalar(select(PolicyRelation)) is None

    async with _api_client(db_factory) as client:
        recreated = await client.post(
            "/api/v1/admin/policy-relations",
            json={
                "new_doc_id": new_id,
                "old_doc_id": old_id,
                "relation_type": "repeals",
                "evidence_clause": "原办法同时废止",
            },
        )
    assert recreated.status_code == 200, recreated.text
    async with db_factory() as session:
        assert await session.scalar(select(PolicyRelation)) is not None
        assert await session.scalar(select(PolicyRelationTombstone)) is None


@pytest.mark.asyncio
async def test_default_checklist_tombstones_prevent_resurrection(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "notices_manifest.json"
    write_manifest_json(manifest, [])
    async with db_factory() as session:
        first = await ingest_corpus(
            session,
            notices_manifest=manifest,
            project_root=tmp_path,
        )
        await session.commit()
        assert first.checklists_created == 11
        defer = await session.scalar(
            select(ProcessChecklist).where(ProcessChecklist.process_name == "缓考申请")
        )
        award = await session.scalar(
            select(ProcessChecklist).where(ProcessChecklist.process_name == "奖助学金申请")
        )
        assert defer is not None and award is not None
        defer_id, award_id = defer.id, award.id

    async with _api_client(db_factory) as client:
        deleted = await client.delete(f"/api/v1/admin/processes/{defer_id}")
        assert deleted.status_code == 204
        renamed = await client.patch(
            f"/api/v1/admin/processes/{award_id}",
            json={"process_name": "奖助学金申请（学院）"},
        )
        assert renamed.status_code == 200, renamed.text

    async with db_factory() as session:
        second = await ingest_corpus(
            session,
            notices_manifest=manifest,
            project_root=tmp_path,
        )
        await session.commit()
        names = set(await session.scalars(select(ProcessChecklist.process_name)))
        tombstones = set(
            await session.scalars(select(ProcessChecklistTombstone.process_name))
        )
        assert second.checklists_suppressed == 2
        assert "缓考申请" not in names
        assert "奖助学金申请" not in names
        assert "奖助学金申请（学院）" in names
        assert {"缓考申请", "奖助学金申请"} <= tombstones

    async with _api_client(db_factory) as client:
        recreated = await client.post(
            "/api/v1/admin/processes",
            json={"process_name": "缓考申请"},
        )
    assert recreated.status_code == 200, recreated.text
    async with db_factory() as session:
        assert (
            await session.scalar(
                select(ProcessChecklistTombstone).where(
                    ProcessChecklistTombstone.process_name == "缓考申请"
                )
            )
            is None
        )


@pytest.mark.asyncio
async def test_image_local_path_requires_allowed_directory(tmp_path: Path) -> None:
    png = b"\x89PNG\r\n\x1a\nfake-image"
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    inside = allowed_dir / "ok.png"
    inside.write_bytes(png)
    outside = tmp_path / "secret.png"
    outside.write_bytes(png)

    data_uri = await image_notices.image_source_to_data_uri(
        str(inside),
        base_dir=allowed_dir,
        allowed_dir=allowed_dir,
    )
    assert data_uri.startswith("data:image/png;base64,")

    with pytest.raises(image_notices.ImageParseError, match="不允许读取本地图片路径"):
        await image_notices.image_source_to_data_uri(str(outside))
    with pytest.raises(image_notices.ImageParseError, match="超出允许目录"):
        await image_notices.image_source_to_data_uri(
            str(outside),
            base_dir=allowed_dir,
            allowed_dir=allowed_dir,
        )
    with pytest.raises(image_notices.ImageParseError, match="超出允许目录"):
        await image_notices.image_source_to_data_uri(
            "../secret.png",
            base_dir=allowed_dir,
            allowed_dir=allowed_dir,
        )
    with pytest.raises(image_notices.ImageParseError, match="不允许读取本地图片路径"):
        await image_notices.image_source_to_data_uri(
            str(inside),
            base_dir=allowed_dir,
            allowed_dir=allowed_dir,
            allow_local=False,
        )


@pytest.mark.asyncio
async def test_image_remote_stream_aborts_over_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(image_notices, "_resolve_host_ips", fake_resolve)
    monkeypatch.setattr(image_notices, "MAX_IMAGE_BYTES", 8)

    class _CountingStream(httpx.AsyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks
            self.yielded = 0

        async def __aiter__(self):
            for chunk in self._chunks:
                self.yielded += 1
                yield chunk

        async def aclose(self) -> None:
            return None

    stream = _CountingStream([b"1234"] * 5)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            200,
            stream=stream,
            headers={"Content-Type": "image/png"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        with pytest.raises(image_notices.ImageParseError, match="15MB"):
            await image_notices.image_source_to_data_uri(
                "https://public.example/big.png",
                client=http_client,
            )
    # 超出上限后立即中止，不继续读取剩余分片
    assert seen == ["https://public.example/big.png"]
    assert stream.yielded == 3


@pytest.mark.asyncio
async def test_image_internal_client_disables_trust_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(image_notices, "_resolve_host_ips", fake_resolve)
    png = b"\x89PNG\r\n\x1a\nfake-image"
    created_kwargs: dict[str, Any] = {}
    original_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png, headers={"Content-Type": "image/png"})

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        created_kwargs.update(kwargs)
        return original_client(
            *args,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )

    monkeypatch.setattr(image_notices.httpx, "AsyncClient", factory)
    data_uri = await image_notices.image_source_to_data_uri(
        "https://public.example/ok.png"
    )
    assert created_kwargs.get("trust_env") is False
    assert data_uri.startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_image_remote_ssrf_blocks_private_and_redirect_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, _port: int) -> list[str]:
        mapping = {
            "public.example": ["93.184.216.34"],
            "internal.example": ["10.0.0.5"],
            "metadata.example": ["169.254.169.254"],
            "loop6.example": ["::1"],
            "mixed.example": ["93.184.216.34", "127.0.0.1"],
        }
        return mapping.get(host, [host])

    monkeypatch.setattr(image_notices, "_resolve_host_ips", fake_resolve)

    for url in (
        "file:///etc/passwd",
        "ftp://public.example/a.png",
        "http://localhost/a.png",
        "http://internal.example/a.png",
        "http://metadata.example/latest/meta-data",
        "http://loop6.example/a.png",
        "http://mixed.example/a.png",
        "http://127.0.0.1/a.png",
    ):
        with pytest.raises(image_notices.ImageParseError):
            await image_notices.image_source_to_data_uri(url)

    png = b"\x89PNG\r\n\x1a\nfake-image"
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if str(request.url) == "https://public.example/redirect.png":
            return httpx.Response(302, headers={"Location": "http://internal.example/secret.png"})
        return httpx.Response(200, content=png, headers={"Content-Type": "image/png"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        with pytest.raises(image_notices.ImageParseError, match="受限网络"):
            await image_notices.image_source_to_data_uri(
                "https://public.example/redirect.png",
                client=http_client,
            )
    assert seen == ["https://public.example/redirect.png"]


@pytest.mark.asyncio
async def test_parse_image_api_rejects_local_attachment_paths(
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    deepseek = _FakeDeepSeek()
    clients = SimpleNamespace(deepseek=deepseek, embedding=_DisabledEmbedding())
    async with db_factory() as session:
        notice = _snapshot(
            "本地图片通知",
            "https://www.zufe.edu.cn/info/local-image.htm",
            content=None,
            notice_type="calendar",
            attachment_links=["C:/secret/calendar.jpg"],
        )
        session.add(notice)
        await session.commit()
        notice_id = notice.id

    async with _api_client(db_factory, clients=clients) as client:
        response = await client.post(f"/api/v1/admin/notices/{notice_id}/parse-image")

    assert response.status_code == 502
    assert response.json()["code"] == "NOTICE_IMAGE_PARSE_FAILED"
    assert deepseek.calls == 0


def test_notice_attachment_schema_validates_only_write_model() -> None:
    for bad_url in (
        "/etc/passwd.jpg",
        "../secret.jpg",
        "C:\\secret.jpg",
        "file:///etc/passwd.jpg",
        "javascript:alert(1)",
        "/files/legacy file.pdf",
    ):
        with pytest.raises(ValidationError):
            NoticeAttachmentInput(url=bad_url)
        with pytest.raises(ValidationError):
            NoticeUpdateRequest(attachment_links=[bad_url])
        with pytest.raises(ValidationError):
            NoticeUpdateRequest(attachment_links=[{"name": "坏附件", "url": bad_url}])

    accepted = NoticeAttachmentInput(url="https://jwc.zufe.edu.cn/images/calendar.jpg")
    assert accepted.url.endswith("calendar.jpg")
    data_uri = NoticeAttachmentInput(url="data:image/png;base64,AAAA")
    assert data_uri.url.startswith("data:image/png;base64,")

    # 读模型必须放行历史通知里的相对路径与含空格地址，避免响应校验 500
    assert NoticeAttachment(url="/etc/passwd.jpg").url == "/etc/passwd.jpg"
    assert NoticeAttachment(url="legacy file.pdf").url == "legacy file.pdf"
    assert NoticeAttachment(name="旧附件", url="../old file.pdf").name == "旧附件"


@pytest.mark.asyncio
async def test_notice_list_returns_legacy_attachment_links_without_500(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    legacy_links = [
        {"name": "历史附件", "url": "/files/old file.pdf"},
        "../relative file.pdf",
    ]
    async with db_factory() as session:
        session.add(
            _snapshot(
                "含历史附件链接的通知",
                "https://www.zufe.edu.cn/info/legacy-attachments.htm",
                attachment_links=legacy_links,
            )
        )
        await session.commit()

    async with _api_client(db_factory) as client:
        response = await client.get(
            "/api/v1/notices",
            params={"semester_only": "false"},
        )

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["attachment_links"] == legacy_links


@pytest.mark.asyncio
async def test_change_password_returns_new_token_and_revokes_old(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    register = await client.post(
        "/api/v1/auth/register",
        json={"username": "stage3_jwt", "password": "SecurePass123"},
    )
    assert register.status_code == 201, register.text
    old_token = register.json()["access_token"]
    old_headers = {"Authorization": f"Bearer {old_token}"}

    changed = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "SecurePass123",
            "new_password": "NewSecurePass456",
        },
        headers=old_headers,
    )
    assert changed.status_code == 200, changed.text
    new_token = changed.json()["access_token"]
    assert new_token and new_token != old_token

    revoked = await client.get("/api/v1/auth/me", headers=old_headers)
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "TOKEN_REVOKED"

    current = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert current.status_code == 200

    async with session_factory() as session:
        user = await session.scalar(select(User).where(User.username == "stage3_jwt"))
        assert user is not None
        assert user.token_version == 2


@pytest.mark.asyncio
async def test_admin_reset_password_revokes_existing_token(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        admin = User(
            username="stage3_reset_admin",
            password_hash=hash_password("AdminPass123"),
            role="admin",
            student_type="本科生",
            is_active=True,
        )
        student = User(
            username="stage3_reset_student",
            password_hash=hash_password("StudentPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([admin, student])
        await session.commit()
        student_id = student.id

    student_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "stage3_reset_student", "password": "StudentPass123"},
    )
    student_token = student_login.json()["access_token"]
    admin_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "stage3_reset_admin", "password": "AdminPass123"},
    )
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}

    reset = await client.post(
        f"/api/v1/admin/users/{student_id}/reset-password",
        json={"new_password": "ResetPass789"},
        headers=admin_headers,
    )
    assert reset.status_code == 200, reset.text

    revoked = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert revoked.status_code == 401
    assert revoked.json()["code"] == "TOKEN_REVOKED"
    relogin = await client.post(
        "/api/v1/auth/login",
        json={"username": "stage3_reset_student", "password": "ResetPass789"},
    )
    assert relogin.status_code == 200


@pytest.mark.asyncio
async def test_register_rate_limit(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "auth_register_rate_limit_per_minute", 2)
    first = await client.post(
        "/api/v1/auth/register",
        json={"username": "rate_reg_1", "password": "SecurePass123"},
    )
    second = await client.post(
        "/api/v1/auth/register",
        json={"username": "rate_reg_2", "password": "SecurePass123"},
    )
    third = await client.post(
        "/api/v1/auth/register",
        json={"username": "rate_reg_3", "password": "SecurePass123"},
    )
    assert first.status_code == 201
    assert second.status_code == 201
    assert third.status_code == 429
    assert third.json()["code"] == "AUTH_RATE_LIMITED"


@pytest.mark.asyncio
async def test_login_rate_limit_by_account(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "auth_login_rate_limit_per_minute", 100)
    monkeypatch.setattr(settings, "auth_login_account_rate_limit_per_minute", 2)
    await client.post(
        "/api/v1/auth/register",
        json={"username": "rate_login_user", "password": "SecurePass123"},
    )
    first = await client.post(
        "/api/v1/auth/login",
        json={"username": "rate_login_user", "password": "WrongPass123"},
    )
    second = await client.post(
        "/api/v1/auth/login",
        json={"username": "rate_login_user", "password": "WrongPass123"},
    )
    third = await client.post(
        "/api/v1/auth/login",
        json={"username": "rate_login_user", "password": "WrongPass123"},
    )
    assert first.status_code == 401
    assert second.status_code == 401
    assert third.status_code == 429
    assert third.json()["code"] == "AUTH_RATE_LIMITED"


@pytest.mark.asyncio
async def test_login_rate_limit_by_ip(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "auth_login_rate_limit_per_minute", 2)
    monkeypatch.setattr(settings, "auth_login_account_rate_limit_per_minute", 100)
    responses = [
        await client.post(
            "/api/v1/auth/login",
            json={"username": f"rate_ip_user_{index}", "password": "WrongPass123"},
        )
        for index in range(3)
    ]
    assert [response.status_code for response in responses] == [401, 401, 429]
    assert responses[-1].json()["code"] == "AUTH_RATE_LIMITED"


@pytest.mark.asyncio
async def test_auth_rate_limiter_reclaims_expired_empty_buckets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import auth_rate_limit

    limiter = auth_rate_limit.AuthRateLimiter()
    now = [1000.0]
    monkeypatch.setattr(auth_rate_limit.time, "monotonic", lambda: now[0])

    await limiter.check("login", "ip-1")
    await limiter.check("login_account", "user-1")
    assert set(limiter._requests) == {
        ("login", "ip-1"),
        ("login_account", "user-1"),
    }

    now[0] += auth_rate_limit.WINDOW_SECONDS + 1
    await limiter.check("login", "ip-2")
    assert set(limiter._requests) == {("login", "ip-2")}

    now[0] += auth_rate_limit.WINDOW_SECONDS + 1
    await limiter.check("login", "ip-2")
    assert list(limiter._requests[("login", "ip-2")]) == [now[0]]


def _load_migration(name: str, filename: str) -> Any:
    repo_root = Path(__file__).resolve().parents[2]
    migration_path = repo_root / "backend" / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(name, migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_alembic_0010_dedupes_source_url_and_supports_downgrade_sqlite(
    tmp_path: Path,
) -> None:
    migration = _load_migration(
        "migration_0010_stage3",
        "0010_stage3_admin_sync_security.py",
    )
    db_file = tmp_path / "alembic_0010.db"
    sync_engine = create_engine(f"sqlite:///{db_file}")
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE notice_snapshots ("
                "id INTEGER PRIMARY KEY, source_url TEXT NOT NULL, "
                "content TEXT, content_hash VARCHAR(64), fetched_at DATETIME)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE notice_chunks ("
                "id INTEGER PRIMARY KEY, notice_id INTEGER NOT NULL, content TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE policy_documents ("
                "id INTEGER PRIMARY KEY, status VARCHAR(20) NOT NULL DEFAULT 'effective')"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE process_checklists ("
                "id INTEGER PRIMARY KEY, source_notice_ids JSON)"
            )
        )
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50))"))
        conn.execute(
            text(
                "INSERT INTO notice_snapshots "
                "(id, source_url, content, content_hash, fetched_at) VALUES "
                "(1, 'https://www.zufe.edu.cn/info/dup.htm', '旧正文', :hash1, "
                "'2026-01-01 00:00:00'), "
                "(2, 'https://www.zufe.edu.cn/info/dup.htm', '', :hash2, "
                "'2026-02-01 00:00:00')"
            ),
            {"hash1": "a" * 64, "hash2": "b" * 64},
        )
        conn.execute(
            text(
                "INSERT INTO notice_chunks (id, notice_id, content) "
                "VALUES (1, 1, '旧切片')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO process_checklists (id, source_notice_ids) "
                "VALUES (1, :ids)"
            ),
            {"ids": json.dumps([1, 99])},
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

    with sync_engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT id, content, content_hash FROM notice_snapshots ORDER BY id"
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].id == 2
        assert rows[0].content == "旧正文"
        assert rows[0].content_hash == "a" * 64
        chunk_owner = conn.execute(
            text("SELECT notice_id FROM notice_chunks WHERE id = 1")
        ).scalar()
        assert chunk_owner == 2
        checklist_ids = json.loads(
            conn.execute(
                text("SELECT source_notice_ids FROM process_checklists WHERE id = 1")
            ).scalar()
        )
        assert checklist_ids == [2, 99]
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO notice_snapshots "
                    "(id, source_url, content) VALUES "
                    "(3, 'https://www.zufe.edu.cn/info/dup.htm', '重复')"
                )
            )

    inspector = inspect(sync_engine)
    assert "is_expired_override" in {
        column["name"] for column in inspector.get_columns("notice_snapshots")
    }
    assert "status_override" in {
        column["name"] for column in inspector.get_columns("policy_documents")
    }
    assert "token_version" in {
        column["name"] for column in inspector.get_columns("users")
    }
    assert {
        "policy_relation_tombstones",
        "process_checklist_tombstones",
    } <= set(inspector.get_table_names())

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.downgrade()

    inspector_after = inspect(sync_engine)
    assert "is_expired_override" not in {
        column["name"] for column in inspector_after.get_columns("notice_snapshots")
    }
    assert "policy_relation_tombstones" not in set(inspector_after.get_table_names())
    sync_engine.dispose()


@pytest.mark.asyncio
async def test_cross_user_session_write_delete_and_task_write_delete_isolation(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.api.deps import get_qa_service
    from app.models.assistance import PersonalTask
    from app.models.qa import QaRecord, QaSession
    from app.services.qa.service import QAService

    async with db_factory() as session:
        student_a = User(
            username="iso_student_a",
            password_hash=hash_password("StudentPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        student_b = User(
            username="iso_student_b",
            password_hash=hash_password("StudentPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([student_a, student_b])
        await session.flush()

        qa_session_a = QaSession(user_id=student_a.id, title="A的会话")
        session.add(qa_session_a)
        await session.flush()
        session.add(
            QaRecord(session_id=qa_session_a.id, question="A的问题", answer="A的回答")
        )
        task_a = PersonalTask(
            user_id=student_a.id,
            process_name="A的办理事项",
            scenario="defer_exam",
            status="planned",
        )
        session.add(task_a)
        await session.commit()
        student_b_obj = student_b
        session_a_id = qa_session_a.id
        task_a_id = task_a.id

    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with db_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: student_b_obj
    app.dependency_overrides[get_qa_service] = lambda: QAService(
        deepseek=None, embedding=None, reranker=None
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        del_session = await client.delete(f"/api/v1/qa/sessions/{session_a_id}")
        assert del_session.status_code == 403
        assert del_session.json()["code"] == "SESSION_FORBIDDEN"

        stream_hijack = await client.post(
            "/api/v1/qa/stream",
            json={"question": "越权续问", "session_id": session_a_id},
        )
        assert stream_hijack.status_code == 403
        assert stream_hijack.json()["code"] == "SESSION_FORBIDDEN"

        ask_hijack = await client.post(
            "/api/v1/qa/ask",
            json={"question": "越权续问", "session_id": session_a_id},
        )
        assert ask_hijack.status_code == 403
        assert ask_hijack.json()["code"] == "SESSION_FORBIDDEN"

        patch_task = await client.patch(
            f"/api/v1/me/tasks/{task_a_id}",
            json={"status": "completed"},
        )
        assert patch_task.status_code == 404

        del_task = await client.delete(f"/api/v1/me/tasks/{task_a_id}")
        assert del_task.status_code == 404
    app.dependency_overrides.clear()

    async with db_factory() as session:
        still_session = await session.get(QaSession, session_a_id)
        assert still_session is not None
        still_task = await session.get(PersonalTask, task_a_id)
        assert still_task is not None
        assert still_task.status == "planned"


@pytest.mark.asyncio
async def test_newer_admin_endpoints_reject_anonymous_and_student(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        student = User(
            username="rbac_student",
            password_hash=hash_password("StudentPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        session.add(student)
        await session.commit()

    endpoints: list[tuple[str, str, dict[str, Any]]] = [
        ("get", "/api/v1/admin/users", {}),
        ("patch", "/api/v1/admin/users/1", {"json": {"is_active": False}}),
        (
            "post",
            "/api/v1/admin/users/1/reset-password",
            {"json": {"new_password": "ResetPass123"}},
        ),
        (
            "post",
            "/api/v1/admin/import/preview-url",
            {"json": {"url": "https://jwc.zufe.edu.cn/test.htm", "target": "notice"}},
        ),
        (
            "post",
            "/api/v1/admin/import/preview-file",
            {
                "files": {"file": ("draft.txt", "第一条 测试。", "text/plain")},
                "data": {"target": "policy"},
            },
        ),
        ("post", "/api/v1/admin/policies/rechunk", {"json": {}}),
        ("post", "/api/v1/admin/policies/1/convert-to-notice", {"json": {}}),
        (
            "post",
            "/api/v1/admin/notices",
            {
                "json": {
                    "title": "越权通知",
                    "source_portal": "jwc",
                    "notice_type": "notice",
                    "source_url": "https://jwc.zufe.edu.cn/unauth.htm",
                    "content": "正文",
                }
            },
        ),
        ("delete", "/api/v1/admin/notices/1", {}),
        ("post", "/api/v1/admin/notices/1/convert-to-policy", {"json": {}}),
        (
            "patch",
            "/api/v1/admin/notices/sync-sources",
            {"json": {"enabled_portals": ["jwc"]}},
        ),
        (
            "post",
            "/api/v1/admin/notices/auth-session",
            {"json": {"cookie_header": "JSESSIONID=x"}},
        ),
        (
            "post",
            "/api/v1/admin/notices/semester-rollover",
            {"json": {"dry_run": True}},
        ),
    ]

    clients = SimpleNamespace(embedding=_DisabledEmbedding(), deepseek=None)
    async with _api_client(db_factory, authenticate=False, clients=clients) as client:
        for method, path, kwargs in endpoints:
            anon_resp = await getattr(client, method)(path, **kwargs)
            assert anon_resp.status_code == 401, (method, path, anon_resp.text)

        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "rbac_student", "password": "StudentPass123"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        for method, path, kwargs in endpoints:
            stu_resp = await getattr(client, method)(path, headers=headers, **kwargs)
            assert stu_resp.status_code == 403, (method, path, stu_resp.text)
            assert stu_resp.json()["code"] == "ADMIN_REQUIRED", (method, path, stu_resp.text)


@pytest.mark.asyncio
async def test_search_keyword_sqli_payload_and_length_boundary(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        session.add(
            PolicyDocument(
                title="正常政策文档",
                source_portal="open",
                status="effective",
                content_hash="f" * 64,
            )
        )
        session.add(
            _snapshot(
                "正常时效通知",
                "https://jwc.zufe.edu.cn/info/normal-sqli-check.htm",
            )
        )
        await session.commit()

    sqli_policy = "' OR '1'='1'; DROP TABLE policy_documents;--"
    sqli_notice = "' OR '1'='1'; DROP TABLE notice_snapshots;--"
    async with _api_client(db_factory, authenticate=False) as client:
        p_sqli = await client.get("/api/v1/policies", params={"keyword": sqli_policy})
        assert p_sqli.status_code == 200
        assert p_sqli.json()["total"] == 0

        n_sqli = await client.get(
            "/api/v1/notices", params={"keyword": sqli_notice, "only_active": "false"}
        )
        assert n_sqli.status_code == 200
        assert n_sqli.json()["total"] == 0

        # 确认表未被破坏，正常查询仍返回 seeded 记录
        assert (await client.get("/api/v1/policies")).json()["total"] == 1
        assert (
            await client.get("/api/v1/notices", params={"only_active": "false"})
        ).json()["total"] == 1

        # 超长关键字触发 422 参数校验
        p_long = await client.get("/api/v1/policies", params={"keyword": "a" * 201})
        assert p_long.status_code == 422
        assert p_long.json()["code"] == "VALIDATION_ERROR"

        n_long = await client.get("/api/v1/notices", params={"keyword": "a" * 201})
        assert n_long.status_code == 422
        assert n_long.json()["code"] == "VALIDATION_ERROR"

        # 公开接口携带非法 Authorization 头仍返回 401
        bad_auth = await client.get(
            "/api/v1/policies", headers={"Authorization": "Basic invalid"}
        )
        assert bad_auth.status_code == 401
        assert bad_auth.json()["code"] == "INVALID_TOKEN"
