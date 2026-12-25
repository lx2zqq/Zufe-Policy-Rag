"""置顶显示与长期保留解耦、已过期筛选及迁移回填测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.services.admin import notice_lifecycle as lifecycle_module
from app.services.admin.notice_lifecycle import (
    execute_semester_rollover,
    preview_semester_rollover,
)
from app.services.ingestion.ingestor import ingest_corpus, is_notice_expired
from app.services.ingestion.manifest_io import read_manifest, write_manifest_json

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_FILENAME = "0013_notice_keep_forever.py"


@pytest.fixture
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


def _snapshot(
    title: str,
    *,
    publish_date: date,
    is_expired: bool = False,
    is_pinned: bool = False,
    keep_forever: bool = False,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="jwc",
        notice_type="notice",
        source_url=f"https://jwc.zufe.edu.cn/info/keep-forever-{title}.htm",
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 4, tzinfo=UTC),
        content=f"{title}正文。",
        attachment_links=[],
        is_expired=is_expired,
        is_pinned=is_pinned,
        keep_forever=keep_forever,
    )


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_keep_forever_does_not_pin_and_expired_only_returns_expired(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        current = _snapshot("本学期通知", publish_date=date(2026, 10, 1))
        current_older = _snapshot("本学期较早通知", publish_date=date(2026, 9, 10))
        keep_only = _snapshot(
            "只长期保留的旧通知",
            publish_date=date(2025, 3, 1),
            keep_forever=True,
        )
        pinned = _snapshot(
            "置顶旧通知",
            publish_date=date(2025, 4, 1),
            is_pinned=True,
            is_expired=True,
        )
        pinned_active = _snapshot(
            "本学期置顶通知",
            publish_date=date(2026, 9, 12),
            is_pinned=True,
        )
        expired_recent = _snapshot(
            "近期已过期通知",
            publish_date=date(2026, 10, 2),
            is_expired=True,
        )
        expired_old = _snapshot(
            "往期已过期通知",
            publish_date=date(2025, 1, 1),
            is_expired=True,
        )
        session.add_all(
            [
                current,
                current_older,
                keep_only,
                pinned,
                pinned_active,
                expired_recent,
                expired_old,
            ]
        )
        await session.commit()
        ids = {
            "current": current.id,
            "current_older": current_older.id,
            "keep_only": keep_only.id,
            "pinned": pinned.id,
            "pinned_active": pinned_active.id,
            "expired_recent": expired_recent.id,
            "expired_old": expired_old.id,
        }

    async with _api_client(full_db) as client:
        semester = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 20,
                "only_active": True,
                "semester_only": True,
            },
        )
        assert semester.status_code == 200
        body = semester.json()
        # 长期保留但未置顶的旧通知在活跃视图可见且不抢占置顶；已归档置顶通知不会绕过过滤。
        assert [item["id"] for item in body["items"]] == [
            ids["pinned_active"],
            ids["current"],
            ids["current_older"],
            ids["keep_only"],
        ]
        keep_item = next(item for item in body["items"] if item["id"] == ids["keep_only"])
        assert keep_item["is_pinned"] is False
        assert keep_item["keep_forever"] is True
        assert keep_item["is_expired"] is False
        assert body["items"][0]["is_pinned"] is True
        assert ids["pinned"] not in [item["id"] for item in body["items"]]
        assert body["semester_start_date"] == "2026-09-01"
        assert body["current_academic_year"] == "2026-2027"

        expired = await client.get(
            "/api/v1/notices",
            params={
                "page": 1,
                "page_size": 20,
                "only_active": True,
                "semester_only": True,
                "expired_only": True,
            },
        )
        assert expired.status_code == 200
        expired_body = expired.json()
        # expired_only 忽略仅看有效与兼容参数，仅返回已归档通知；归档置顶仍排在归档列表最前。
        assert expired_body["total"] == 3
        assert [item["id"] for item in expired_body["items"]] == [
            ids["pinned"],
            ids["expired_recent"],
            ids["expired_old"],
        ]
        assert all(item["is_expired"] is True for item in expired_body["items"])
        assert expired_body["semester_start_date"] is None
        assert expired_body["current_academic_year"] is None


class _FakeBM25:
    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        return None

    def health(self) -> dict[str, Any]:
        return {"status": "ready", "notices": 0}


@pytest.mark.asyncio
async def test_keep_forever_skips_rollover_while_pin_only_is_cleaned(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle_module, "bm25_index", _FakeBM25())
    async with full_db() as session:
        old = _snapshot("仅置顶旧通知", publish_date=date(2025, 1, 1), is_pinned=True)
        kept = _snapshot(
            "仅长期保留旧通知",
            publish_date=date(2025, 1, 2),
            keep_forever=True,
        )
        session.add_all([old, kept])
        await session.commit()
        old_id, kept_id = old.id, kept.id

    async with full_db() as session:
        preview = await preview_semester_rollover(
            session,
            current_semester_start=date(2026, 9, 1),
            archive_before=None,
        )
        # 未指定删除边界时默认仅归档，不物理删除往学年通知。
        assert preview.archive_count == 1
        assert preview.archived_titles == ["仅置顶旧通知"]
        assert preview.delete_count == 0
        assert preview.deleted_titles == []
        assert preview.skipped_pinned_count == 1
        assert preview.pinned_titles == ["仅长期保留旧通知"]

        safe_stats = await execute_semester_rollover(
            session,
            current_semester_start=date(2026, 9, 1),
            archive_before=None,
        )
        assert safe_stats.archive_count == 1
        assert safe_stats.delete_count == 0
        archived_notice = await session.get(
            NoticeSnapshot,
            old_id,
            populate_existing=True,
        )
        assert archived_notice is not None
        assert archived_notice.is_expired is True
        assert archived_notice.is_pinned is False

        delete_preview = await preview_semester_rollover(
            session,
            current_semester_start=date(2026, 9, 1),
            archive_before=None,
            delete_past=True,
        )
        assert delete_preview.deleted_titles == ["仅置顶旧通知"]

        stats = await execute_semester_rollover(
            session,
            current_semester_start=date(2026, 9, 1),
            archive_before=None,
            delete_past=True,
        )
        assert stats.delete_count == 1
        assert (
            await session.get(NoticeSnapshot, old_id, populate_existing=True)
            is None
        )
        kept_notice = await session.get(
            NoticeSnapshot,
            kept_id,
            populate_existing=True,
        )
        assert kept_notice is not None
        assert kept_notice.is_expired is False
        assert kept_notice.keep_forever is True
        assert kept_notice.is_pinned is False


def test_notice_expiry_and_manifest_keep_forever_flags(tmp_path: Path) -> None:
    today = date(2026, 12, 2)
    assert (
        is_notice_expired(
            "notice",
            publish_date="2020-01-01",
            today=today,
            keep_forever=True,
        )
        is False
    )
    # 仅置顶不再阻止自动过期，避免与长期保留语义混淆。
    assert is_notice_expired("notice", publish_date="2020-01-01", today=today) is True

    manifest = tmp_path / "notices_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "source_url": "https://jwc.zufe.edu.cn/info/a.htm",
                        "keep_forever": "true",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    items = read_manifest(manifest)
    assert items[0]["keep_forever"] is True


@pytest.mark.asyncio
async def test_ingestion_passes_keep_forever_separately_from_is_pinned(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "notices_manifest.json"

    def _item(title: str, key: str, **flags: Any) -> dict[str, Any]:
        return {
            "title": title,
            "source_portal": "jwc",
            "notice_type": "notice",
            "source_url": f"https://jwc.zufe.edu.cn/info/{key}.htm",
            "publish_date": "2020-01-01",
            "fetched_at": "2026-12-04T08:00:00+00:00",
            "content": f"{title}正文。",
            "attachment_links": [],
            "is_expired": False,
            **flags,
        }

    write_manifest_json(
        manifest,
        [
            _item("只置顶通知", "pin-only", is_pinned=True, keep_forever=False),
            _item("只长期保留通知", "keep-only", is_pinned=False, keep_forever=True),
            _item("普通旧通知", "plain"),
            # 缺少 keep_forever 的旧清单不再将 is_pinned 隐式推导为 keep_forever。
            _item("旧版置顶通知", "legacy-pin", is_pinned=True),
        ],
    )

    async with full_db() as session:
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()
        rows = {
            notice.title: notice
            for notice in await session.scalars(select(NoticeSnapshot))
        }

    assert rows["只置顶通知"].is_pinned is True
    assert rows["只置顶通知"].keep_forever is False
    assert rows["只置顶通知"].is_expired is True
    assert rows["只长期保留通知"].is_pinned is False
    assert rows["只长期保留通知"].keep_forever is True
    assert rows["只长期保留通知"].is_expired is False
    assert rows["普通旧通知"].is_expired is True
    assert rows["旧版置顶通知"].is_pinned is True
    assert rows["旧版置顶通知"].keep_forever is False
    assert rows["旧版置顶通知"].is_expired is True


def _load_migration() -> ModuleType:
    path = BACKEND_ROOT / "alembic" / "versions" / MIGRATION_FILENAME
    spec = importlib.util.spec_from_file_location("migration_0013_keep_forever", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载迁移文件：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_alembic_0013_adds_and_backfills_keep_forever_sqlite(tmp_path: Path) -> None:
    migration = _load_migration()
    assert len(migration.revision) <= 32
    assert migration.down_revision == "0012_rule_id_nullable"

    sync_engine = create_engine(f"sqlite:///{tmp_path / 'alembic_0013.db'}")
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE notice_snapshots ("
                "id INTEGER PRIMARY KEY, "
                "is_pinned BOOLEAN NOT NULL DEFAULT 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO notice_snapshots (id, is_pinned) VALUES (1, 1), (2, 0)"
            )
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

    columns = {column["name"] for column in inspect(sync_engine).get_columns("notice_snapshots")}
    assert "keep_forever" in columns
    with sync_engine.begin() as conn:
        rows = conn.execute(
            text("SELECT id, keep_forever FROM notice_snapshots ORDER BY id")
        ).all()
        assert [(row[0], bool(row[1])) for row in rows] == [(1, True), (2, False)]
        conn.execute(
            text("UPDATE notice_snapshots SET keep_forever = 1 WHERE id = 2")
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.downgrade()

    columns_after = {
        column["name"] for column in inspect(sync_engine).get_columns("notice_snapshots")
    }
    assert "keep_forever" not in columns_after
    with sync_engine.begin() as conn:
        pinned_rows = conn.execute(
            text("SELECT is_pinned FROM notice_snapshots ORDER BY id")
        ).all()
        assert [bool(row[0]) for row in pinned_rows] == [True, True]
    sync_engine.dispose()
