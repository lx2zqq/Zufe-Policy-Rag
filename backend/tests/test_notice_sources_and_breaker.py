"""通知同步来源、域名熔断与教务处凭证解析回归测试。"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _crawl_common  # noqa: E402
import crawl_notices  # noqa: E402

from app.api.deps import get_current_user, get_notice_sync_service  # noqa: E402
from app.core.config import Settings, normalize_notice_portals, settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.ingestion import notice_sync as notice_sync_module  # noqa: E402
from app.services.ingestion.notice_sync import (  # noqa: E402
    NoticeSyncError,
    NoticeSyncService,
)
from app.services.ingestion.types import IngestionStats  # noqa: E402
from app.services.ingestion.zufe_auth import parse_cookie_header  # noqa: E402

XSGL_HOME = "https://xsgl.zufe.edu.cn/"
XSGL_NEWS_LIST = (
    "https://xsgl.zufe.edu.cn/Website/Home/NewsList?"
    "discovered-column.shtml"
)


def _admin() -> User:
    return User(
        id=1,
        username="source_admin",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
        is_active=True,
        token_version=1,
    )


class _FakeHomeFetcher:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def fetch(self, url: str) -> _crawl_common.FetchResult:
        self.urls.append(url)
        html = (
            '<html><body><a href="'
            + XSGL_NEWS_LIST
            + '">资助育人</a></body></html>'
        )
        return _crawl_common.FetchResult(
            url=url,
            final_url=url,
            status_code=200,
            content_type="text/html",
            content=html.encode("utf-8"),
            fetched_at=datetime(2026, 12, 4, 8, 0, tzinfo=UTC),
        )


def test_portal_config_normalizes_and_requires_jwc() -> None:
    assert normalize_notice_portals(None) == ["jwc"]
    assert normalize_notice_portals("") == ["jwc"]
    assert normalize_notice_portals("xsgl") == ["jwc", "xsgl"]
    assert normalize_notice_portals("JWC, xsgl") == ["jwc", "xsgl"]

    config = Settings(_env_file=None, notice_sync_enabled_portals="xsgl")
    assert config.notice_sync_enabled_portals == "jwc,xsgl"
    assert config.notice_sync_enabled_portal_list == ["jwc", "xsgl"]
    default_config = Settings(_env_file=None, notice_sync_enabled_portals="jwc")
    assert default_config.notice_sync_enabled_portals == "jwc"

    with pytest.raises(ValueError):
        normalize_notice_portals("jwc,zufe")
    with pytest.raises(ValueError):
        Settings(_env_file=None, notice_sync_enabled_portals="zufe")


def test_build_seeds_skips_xsgl_by_default_and_never_includes_zufe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("crawl_notices")
    monkeypatch.setattr(settings, "notice_sync_enabled_portals", "jwc")
    fetcher = _FakeHomeFetcher()

    seeds = crawl_notices._build_seeds("full", fetcher, logger)  # type: ignore[arg-type]

    assert seeds
    assert all(seed.portal == "jwc" for seed in seeds)
    assert not any("xsgl" in seed.url or "www.zufe.edu.cn" in seed.url for seed in seeds)
    # 默认只同步教务处时，不发起任何首页栏目发现请求。
    assert fetcher.urls == []

    fetcher_with_xsgl = _FakeHomeFetcher()
    seeds_with_xsgl = crawl_notices._build_seeds(
        "since",
        fetcher_with_xsgl,  # type: ignore[arg-type]
        logger,
        portals=["jwc", "xsgl"],
    )

    assert fetcher_with_xsgl.urls == [XSGL_HOME]
    assert {seed.portal for seed in seeds_with_xsgl} == {"jwc", "xsgl"}
    assert any(seed.url == XSGL_NEWS_LIST for seed in seeds_with_xsgl)
    assert not any(seed.portal == "zufe" for seed in seeds_with_xsgl)
    assert not any("www.zufe.edu.cn" in seed.url for seed in seeds_with_xsgl)


def test_sync_service_passes_enabled_portals_to_crawler_subprocess(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "scripts" / "crawl_notices.py"
    script.parent.mkdir(parents=True)
    script.write_text("print('ok')", encoding="utf-8")
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(json.dumps({"last_success_date": "2026-12-03"}), encoding="utf-8")
    captured: list[list[str]] = []

    def fake_run(arguments: list[str], **_kwargs: Any) -> SimpleNamespace:
        captured.append(arguments)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(notice_sync_module.subprocess, "run", fake_run)
    service = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "manifest.json",
        crawl_status_path=tmp_path / "crawl.json",
        project_root=tmp_path,
    )

    service._run_crawler_subprocess("incremental", 2)
    assert captured[-1][captured[-1].index("--portals") + 1] == "jwc"

    service.update_sync_sources(xsgl_enabled=True)
    assert json.loads(state_path.read_text(encoding="utf-8"))["enabled_portals"] == [
        "jwc",
        "xsgl",
    ]
    service._run_crawler_subprocess("incremental", 2)
    assert captured[-1][captured[-1].index("--portals") + 1] == "jwc,xsgl"

    state_path.write_text(json.dumps({"last_success_date": "2026-12-01"}), encoding="utf-8")
    legacy = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "manifest.json",
        crawl_status_path=tmp_path / "crawl.json",
        project_root=tmp_path,
    )
    assert legacy.read_state().enabled_portals == ["jwc"]


def test_polite_fetcher_circuit_breaker_skips_tripped_host(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _TimeoutClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get(self, url: str) -> httpx.Response:
            self.calls.append(url)
            request = httpx.Request("GET", url)
            raise httpx.ReadTimeout("read timeout", request=request)

    monkeypatch.setattr(_crawl_common.time, "sleep", lambda _seconds: None)
    fetcher = _crawl_common.PoliteFetcher(timeout=0.1)
    timeout_client = _TimeoutClient()
    fetcher.client = timeout_client  # type: ignore[assignment]

    with caplog.at_level(logging.WARNING, logger="_crawl_common"):
        with pytest.raises(_crawl_common.CrawlError):
            fetcher.fetch("https://xsgl.zufe.edu.cn/seed-a")
        assert len(timeout_client.calls) == 2
        assert "xsgl.zufe.edu.cn" in fetcher.tripped_hosts

        with pytest.raises(_crawl_common.CrawlSkipped, match="熔断"):
            fetcher.fetch("https://xsgl.zufe.edu.cn/seed-b")

    # 熔断后不再发请求，也不等待重试。
    assert len(timeout_client.calls) == 2
    assert any("熔断" in record.getMessage() for record in caplog.records)


def test_curl_cookie_extraction_handles_bash_and_cmd_styles() -> None:
    bash_curl = (
        "curl 'https://jwc.zufe.edu.cn/list.jsp?wbtreeid=1026' \\\n"
        "  -H 'accept: text/html,application/xhtml+xml' \\\n"
        "  -H 'cookie: JSESSIONID=abc123; route=xyz' \\\n"
        "  --compressed"
    )
    cookies = parse_cookie_header(bash_curl)
    assert [(cookie["name"], cookie["value"]) for cookie in cookies] == [
        ("JSESSIONID", "abc123"),
        ("route", "xyz"),
    ]

    cmd_curl = (
        'curl ^"https://jwc.zufe.edu.cn/^" -H ^"accept: text/html^" '
        '-H ^"cookie: token=cmd-value; path=/jwc^"'
    )
    cmd_cookies = parse_cookie_header(cmd_curl)
    assert cmd_cookies[0]["name"] == "token"
    assert cmd_cookies[0]["value"] == "cmd-value"
    assert cmd_cookies[0]["path"] == "/jwc"

    short_flag = "curl https://jwc.zufe.edu.cn/ -b 'JSESSIONID=from-b'"
    assert parse_cookie_header(short_flag)[0]["value"] == "from-b"


@pytest.mark.asyncio
async def test_sync_sources_endpoint_toggles_and_persists(tmp_path: Path) -> None:
    state_path = tmp_path / "notice_sync_state.json"
    service = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "manifest.json",
        crawl_status_path=tmp_path / "crawl.json",
        project_root=tmp_path,
    )
    app = create_app()
    app.dependency_overrides[get_current_user] = _admin
    app.dependency_overrides[get_notice_sync_service] = lambda: service
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        status = await client.get("/api/v1/admin/notices/sync-status")
        assert status.status_code == 200
        assert status.json()["enabled_portals"] == ["jwc"]

        enabled = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"xsgl_enabled": True},
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["enabled_portals"] == ["jwc", "xsgl"]
        assert enabled.json()["message"] == "已开启学生处通知同步"
        persisted = json.loads(state_path.read_text(encoding="utf-8"))
        assert persisted["enabled_portals"] == ["jwc", "xsgl"]

        disabled = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"xsgl_enabled": False},
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["enabled_portals"] == ["jwc"]
        assert disabled.json()["message"] == "已关闭学生处通知同步"

    app.dependency_overrides.clear()


class _DummySession:
    async def commit(self) -> None:
        return None


def _make_sync_service(
    tmp_path: Path,
    runner: Any,
) -> NoticeSyncService:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    return NoticeSyncService(
        runner=runner,
        state_path=tmp_path / "notice_sync_state.json",
        manifest_path=manifest_path,
        crawl_status_path=tmp_path / "crawl_status.json",
        project_root=tmp_path,
    )


@pytest.mark.asyncio
async def test_sync_success_keeps_concurrent_enabled_portals_toggle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_ingest_corpus(*_args: Any, **_kwargs: Any) -> IngestionStats:
        return IngestionStats()

    class _NoopBM25:
        async def rebuild_from_db(self, _session: Any) -> None:
            return None

    monkeypatch.setattr(notice_sync_module, "ingest_corpus", fake_ingest_corpus)
    monkeypatch.setattr(notice_sync_module, "bm25_index", _NoopBM25())

    service: NoticeSyncService

    async def runner(_mode: str, _since_days: int | None) -> str:
        # 模拟同步执行期间管理员切换学生处来源。
        service.update_sync_sources(xsgl_enabled=True)
        return "fake crawl output"

    service = _make_sync_service(tmp_path, runner)
    result = await service.run(  # type: ignore[arg-type]
        _DummySession(),
        mode="incremental",
        since_days=2,
    )

    assert result.state.enabled_portals == ["jwc", "xsgl"]
    assert service.read_state().enabled_portals == ["jwc", "xsgl"]


@pytest.mark.asyncio
async def test_sync_failure_keeps_concurrent_enabled_portals_toggle(
    tmp_path: Path,
) -> None:
    service: NoticeSyncService

    async def runner(_mode: str, _since_days: int | None) -> str:
        service.update_sync_sources(xsgl_enabled=True)
        raise NoticeSyncError("模拟采集失败")

    service = _make_sync_service(tmp_path, runner)
    with pytest.raises(NoticeSyncError, match="模拟采集失败"):
        await service.run(  # type: ignore[arg-type]
            _DummySession(),
            mode="incremental",
            since_days=2,
        )

    persisted = service.read_state()
    assert persisted.enabled_portals == ["jwc", "xsgl"]
    assert persisted.last_error == "模拟采集失败"
