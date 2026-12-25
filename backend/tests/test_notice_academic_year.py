"""学年归属解析、跨学年归档、置顶/长期保留解耦及 Alembic 0014 迁移测试。"""

from __future__ import annotations

import importlib.util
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
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.models.user import User
from app.services.admin import notice_lifecycle as lifecycle_module
from app.services.admin.notice_lifecycle import (
    NoticeLifecycleError,
    execute_semester_rollover,
    preview_semester_rollover,
)
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.notice_academic_year import (
    academic_year_for_date,
    academic_year_start_date,
    current_academic_year,
    extract_explicit_academic_year,
    is_notice_expired_by_academic_year,
    resolve_notice_academic_year,
)
from app.services.retrieval.bm25_index import BM25Index
from app.services.retrieval.hybrid_retriever import HybridRetriever

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_0014 = "0014_notice_academic_year.py"


class _FakeBM25:
    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        return None

    def health(self) -> dict[str, Any]:
        return {"status": "ready", "notices": 0}


def _admin_user() -> User:
    return User(
        id=1,
        username="ay-admin",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
        is_active=True,
        token_version=1,
    )


@pytest.fixture
async def ay_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
    as_admin: bool = False,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    if as_admin:
        app.dependency_overrides[get_current_user] = _admin_user
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


def _notice(
    title: str,
    *,
    key: str,
    notice_type: str = "notice",
    publish_date: date | None = date(2026, 10, 1),
    content: str | None = None,
    academic_year: str | None = None,
    is_expired: bool = False,
    is_pinned: bool = False,
    keep_forever: bool = False,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="jwc",
        notice_type=notice_type,
        source_url=f"https://jwc.zufe.edu.cn/info/ay-{key}.htm",
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 25, tzinfo=UTC),
        content=content or f"{title}正文。",
        attachment_links=[],
        academic_year=academic_year,
        is_expired=is_expired,
        is_pinned=is_pinned,
        keep_forever=keep_forever,
    )


def test_academic_year_parsing_and_summer_rollover_cases() -> None:
    # 各种显式学年表达式
    assert extract_explicit_academic_year("关于2026-2027学年第一学期选课的通知") == "2026-2027"
    assert extract_explicit_academic_year("2026—2027学年度教学工作安排") == "2026-2027"
    assert extract_explicit_academic_year("2026-2027（1）学期尔雅课程开课通知") == "2026-2027"
    assert extract_explicit_academic_year("关于落实2026-2027-2学期教学任务的通知") == "2026-2027"
    assert extract_explicit_academic_year("2026年秋季学期开学返校通知") == "2026-2027"
    assert extract_explicit_academic_year("2027年春季学期选课通知") == "2026-2027"
    # 仅校历允许匹配裸学年区间
    assert extract_explicit_academic_year("2026-2027", allow_bare_range=False) is None
    assert extract_explicit_academic_year("2026-2027 校历", allow_bare_range=True) == "2026-2027"
    # 不把年级、届别、单年份、单独 "2027学年" 误识别为学年区间
    assert extract_explicit_academic_year("2025级本科生大类分流实施方案") is None
    assert extract_explicit_academic_year("2027届本科生毕业论文工作安排") is None
    assert extract_explicit_academic_year("关于购买2027学年优惠火车票的通知") is None
    assert extract_explicit_academic_year("关于2026年元旦放假安排的通知") is None
    # 书名号内旧政策与文号不干扰正文提取
    assert (
        resolve_notice_academic_year(
            title="学生申诉工作提示",
            content="根据《2022-2023学年学生管理规定》（浙财大〔2023〕10号）办理。",
            publish_date=date(2026, 10, 1),
        )
        == "2026-2027"
    )
    # 正文开头引用更早学年截图不把新通知拉回旧学年
    assert (
        resolve_notice_academic_year(
            title="浙江财经大学学生延长学制申请表",
            content="截图示例：2022-2023学年第二学期",
            publish_date=date(2024, 3, 15),
        )
        == "2023-2024"
    )
    # 暑期提前发布的新学年通知归入新学年，9月1日后不被误归档
    summer_new_ay = resolve_notice_academic_year(
        title="关于2026-2027学年第一学期新生选课与开学报到的通知",
        publish_date=date(2026, 8, 10),
    )
    assert summer_new_ay == "2026-2027"
    assert (
        is_notice_expired_by_academic_year(
            "notice",
            title="关于2026-2027学年第一学期新生选课与开学报到的通知",
            publish_date=date(2026, 8, 10),
            today=date(2026, 9, 1),
        )
        is False
    )
    # 暑期发布的上一学年或无显式学年通知在9月1日后正确归档
    assert (
        is_notice_expired_by_academic_year(
            "notice",
            title="关于暑期留校安全管理的通知",
            publish_date=date(2026, 7, 15),
            today=date(2026, 9, 1),
        )
        is True
    )
    assert academic_year_for_date(date(2026, 8, 31)) == "2025-2026"
    assert academic_year_for_date(date(2026, 9, 1)) == "2026-2027"
    assert academic_year_start_date("2026-2027") == date(2026, 9, 1)
    assert current_academic_year(date(2026, 12, 25)) == "2026-2027"


@pytest.mark.asyncio
async def test_rollover_respects_summer_new_year_keep_forever_and_unpins_archived(
    ay_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lifecycle_module, "bm25_index", _FakeBM25())
    async with ay_db() as session:
        summer_new = _notice(
            "关于2026-2027学年新生报到及选课的通知",
            key="summer-new",
            publish_date=date(2026, 7, 20),
            academic_year="2026-2027",
        )
        summer_old = _notice(
            "关于暑期放假值班的通知",
            key="summer-old",
            publish_date=date(2026, 7, 20),
            academic_year="2025-2026",
            is_pinned=True,  # 置顶不豁免归档，归档后自动解除置顶
        )
        keep_old = _notice(
            "长期保留办理途径",
            key="keep-old",
            publish_date=date(2023, 8, 7),
            academic_year="2022-2023",
            keep_forever=True,
        )
        old_calendar = _notice(
            "浙江财经大学2025-2026学年校历",
            key="old-cal",
            notice_type="calendar",
            publish_date=date(2025, 4, 20),
            academic_year="2025-2026",
        )
        new_calendar = _notice(
            "浙江财经大学2026-2027学年校历",
            key="new-cal",
            notice_type="calendar",
            publish_date=date(2026, 4, 24),
            academic_year="2026-2027",
        )
        session.add_all([summer_new, summer_old, keep_old, old_calendar, new_calendar])
        await session.commit()
        ids = {
            "summer_new": summer_new.id,
            "summer_old": summer_old.id,
            "keep_old": keep_old.id,
            "old_cal": old_calendar.id,
            "new_cal": new_calendar.id,
        }

    async with ay_db() as session:
        with pytest.raises(NoticeLifecycleError):
            await preview_semester_rollover(session, academic_year="invalid")
        with pytest.raises(NoticeLifecycleError):
            await preview_semester_rollover(
                session,
                academic_year="2026-2027",
                archive_only=True,
                delete_past=True,
            )

        preview = await preview_semester_rollover(
            session,
            academic_year="2026-2027",
            archive_only=True,
        )
        assert preview.target_academic_year == "2026-2027"
        assert preview.delete_count == 0
        assert preview.skipped_pinned_count == 1
        assert set(preview.archived_titles) == {
            "关于暑期放假值班的通知",
            "浙江财经大学2025-2026学年校历",
        }

        stats = await execute_semester_rollover(
            session,
            academic_year="2026-2027",
            archive_only=True,
        )
        assert stats.archive_count == 2
        assert stats.delete_count == 0

    async with ay_db() as session:
        assert (await session.get(NoticeSnapshot, ids["summer_new"])).is_expired is False
        assert (await session.get(NoticeSnapshot, ids["summer_old"])).is_expired is True
        assert (await session.get(NoticeSnapshot, ids["summer_old"])).is_pinned is False
        assert (await session.get(NoticeSnapshot, ids["keep_old"])).is_expired is False
        assert (await session.get(NoticeSnapshot, ids["old_cal"])).is_expired is True
        assert (await session.get(NoticeSnapshot, ids["new_cal"])).is_expired is False


@pytest.mark.asyncio
async def test_api_bm25_and_vector_filter_parity_and_flag_conflicts(
    ay_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_module, "bm25_index", _FakeBM25())
    async with ay_db() as session:
        n_active = _notice(
            "统一口径测试活跃通知",
            key="p-active",
            publish_date=date(2026, 10, 1),
            academic_year="2026-2027",
            is_expired=False,
        )
        n_keep = _notice(
            "统一口径测试长期保留通知",
            key="p-keep",
            publish_date=date(2023, 5, 1),
            academic_year="2022-2023",
            is_expired=True,
            keep_forever=True,
        )
        n_arch_pin = _notice(
            "统一口径测试置顶归档通知",
            key="p-arch-pin",
            publish_date=date(2025, 5, 1),
            academic_year="2024-2025",
            is_expired=True,
            is_pinned=True,
            keep_forever=False,
        )
        # 补充无关背景文档，避免 BM25Okapi 小语料下全命中词 IDF 为负。
        noise = [
            _notice(
                f"校园宿舍用电检查{idx}",
                key=f"p-noise-{idx}",
                publish_date=date(2026, 10, idx + 1),
                academic_year="2026-2027",
                content=f"请各寝室做好防火安全自查 {idx}。",
            )
            for idx in range(1, 5)
        ]
        session.add_all([n_active, n_keep, n_arch_pin, *noise])
        await session.flush()
        for n in (n_active, n_keep, n_arch_pin, *noise):
            await replace_notice_chunks(session, n)
        await session.commit()
        ids = {
            "active": n_active.id,
            "keep": n_keep.id,
            "arch_pin": n_arch_pin.id,
        }

        index = BM25Index()
        await index.rebuild_from_db(session)
        bm25_active = {
            h.entry.notice_id
            for h in index.search_notices("统一口径测试", include_expired=False)
        }
        bm25_archived = {
            h.entry.notice_id
            for h in index.search_notices("统一口径测试", only_expired=True)
        }
        assert bm25_active == {ids["active"], ids["keep"]}
        assert bm25_archived == {ids["arch_pin"]}

    class RecordingSession:
        def __init__(self) -> None:
            self.sql: list[str] = []

        async def execute(self, stmt: Any) -> Any:
            self.sql.append(str(stmt).lower())

            class _Empty:
                def all(self) -> list[Any]:
                    return []

            return _Empty()

    rec = RecordingSession()
    retriever = HybridRetriever(rec, embedding_client=None, reranker=None, deepseek=None)  # type: ignore[arg-type]
    await retriever._vector_notice_candidates([0.1, 0.2], limit=5, include_expired=False)  # noqa: SLF001
    await retriever._vector_notice_candidates([0.1, 0.2], limit=5, only_expired=True)  # noqa: SLF001
    where_active = rec.sql[0].split("where ", 1)[1]
    where_archived = rec.sql[1].split("where ", 1)[1]
    assert "keep_forever is true" in where_active
    assert "is_pinned" not in where_active
    assert "keep_forever is false" in where_archived
    assert "is_pinned" not in where_archived

    async with _client(ay_db, as_admin=True) as client:
        active_resp = await client.get("/api/v1/notices", params={"only_active": True})
        archived_resp = await client.get("/api/v1/notices", params={"expired_only": True})
        all_resp = await client.get("/api/v1/notices", params={"only_active": False})
        noise_ids = {n.id for n in noise}
        assert {x["id"] for x in active_resp.json()["items"]} == bm25_active | noise_ids
        assert {x["id"] for x in archived_resp.json()["items"]} == bm25_archived
        assert all_resp.json()["total"] == 3 + len(noise)

        # create/patch 同时传 keep_forever=True 与 is_expired=True 返回 422
        conflict_create = await client.post(
            "/api/v1/admin/notices",
            json={
                "title": "冲突标记通知",
                "source_url": "https://jwc.zufe.edu.cn/info/conflict.htm",
                "keep_forever": True,
                "is_expired": True,
            },
        )
        assert conflict_create.status_code == 422
        assert conflict_create.json()["code"] == "CONFLICTING_NOTICE_FLAGS"

        conflict_pin_create = await client.post(
            "/api/v1/admin/notices",
            json={
                "title": "冲突置顶归档通知",
                "source_url": "https://jwc.zufe.edu.cn/info/conflict-pin.htm",
                "is_expired": True,
                "is_pinned": True,
            },
        )
        assert conflict_pin_create.status_code == 422
        assert conflict_pin_create.json()["code"] == "CONFLICTING_NOTICE_FLAGS"

        conflict_patch = await client.patch(
            f"/api/v1/admin/notices/{ids['active']}",
            json={"keep_forever": True, "is_expired": True},
        )
        assert conflict_patch.status_code == 422
        assert conflict_patch.json()["code"] == "CONFLICTING_NOTICE_FLAGS"

        conflict_pin_patch = await client.patch(
            f"/api/v1/admin/notices/{ids['active']}",
            json={"is_expired": True, "is_pinned": True},
        )
        assert conflict_pin_patch.status_code == 422
        assert conflict_pin_patch.json()["code"] == "CONFLICTING_NOTICE_FLAGS"

        # 归档长期保留通知时自动关闭 keep_forever，且修改 is_pinned 不影响 keep_forever
        archived_keep = await client.patch(
            f"/api/v1/admin/notices/{ids['keep']}",
            json={"is_expired": True},
        )
        assert archived_keep.status_code == 200
        assert archived_keep.json()["notice"]["is_expired"] is True
        assert archived_keep.json()["notice"]["keep_forever"] is False
        assert archived_keep.json()["notice"]["is_pinned"] is False

        pinned_only = await client.patch(
            f"/api/v1/admin/notices/{ids['active']}",
            json={"is_pinned": True},
        )
        assert pinned_only.status_code == 200
        assert pinned_only.json()["notice"]["is_pinned"] is True
        assert pinned_only.json()["notice"]["keep_forever"] is False

        # 将置顶通知标记归档且未显式传 is_pinned 时自动解除置顶
        archived_pinned = await client.patch(
            f"/api/v1/admin/notices/{ids['active']}",
            json={"is_expired": True},
        )
        assert archived_pinned.status_code == 200
        assert archived_pinned.json()["notice"]["is_expired"] is True
        assert archived_pinned.json()["notice"]["is_pinned"] is False


def _load_migration_0014() -> ModuleType:
    path = BACKEND_ROOT / "alembic" / "versions" / MIGRATION_0014
    spec = importlib.util.spec_from_file_location("migration_0014_ay", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载迁移文件：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_alembic_0014_adds_and_backfills_academic_year_sqlite(tmp_path: Path) -> None:
    migration = _load_migration_0014()
    assert len(migration.revision) <= 32
    assert migration.down_revision == "0013_notice_keep_forever"

    sync_engine = create_engine(f"sqlite:///{tmp_path / 'alembic_0014.db'}")
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE notice_snapshots ("
                "id INTEGER PRIMARY KEY, "
                "title VARCHAR(500) NOT NULL, "
                "content TEXT, "
                "publish_date DATE, "
                "notice_type VARCHAR(20) NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO notice_snapshots (id, title, content, publish_date, notice_type) VALUES "
                "(1, '关于2026-2027学年第一学期选课通知', '选课安排', '2026-08-20', 'notice'), "
                "(2, '浙江财经大学2025-2026学年校历', '校历', '2025-04-20', 'calendar'), "
                "(3, '普通通知', '正文', '2025-12-31', 'notice')"
            )
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

    columns = {c["name"] for c in inspect(sync_engine).get_columns("notice_snapshots")}
    assert "academic_year" in columns
    with sync_engine.begin() as conn:
        rows = conn.execute(
            text("SELECT id, academic_year FROM notice_snapshots ORDER BY id")
        ).all()
        assert rows == [(1, "2026-2027"), (2, "2025-2026"), (3, "2025-2026")]

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.downgrade()

    columns_after = {c["name"] for c in inspect(sync_engine).get_columns("notice_snapshots")}
    assert "academic_year" not in columns_after
    sync_engine.dispose()
