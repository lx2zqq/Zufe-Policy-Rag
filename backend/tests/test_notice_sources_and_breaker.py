"""通知同步来源、域名熔断与教务处凭证解析回归测试。"""

from __future__ import annotations

import asyncio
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

from app import main as main_module  # noqa: E402
from app.api.deps import get_current_user, get_notice_sync_service  # noqa: E402
from app.core.config import (  # noqa: E402
    DEFAULT_NOTICE_SYNC_ENABLED_PORTALS,
    Settings,
    normalize_notice_portals,
    settings,
)
from app.core.database import get_db  # noqa: E402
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


def test_portal_config_allows_independent_switches_and_rejects_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOTICE_SYNC_ENABLED_PORTALS", raising=False)
    assert DEFAULT_NOTICE_SYNC_ENABLED_PORTALS == "jwc"
    assert normalize_notice_portals(None) == []
    assert normalize_notice_portals("") == []
    assert normalize_notice_portals([]) == []
    assert normalize_notice_portals("jwc") == ["jwc"]
    assert normalize_notice_portals("xsgl") == ["xsgl"]
    assert normalize_notice_portals("JWC, xsgl") == ["jwc", "xsgl"]
    assert normalize_notice_portals("xsgl,jwc,xsgl") == ["jwc", "xsgl"]

    config = Settings(_env_file=None, notice_sync_enabled_portals="xsgl")
    assert config.notice_sync_enabled_portals == "xsgl"
    assert config.notice_sync_enabled_portal_list == ["xsgl"]
    both_config = Settings(_env_file=None, notice_sync_enabled_portals="xsgl,jwc")
    assert both_config.notice_sync_enabled_portals == "jwc,xsgl"
    assert both_config.notice_sync_enabled_portal_list == ["jwc", "xsgl"]
    empty_config = Settings(_env_file=None, notice_sync_enabled_portals="")
    assert empty_config.notice_sync_enabled_portals == ""
    assert empty_config.notice_sync_enabled_portal_list == []
    default_config = Settings(_env_file=None)
    assert default_config.notice_sync_enabled_portals == "jwc"
    assert default_config.notice_sync_enabled_portal_list == ["jwc"]

    with pytest.raises(ValueError):
        normalize_notice_portals("jwc,zufe")
    with pytest.raises(ValueError):
        Settings(_env_file=None, notice_sync_enabled_portals="zufe")


def test_build_seeds_respects_enabled_portals_and_never_includes_zufe(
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

    empty_fetcher = _FakeHomeFetcher()
    assert (
        crawl_notices._build_seeds(
            "full",
            empty_fetcher,  # type: ignore[arg-type]
            logger,
            portals=[],
        )
        == []
    )
    assert empty_fetcher.urls == []

    xsgl_only_fetcher = _FakeHomeFetcher()
    xsgl_only_seeds = crawl_notices._build_seeds(
        "full",
        xsgl_only_fetcher,  # type: ignore[arg-type]
        logger,
        portals=["xsgl"],
    )
    assert xsgl_only_seeds
    assert {seed.portal for seed in xsgl_only_seeds} == {"xsgl"}
    assert xsgl_only_fetcher.urls == [XSGL_HOME]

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

    service.update_sync_sources(enabled_portals=["xsgl"])
    assert json.loads(state_path.read_text(encoding="utf-8"))["enabled_portals"] == ["xsgl"]
    service._run_crawler_subprocess("incremental", 2)
    assert captured[-1][captured[-1].index("--portals") + 1] == "xsgl"

    service.update_sync_sources(enabled_portals=["xsgl", "jwc", "xsgl"])
    assert json.loads(state_path.read_text(encoding="utf-8"))["enabled_portals"] == [
        "jwc",
        "xsgl",
    ]
    service._run_crawler_subprocess("incremental", 2)
    assert captured[-1][captured[-1].index("--portals") + 1] == "jwc,xsgl"

    service.update_sync_sources(enabled_portals=[])
    assert service.read_state().enabled_portals == []

    state_path.write_text(
        json.dumps({"last_success_date": "2026-12-01", "enabled_portals": []}),
        encoding="utf-8",
    )
    legacy = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "manifest.json",
        crawl_status_path=tmp_path / "crawl.json",
        project_root=tmp_path,
    )
    assert legacy.read_state().enabled_portals == []

    state_path.write_text(json.dumps({"last_success_date": "2026-12-01"}), encoding="utf-8")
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

    async def override_get_db() -> Any:
        yield _DummySession()

    app.dependency_overrides[get_current_user] = _admin
    app.dependency_overrides[get_notice_sync_service] = lambda: service
    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        status = await client.get("/api/v1/admin/notices/sync-status")
        assert status.status_code == 200
        assert status.json()["enabled_portals"] == ["jwc"]
        assert status.json()["next_scheduled_at"] is not None

        xsgl_only = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"enabled_portals": ["xsgl"]},
        )
        assert xsgl_only.status_code == 200, xsgl_only.text
        assert xsgl_only.json()["enabled_portals"] == ["xsgl"]
        assert xsgl_only.json()["message"] == "已启用学生处通知同步"
        assert xsgl_only.json()["next_scheduled_at"] is not None
        persisted = json.loads(state_path.read_text(encoding="utf-8"))
        assert persisted["enabled_portals"] == ["xsgl"]

        both = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"enabled_portals": ["xsgl", "jwc"]},
        )
        assert both.status_code == 200, both.text
        assert both.json()["enabled_portals"] == ["jwc", "xsgl"]
        assert both.json()["message"] == "已启用教务处与学生处通知同步"

        jwc_only = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"enabled_portals": ["jwc"]},
        )
        assert jwc_only.status_code == 200, jwc_only.text
        assert jwc_only.json()["enabled_portals"] == ["jwc"]
        assert jwc_only.json()["message"] == "已启用教务处通知同步"

        paused = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"enabled_portals": []},
        )
        assert paused.status_code == 200, paused.text
        assert paused.json()["enabled_portals"] == []
        assert paused.json()["next_scheduled_at"] is None
        assert paused.json()["message"] == "已暂停通知同步：未启用任何同步来源"
        persisted = json.loads(state_path.read_text(encoding="utf-8"))
        assert persisted["enabled_portals"] == []

        paused_status = await client.get("/api/v1/admin/notices/sync-status")
        assert paused_status.status_code == 200
        assert paused_status.json()["enabled_portals"] == []
        assert paused_status.json()["next_scheduled_at"] is None

        blocked_sync = await client.post(
            "/api/v1/admin/notices/sync",
            json={"mode": "incremental", "since_days": 2},
        )
        assert blocked_sync.status_code == 502
        assert "未启用任何通知同步来源" in blocked_sync.json()["message"]

        invalid = await client.patch(
            "/api/v1/admin/notices/sync-sources",
            json={"enabled_portals": ["zufe"]},
        )
        assert invalid.status_code == 422

    app.dependency_overrides.clear()


class _DummySession:
    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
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
        service.update_sync_sources(enabled_portals=["jwc", "xsgl"])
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
        service.update_sync_sources(enabled_portals=["jwc", "xsgl"])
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


@pytest.mark.asyncio
async def test_sync_rejects_when_all_sources_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(json.dumps({"enabled_portals": []}), encoding="utf-8")
    subprocess_calls: list[Any] = []

    def fail_subprocess(*args: Any, **_kwargs: Any) -> Any:
        subprocess_calls.append(args)
        raise AssertionError("不应启动爬虫子进程")

    monkeypatch.setattr(notice_sync_module.subprocess, "run", fail_subprocess)
    service = NoticeSyncService(
        state_path=state_path,
        manifest_path=manifest_path,
        crawl_status_path=tmp_path / "crawl_status.json",
        project_root=tmp_path,
    )

    with pytest.raises(
        NoticeSyncError,
        match="未启用任何通知同步来源，请先开启至少一个同步源",
    ):
        await service.run(  # type: ignore[arg-type]
            _DummySession(),
            mode="incremental",
            since_days=2,
            trigger="manual",
        )
    with pytest.raises(
        NoticeSyncError,
        match="未启用任何通知同步来源，请先开启至少一个同步源",
    ):
        await service._run_locked(  # type: ignore[arg-type]
            _DummySession(),
            mode="incremental",
            since_days=2,
            since_date=None,
            trigger="manual",
        )

    assert subprocess_calls == []
    persisted = service.read_state()
    assert persisted.enabled_portals == []
    assert persisted.last_error is None
    assert persisted.recent_runs == []


@pytest.mark.asyncio
async def test_run_notice_sync_skips_when_all_sources_disabled(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[Any] = []

    async def fake_runner(*_args: Any, **_kwargs: Any) -> str:
        calls.append(True)
        raise AssertionError("不应启动通知同步")

    service = _make_sync_service(tmp_path, fake_runner)
    service.update_sync_sources(enabled_portals=[])
    service.run = fake_runner  # type: ignore[method-assign]
    app = SimpleNamespace(state=SimpleNamespace(notice_sync_service=service))

    with caplog.at_level(logging.INFO, logger="app.main"):
        assert (
            await main_module._run_notice_sync(app, trigger="startup")  # type: ignore[arg-type]
            is True
        )
        assert (
            await main_module._run_notice_sync(app, trigger="scheduled")  # type: ignore[arg-type]
            is True
        )

    assert calls == []
    assert any(
        "未启用任何通知同步来源" in record.getMessage() for record in caplog.records
    )


@pytest.mark.asyncio
async def test_notice_sync_loop_does_not_retry_when_all_sources_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []

    async def fake_runner(*_args: Any, **_kwargs: Any) -> str:
        calls.append(True)
        raise AssertionError("不应启动通知同步")

    service = _make_sync_service(tmp_path, fake_runner)
    service.update_sync_sources(enabled_portals=[])
    service.run = fake_runner  # type: ignore[method-assign]
    app = SimpleNamespace(state=SimpleNamespace(notice_sync_service=service))

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        if len(sleep_calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(main_module, "NOTICE_SYNC_STARTUP_DELAY_SECONDS", 0)
    monkeypatch.setattr(main_module, "asyncio", SimpleNamespace(sleep=fake_sleep))

    with pytest.raises(asyncio.CancelledError):
        await main_module._notice_sync_loop(app)  # type: ignore[arg-type]

    assert calls == []
    # 仅启动延迟与下一次定时等待，没有 600s 重试等待。
    assert len(sleep_calls) == 2
    assert sleep_calls[0] == 0
    assert sleep_calls[1] >= 60


def test_crawl_run_with_empty_portals_exits_without_fetching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crawl_notices, "LOG_PATH", tmp_path / "crawl_notices.log")

    def fail_fetcher(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("空来源不应创建抓取器")

    monkeypatch.setattr(crawl_notices, "PoliteFetcher", fail_fetcher)
    assert crawl_notices.run("smoke", portals=[]) == 0
    assert crawl_notices.run("since", since_days=2, portals="") == 0


def test_crawl_cli_accepts_empty_portals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crawl_notices, "LOG_PATH", tmp_path / "crawl_notices.log")

    def fail_fetcher(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("空来源不应创建抓取器")

    monkeypatch.setattr(crawl_notices, "PoliteFetcher", fail_fetcher)
    monkeypatch.setattr(sys, "argv", ["crawl_notices.py", "--portals", ""])
    with pytest.raises(SystemExit) as exc_info:
        crawl_notices.main()
    assert exc_info.value.code == 0


def test_xsgl_news_keywords_exclude_propaganda_noise() -> None:
    keywords = crawl_notices.XSGL_NEWS_KEYWORDS
    assert "通知公告" in keywords
    assert "资助育人" in keywords
    for noisy in ("新闻速推", "学工风采", "学院动态", "招生工作", "就业工作"):
        assert noisy not in keywords


def test_build_seeds_includes_jwc_competition_column() -> None:
    logger = logging.getLogger("crawl_notices")
    fetcher = _FakeHomeFetcher()
    seeds = crawl_notices._build_seeds(
        "full",
        fetcher,  # type: ignore[arg-type]
        logger,
        portals=["jwc"],
    )
    seed_urls = {seed.url for seed in seeds}
    assert crawl_notices.JWC_COMPETITION_LIST in seed_urls
    assert crawl_notices.JWC_THESIS_LIST in seed_urls
    assert crawl_notices.JWC_PRACTICE_OTHER_LIST in seed_urls


def test_polite_fetcher_adds_same_origin_referer_for_download_jsp() -> None:
    captured: list[dict[str, str]] = []

    class _FakeResponse:
        status_code = 200
        is_redirect = False
        headers = {"Content-Type": "application/octet-stream"}
        content = b"%PDF-1.4"
        url = "https://jwc.zufe.edu.cn/system/_content/download.jsp?urltype=news.DownloadAttachUrl&wbfileid=1"

    class _FakeClient:
        def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
            captured.append(dict(headers or {}))
            return _FakeResponse()

        def close(self) -> None:
            return None

    fetcher = crawl_notices.PoliteFetcher()
    fetcher.client = _FakeClient()  # type: ignore[assignment]
    dl_url = "https://jwc.zufe.edu.cn/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=2066523943&wbfileid=18219364"
    fetcher.fetch(dl_url)
    assert captured[-1]["Referer"] == "https://jwc.zufe.edu.cn/"

    explicit_ref = "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1045&wbnewsid=8195"
    fetcher.fetch(dl_url, referer=explicit_ref)
    assert captured[-1]["Referer"] == explicit_ref


def test_matches_notice_type_filters_non_student_admin_noise() -> None:
    noisy_titles = (
        "关于2026年度教学建设、教学研究工作量核算有关事项说明的通知",
        "关于开展2026年度浙江财经大学本科优秀教学秘书评选工作的通知",
        "校第七届教师教学创新大赛获奖名单公示",
        "关于开展2026年微专业项目申报工作的通知",
        "关于2026-2027学年第二学期排课的通知",
        "关于落实2026-2027-2学期教学任务的通知",
        "关于公布2022年度省级一流本科课程中期检查结果的通知",
        "关于组织开展浙江财经大学“一生一方案”实践教学专项建设项目申报的通知",
        "关于开展2026年钱塘区产业导师补助申报工作的通知",
        "关于开展2026年校级现代产业学院申报和建设工作的通知",
        "关于组织申报教育部高等学校科学研究发展中心科学教育协同创新专项课题的通知",
    )
    for title in noisy_titles:
        assert not crawl_notices._matches_notice_type(title, "notice", ()), title

    student_titles = (
        "关于2026-2027学年第一学期“课堂教学质量评价”的通知",
        "关于2026-2027学年第一学期2023级本科生申请修读/退报微专业的通知",
        "关于2026级新生教材发放的通知",
        "关于2026-2027学年第一学期课程期末考核的通知",
        "关于2027年元旦放假安排的通知",
        "关于做好2027届学生毕业资格和授予学士学位资格审查工作的通知",
        "关于组织我校本科生参加“2027年美国大学生数学建模竞赛”的通知",
        "关于开展2026-2027学年第一学期本科生创新创业学分转换的通知",
        "关于2027届本科生毕业论文（设计）工作安排的通知",
        "关于落实2027届毕业生实习补助工作的通知",
    )
    for title in student_titles:
        assert crawl_notices._matches_notice_type(title, "notice", ()), title


@pytest.mark.asyncio
async def test_ingest_replay_preserves_manual_notice_lifecycle_flags(
    tmp_path: Path,
) -> None:
    from datetime import date

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.models.base import Base
    from app.models.notice import NoticeSnapshot
    from app.services.ingestion.ingestor import ingest_corpus
    from app.services.ingestion.manifest_io import write_manifest_json

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    url_keep = "https://jwc.zufe.edu.cn/info/manual-keep.htm"
    url_exp = "https://jwc.zufe.edu.cn/info/manual-exp.htm"
    manifest = tmp_path / "notices_manifest.json"
    write_manifest_json(
        manifest,
        [
            {
                "title": "人工置顶与长期保留通知",
                "source_portal": "jwc",
                "notice_type": "notice",
                "source_url": url_keep,
                "publish_date": "2020-01-01",
                "fetched_at": "2026-12-24T08:00:00+00:00",
                "content": "正文已更新。",
                "attachment_links": [],
                "is_expired": True,
            },
            {
                "title": "人工归档通知",
                "source_portal": "jwc",
                "notice_type": "notice",
                "source_url": url_exp,
                "publish_date": "2026-12-20",
                "fetched_at": "2026-12-24T08:00:00+00:00",
                "content": "正文已更新。",
                "attachment_links": [],
                "is_expired": False,
            },
        ],
    )

    async with factory() as session:
        session.add_all(
            [
                NoticeSnapshot(
                    title="人工置顶与长期保留通知",
                    source_portal="jwc",
                    notice_type="notice",
                    source_url=url_keep,
                    publish_date=date(2020, 1, 1),
                    fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
                    content="旧正文。",
                    attachment_links=[],
                    is_expired=False,
                    is_expired_override=False,
                    is_pinned=True,
                    keep_forever=True,
                ),
                NoticeSnapshot(
                    title="人工归档通知",
                    source_portal="jwc",
                    notice_type="notice",
                    source_url=url_exp,
                    publish_date=date(2026, 12, 20),
                    fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
                    content="旧正文。",
                    attachment_links=[],
                    is_expired=True,
                    is_expired_override=True,
                    is_pinned=False,
                    keep_forever=False,
                ),
            ]
        )
        await session.commit()

        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()

        rows = {
            item.source_url: item
            for item in await session.scalars(select(NoticeSnapshot))
        }
        assert rows[url_keep].is_pinned is True
        assert rows[url_keep].keep_forever is True
        assert rows[url_keep].is_expired is False
        assert rows[url_keep].is_expired_override is False
        assert rows[url_exp].is_expired is True
        assert rows[url_exp].is_expired_override is True
    await engine.dispose()
