"""Phase 10.2：学期截断、增量同步、认证降级与管理端同步接口。"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_notice_sync_service
from app.core.database import get_db
from app.main import create_app
from app.models import Base, NoticeSnapshot, User
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.notice_sync import (
    NoticeSyncResult,
    NoticeSyncService,
    NoticeSyncState,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _crawl_common import (  # noqa: E402
    CrawlAuthExpired,
    CrawlError,
    FetchResult,
    ListingSeed,
    PoliteFetcher,
)


@lru_cache(maxsize=1)
def _crawl_module() -> ModuleType:
    module_path = SCRIPTS_DIR / "crawl_notices.py"
    spec = importlib.util.spec_from_file_location("phase102_crawl_notices", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 crawl_notices.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeFetcher:
    """按 URL 返回预置页面或抛出预置异常。"""

    has_auth_session = True

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        self.requested.append(url)
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise CrawlError(f"未预置页面：{url}")
        return FetchResult(
            url=url,
            final_url=url,
            status_code=200,
            content_type="text/html; charset=utf-8",
            content=str(page).encode("utf-8"),
            fetched_at=datetime.now(UTC),
        )


def _list_page(
    entries: list[tuple[str, str, str | None]],
    *,
    next_url: str | None = None,
) -> str:
    anchors = []
    for title, url, published in entries:
        label = f"{title} {published}" if published else title
        anchors.append(f'<a href="{url}">{label}</a>')
    if next_url:
        anchors.append(f'<a href="{next_url}">下一页</a>')
    return "<html><body>" + "".join(anchors) + "</body></html>"


def _seed(notice_type: str = "notice") -> ListingSeed:
    return ListingSeed(
        "jwc",
        "测试栏目",
        "https://jwc.zufe.edu.cn/tzgg/list1.htm",
        notice_type=notice_type,
        max_pages=5,
    )


def test_semester_cutoff_stops_old_pagination() -> None:
    crawl = _crawl_module()
    page1 = "https://jwc.zufe.edu.cn/tzgg/list1.htm"
    page2 = "https://jwc.zufe.edu.cn/tzgg/list2.htm"
    page3 = "https://jwc.zufe.edu.cn/tzgg/list3.htm"
    recent = "https://jwc.zufe.edu.cn/info/recent.htm"
    old = "https://jwc.zufe.edu.cn/info/old.htm"
    fetcher = FakeFetcher(
        {
            page1: _list_page(
                [
                    ("关于2026-2027学年第一学期选课安排的通知", recent, "2026-10-15"),
                    ("关于补考安排的通知", old, "2025-03-01"),
                ],
                next_url=page2,
            ),
            page2: _list_page(
                [
                    ("关于2024年考试安排的通知", old, "2024-06-01"),
                ],
                next_url=page3,
            ),
        }
    )

    candidates = crawl._collect_candidates(
        _seed(),
        fetcher,
        logging.getLogger("phase102"),
        cutoff_date=date(2026, 9, 1),
    )

    assert fetcher.requested == [page1, page2]
    assert [item.title for item in candidates.values()] == [
        "关于2026-2027学年第一学期选课安排的通知"
    ]


def test_seed_builder_covers_internal_notices_and_optional_xsgl() -> None:
    crawl = _crawl_module()
    fetcher = FakeFetcher(
        {
            crawl.XSGL_HOME: "<html><body>学生处</body></html>",
        }
    )
    default_seeds = crawl._build_seeds(
        "full",
        fetcher,
        logging.getLogger("phase102"),
        portals=["jwc"],
    )
    default_portals = {seed.portal for seed in default_seeds}
    assert default_portals == {"jwc"}
    assert any(seed.requires_auth for seed in default_seeds)
    assert fetcher.requested == []

    xsgl_seeds = crawl._build_seeds(
        "full",
        fetcher,
        logging.getLogger("phase102"),
        portals=["jwc", "xsgl"],
    )
    portals = {seed.portal for seed in xsgl_seeds}
    assert {"xsgl", "jwc"} <= portals
    assert "zufe" not in portals
    assert crawl.XSGL_HOME in fetcher.requested


def test_full_selection_has_no_total_quota() -> None:
    crawl = _crawl_module()
    candidates = [
        crawl.NoticeCandidate(
            url=f"https://jwc.zufe.edu.cn/info/{index}.htm",
            title=f"关于第{index}次选课的通知",
            portal="jwc",
            notice_type="notice",
            category="通知公告",
            kind="html",
            listing_date="2026-10-01",
            discovered_from="https://jwc.zufe.edu.cn/tzgg/tzgg.htm",
        )
        for index in range(120)
    ]
    selected = crawl._select_candidates(candidates, "full")
    assert len(selected) == 120


def test_auth_expiry_does_not_block_public_seeds() -> None:
    crawl = _crawl_module()
    auth_seed = ListingSeed(
        "jwc",
        "校内通知",
        "https://jwc.zufe.edu.cn/list.jsp?wbtreeid=1026",
        notice_type="notice",
        requires_auth=True,
    )
    auth_fetcher = FakeFetcher(
        {
            auth_seed.url: CrawlAuthExpired("跳转至统一身份认证，登录会话已失效"),
        }
    )
    auth_state = crawl.CrawlAuthState()
    assert (
        crawl._collect_candidates(
            auth_seed,
            auth_fetcher,
            logging.getLogger("phase102"),
            cutoff_date=date(2026, 9, 1),
            auth_state=auth_state,
        )
        == {}
    )
    assert auth_state.expired is True
    assert "登录会话已失效" in (auth_state.message or "")

    public_page = "https://jwc.zufe.edu.cn/tzgg/list1.htm"
    public_fetcher = FakeFetcher(
        {
            public_page: _list_page(
                [("关于本学期期末考试安排的通知", "https://jwc.zufe.edu.cn/info/a.htm", "2026-11-01")]
            )
        }
    )
    public_candidates = crawl._collect_candidates(
        _seed(),
        public_fetcher,
        logging.getLogger("phase102"),
        cutoff_date=date(2026, 9, 1),
        auth_state=auth_state,
    )
    assert len(public_candidates) == 1
    assert auth_state.expired is True


def test_login_portal_url_defaults_for_none_and_blank() -> None:
    from app.services.ingestion.zufe_auth import (
        DEFAULT_LOGIN_PORTAL_URL,
        ZufeAuthError,
        resolve_login_portal_url,
    )

    assert resolve_login_portal_url(None) == DEFAULT_LOGIN_PORTAL_URL
    assert resolve_login_portal_url("") == DEFAULT_LOGIN_PORTAL_URL
    assert resolve_login_portal_url("   ") == DEFAULT_LOGIN_PORTAL_URL
    assert (
        resolve_login_portal_url(" https://jwc.zufe.edu.cn/ ")
        == "https://jwc.zufe.edu.cn/"
    )
    with pytest.raises(ZufeAuthError):
        resolve_login_portal_url("not-a-url")


def test_polite_fetcher_loads_storage_state_cookies(tmp_path: Path) -> None:
    state_path = tmp_path / "zufe_state.json"
    state_path.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "JSESSIONID",
                        "value": "session-value",
                        "domain": "jwc.zufe.edu.cn",
                        "path": "/",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    fetcher = PoliteFetcher(auth_state_path=state_path)
    try:
        assert fetcher.has_auth_session is True
        assert fetcher.auth_cookie_count == 1
    finally:
        fetcher.close()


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


def _notice_item(url: str, title: str) -> dict[str, Any]:
    return {
        "title": title,
        "source_portal": "zufe",
        "notice_type": "notice",
        "source_url": url,
        "publish_date": "2026-10-01",
        "fetched_at": "2026-12-03T08:00:00+00:00",
        "content": f"{title}正文",
        "attachment_links": [],
        "is_expired": False,
    }


@pytest.mark.asyncio
async def test_notice_sync_is_idempotent_and_persists_state(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.ingestion import notice_sync

    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")

    class FakeBM25:
        def __init__(self) -> None:
            self.calls = 0

        async def rebuild_from_db(self, _session: AsyncSession) -> None:
            self.calls += 1

    fake_bm25 = FakeBM25()
    monkeypatch.setattr(notice_sync, "bm25_index", fake_bm25)

    manifest_path = tmp_path / "notices_manifest.json"
    status_path = tmp_path / "crawl_status.json"
    state_path = tmp_path / "notice_sync_state.json"
    calls: list[tuple[str, int | None]] = []

    async def runner(mode: str, since_days: int | None) -> str:
        calls.append((mode, since_days))
        write_manifest_json(
            manifest_path,
            [
                _notice_item(
                    "https://www.zufe.edu.cn/info/notice-1.htm",
                    "关于本学期选课安排的通知",
                )
            ],
        )
        status_path.write_text(
            json.dumps(
                {
                    "auth_expired": True,
                    "auth_message": "未找到教务处登录会话",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return "fake crawl output"

    service = NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=manifest_path,
        crawl_status_path=status_path,
        project_root=tmp_path,
    )

    async with full_db() as session:
        first = await service.run(session, mode="incremental", since_days=2)
    assert first.added_count == 1
    assert first.updated_count == 0
    assert first.state.auth_expired is True
    assert first.state.last_success_date == datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    assert first.state.last_trigger == "manual"
    assert calls == [("incremental", 2)]

    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["added_count"] == 1
    assert payload["auth_expired"] is True
    assert payload["last_sync_at"]
    assert payload["last_trigger"] == "manual"
    assert payload["recent_runs"][0]["status"] == "success"
    assert payload["recent_runs"][0]["added_count"] == 1

    async with full_db() as session:
        second = await service.run(session, mode="incremental", since_days=2)
        total = int(await session.scalar(select(func.count(NoticeSnapshot.id))) or 0)
    assert total == 1
    assert second.added_count == 0
    assert second.updated_count == 0
    assert fake_bm25.calls == 2


def _notice(
    title: str,
    *,
    notice_type: str,
    publish_date: date,
    is_expired: bool,
    keep_forever: bool = False,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="jwc",
        notice_type=notice_type,
        source_url=f"https://jwc.zufe.edu.cn/info/{title}.htm",
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 3, tzinfo=UTC),
        content=f"{title}正文",
        attachment_links=[],
        is_expired=is_expired,
        keep_forever=keep_forever,
        embedding=None,
    )


class FakeSyncService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int | None, date | None, str]] = []

    @property
    def is_running(self) -> bool:
        return False

    def auth_state_exists(self) -> bool:
        return False

    def read_state(self) -> NoticeSyncState:
        return NoticeSyncState(
            last_sync_at="2026-12-03T08:00:00+00:00",
            last_success_date="2026-12-03",
            added_count=1,
            updated_count=0,
            auth_expired=True,
            auth_message="请运行 python -m app.cli login-zufe",
            last_mode="incremental",
        )

    async def run(
        self,
        _session: AsyncSession,
        *,
        mode: str,
        since_days: int | None,
        since_date: date | None = None,
        trigger: str = "manual",
    ) -> NoticeSyncResult:
        self.calls.append((mode, since_days, since_date, trigger))
        state = self.read_state()
        return NoticeSyncResult(
            state=state,
            mode=mode,  # type: ignore[arg-type]
            added_count=1,
            updated_count=0,
            embedded_count=0,
            image_updated_count=0,
            elapsed_seconds=0.1,
        )


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
    *,
    current_user: User | None = None,
    sync_service: FakeSyncService | None = None,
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
    if current_user is not None:
        app.dependency_overrides[get_current_user] = lambda: current_user
    if sync_service is not None:
        app.dependency_overrides[get_notice_sync_service] = lambda: sync_service
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


def _user(role: str) -> User:
    return User(
        id=1,
        username="phase102",
        password_hash="not-used",
        role=role,
        grade=None,
        student_type="本科生",
    )


@pytest.mark.asyncio
async def test_notices_defaults_to_current_semester(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        session.add_all(
            [
                _notice(
                    "本学期通知",
                    notice_type="notice",
                    publish_date=date(2026, 10, 1),
                    is_expired=False,
                ),
                _notice(
                    "往期通知",
                    notice_type="notice",
                    publish_date=date(2025, 10, 1),
                    is_expired=True,
                ),
                _notice(
                    "长期保留往期通知",
                    notice_type="notice",
                    publish_date=date(2025, 5, 1),
                    is_expired=False,
                    keep_forever=True,
                ),
                _notice(
                    "长期办事指南",
                    notice_type="guide",
                    publish_date=date(2024, 1, 1),
                    is_expired=False,
                ),
                _notice(
                    "本学期已过期通知",
                    notice_type="notice",
                    publish_date=date(2026, 11, 1),
                    is_expired=True,
                ),
            ]
        )
        await session.commit()

    async with _api_client(full_db) as client:
        current = await client.get("/api/v1/notices", params={"only_active": True})
        assert current.status_code == 200
        body = current.json()
        assert body["semester_start_date"] == "2026-09-01"
        assert body["current_academic_year"] == "2026-2027"
        assert {item["title"] for item in body["items"]} == {
            "本学期通知",
            "长期保留往期通知",
            "长期办事指南",
        }

        archive = await client.get(
            "/api/v1/notices",
            params={"only_active": False, "semester_only": False},
        )
        assert archive.json()["total"] == 5


@pytest.mark.asyncio
async def test_admin_sync_endpoints_require_admin(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    service = FakeSyncService()

    async with _api_client(full_db, sync_service=service) as client:
        unauthenticated = await client.get("/api/v1/admin/notices/sync-status")
        assert unauthenticated.status_code == 401

    async with _api_client(
        full_db,
        current_user=_user("student"),
        sync_service=service,
    ) as client:
        forbidden = await client.get("/api/v1/admin/notices/sync-status")
        assert forbidden.status_code == 403
        forbidden_sync = await client.post(
            "/api/v1/admin/notices/sync",
            json={"mode": "incremental", "since_days": 2},
        )
        assert forbidden_sync.status_code == 403

    async with _api_client(
        full_db,
        current_user=_user("admin"),
        sync_service=service,
    ) as client:
        status = await client.get("/api/v1/admin/notices/sync-status")
        assert status.status_code == 200
        assert status.json()["auth_expired"] is True
        assert status.json()["semester_start_date"] == "2026-09-01"

        triggered = await client.post(
            "/api/v1/admin/notices/sync",
            json={"mode": "incremental", "since_days": 2},
        )
        assert triggered.status_code == 200
        assert triggered.json()["message"].startswith("同步完成")

        triggered_with_date = await client.post(
            "/api/v1/admin/notices/sync",
            json={
                "mode": "incremental",
                "since_days": 2,
                "since_date": "2026-11-20",
            },
        )
        assert triggered_with_date.status_code == 200
    assert service.calls == [
        ("incremental", 2, None, "manual"),
        ("incremental", 2, date(2026, 11, 20), "manual"),
    ]
