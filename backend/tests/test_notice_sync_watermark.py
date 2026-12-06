"""通知增量同步的认证水位线与起始日期回归测试。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.services.ingestion import notice_sync
from app.services.ingestion.notice_sync import (
    SHANGHAI_TZ,
    NoticeSyncError,
    NoticeSyncService,
)

Runner = Callable[[str, int | None, date | None], Awaitable[str]]
Calls = list[tuple[str, int | None, date | None]]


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


@pytest.fixture(autouse=True)
def _offline_sync_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())


def _make_service(
    tmp_path: Path,
    *,
    state: dict[str, object],
    calls: Calls,
    crawl_status: dict[str, object] | None = None,
) -> NoticeSyncService:
    """构造仅跑状态写入的同步服务：空变更 URL 会跳过入库与清单重放。"""

    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    status_path = tmp_path / "crawl_status.json"
    status_payload = {"changed_urls": [], **(crawl_status or {})}

    async def runner(
        mode: str,
        since_days: int | None,
        since_date: date | None,
    ) -> str:
        calls.append((mode, since_days, since_date))
        status_path.write_text(
            json.dumps(status_payload, ensure_ascii=False),
            encoding="utf-8",
        )
        return ""

    return NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=tmp_path / "notices_manifest.json",
        crawl_status_path=status_path,
        project_root=tmp_path,
    )


@pytest.mark.asyncio
async def test_expired_auth_keeps_auth_watermark(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        notice_sync,
        "resolve_auth_state_path",
        lambda: tmp_path / "missing_zufe_state.json",
    )
    today = datetime.now(SHANGHAI_TZ).date()
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={
            "last_success_date": "2026-12-01",
            "last_auth_success_date": "2026-11-25",
        },
        calls=calls,
        crawl_status={"auth_expired": True, "auth_message": "会话已过期"},
    )

    async with db_factory() as session:
        result = await service.run(session, mode="incremental", since_days=2)

    assert result.state.last_success_date == today.isoformat()
    assert result.state.last_auth_success_date == "2026-11-25"
    payload = json.loads(service.state_path.read_text(encoding="utf-8"))
    assert payload["last_success_date"] == today.isoformat()
    assert payload["last_auth_success_date"] == "2026-11-25"


@pytest.mark.asyncio
async def test_refreshed_session_backfills_from_auth_watermark(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_path = tmp_path / "zufe_state.json"
    auth_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(notice_sync, "resolve_auth_state_path", lambda: auth_path)
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={
            "last_success_date": "2026-12-05",
            "last_auth_success_date": "2026-12-01",
            "auth_expired": True,
        },
        calls=calls,
    )

    service.mark_auth_session_refreshed()

    async with db_factory() as session:
        result = await service.run(session, mode="incremental", since_days=2)

    # 会话恢复后从最后一次认证成功日的前一天补抓。
    assert calls == [("incremental", 2, date(2026, 11, 30))]
    assert result.state.auth_expired is False
    assert result.state.last_auth_success_date == datetime.now(SHANGHAI_TZ).date().isoformat()


@pytest.mark.asyncio
async def test_explicit_since_days_not_overridden_by_watermark(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        notice_sync,
        "resolve_auth_state_path",
        lambda: tmp_path / "missing_zufe_state.json",
    )
    today = datetime.now(SHANGHAI_TZ).date()
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={"last_success_date": today.isoformat()},
        calls=calls,
    )

    async with db_factory() as session:
        await service.run(session, mode="incremental", since_days=7)

    assert calls == [("incremental", 7, today - timedelta(days=7))]


@pytest.mark.asyncio
async def test_explicit_since_date_takes_priority(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        notice_sync,
        "resolve_auth_state_path",
        lambda: tmp_path / "missing_zufe_state.json",
    )
    today = datetime.now(SHANGHAI_TZ).date()
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={
            "last_success_date": today.isoformat(),
            "last_auth_success_date": today.isoformat(),
        },
        calls=calls,
    )

    async with db_factory() as session:
        await service.run(
            session,
            mode="incremental",
            since_days=7,
            since_date=date(2026, 11, 20),
        )

    assert calls == [("incremental", 7, date(2026, 11, 20))]


@pytest.mark.asyncio
async def test_expired_session_without_auth_watermark_falls_back_seven_days(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_path = tmp_path / "zufe_state.json"
    auth_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(notice_sync, "resolve_auth_state_path", lambda: auth_path)
    today = datetime.now(SHANGHAI_TZ).date()
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={"last_success_date": today.isoformat(), "auth_expired": True},
        calls=calls,
    )

    async with db_factory() as session:
        await service.run(session, mode="incremental", since_days=2)

    # 回退 7 天作为水位线，再保留 1 天缓冲。
    assert calls == [("incremental", 2, today - timedelta(days=8))]


@pytest.mark.asyncio
async def test_refreshed_legacy_state_without_auth_watermark_falls_back_seven_days(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_path = tmp_path / "zufe_state.json"
    auth_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(notice_sync, "resolve_auth_state_path", lambda: auth_path)
    today = datetime.now(SHANGHAI_TZ).date()
    calls: Calls = []
    service = _make_service(
        tmp_path,
        state={
            "last_success_date": today.isoformat(),
            "last_auth_success_date": None,
            "auth_expired": True,
        },
        calls=calls,
    )

    # 管理端手动更新会话会先清掉 auth_expired，但旧状态文件仍缺认证水位线。
    service.mark_auth_session_refreshed()

    async with db_factory() as session:
        result = await service.run(session, mode="incremental", since_days=None)

    # 缺少认证水位线时仍回退 7 天，再保留 1 天缓冲；成功后补记认证水位线。
    assert calls == [("incremental", None, today - timedelta(days=8))]
    assert result.state.auth_expired is False
    assert result.state.last_auth_success_date == today.isoformat()


@pytest.mark.asyncio
async def test_failed_sync_keeps_auth_watermark(
    db_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        notice_sync,
        "resolve_auth_state_path",
        lambda: tmp_path / "missing_zufe_state.json",
    )
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps(
            {
                "last_success_date": "2026-12-01",
                "last_auth_success_date": "2026-11-25",
            }
        ),
        encoding="utf-8",
    )

    async def failing_runner(
        _mode: str,
        _since_days: int | None,
        _since_date: date | None,
    ) -> str:
        raise RuntimeError("网络中断")

    service = NoticeSyncService(
        runner=failing_runner,
        state_path=state_path,
        manifest_path=tmp_path / "notices_manifest.json",
        crawl_status_path=tmp_path / "crawl_status.json",
        project_root=tmp_path,
    )

    async with db_factory() as session:
        with pytest.raises(NoticeSyncError):
            await service.run(session, mode="incremental", since_days=2)

    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["last_success_date"] == "2026-12-01"
    assert payload["last_auth_success_date"] == "2026-11-25"


def test_legacy_state_without_auth_watermark_reads_as_none(tmp_path: Path) -> None:
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps({"last_success_date": "2026-12-03", "added_count": 2}),
        encoding="utf-8",
    )
    service = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "notices_manifest.json",
        crawl_status_path=tmp_path / "crawl_status.json",
        project_root=tmp_path,
    )

    state = service.read_state()

    assert state.last_success_date == "2026-12-03"
    assert state.last_auth_success_date is None
