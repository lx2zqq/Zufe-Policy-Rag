"""通知增量抓取：列表日期或标题变化时重抓，并在日期未变时保持幂等。"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import crawl_notices  # noqa: E402
from _crawl_common import FetchResult, ListingSeed  # noqa: E402

LIST_URL = "https://jwc.zufe.edu.cn/tzgg/tzgg.htm"
DETAIL_URL = "https://jwc.zufe.edu.cn/info/20261204.htm"
NOTICE_TITLE = "关于开展2026年奖学金评审工作的通知"
STATUS_PATH_NAME = "status.json"


@pytest.fixture(autouse=True)
def _close_crawl_logger() -> Iterator[None]:
    yield
    # Windows 下未关闭的日志句柄会阻止 pytest 清理临时目录。
    logger = logging.getLogger("crawl_notices")
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def _fetch_result(url: str, html: str) -> FetchResult:
    return FetchResult(
        url=url,
        final_url=url,
        status_code=200,
        content_type="text/html",
        content=html.encode("utf-8"),
        fetched_at=datetime(2026, 12, 4, 8, 0, tzinfo=UTC),
    )


def _listing_html(listing_date: str) -> str:
    return f"""
    <html><body>
      <ul class="news-list">
        <li><a href="/info/20261204.htm">{NOTICE_TITLE} {listing_date}</a></li>
      </ul>
    </body></html>
    """


def _detail_html(publish_date: str) -> str:
    return f"""
    <html><head><title>{NOTICE_TITLE}</title></head>
    <body>
      <div id="vsb_content">
        <p>发布日期：{publish_date}</p>
        <p>各学院：现将2026年奖学金评审工作的有关事项通知如下。</p>
        <p>请符合条件的同学按时提交申请材料，逾期不再受理。</p>
      </div>
    </body></html>
    """


def _candidate(
    *,
    title: str = NOTICE_TITLE,
    listing_date: str | None = "2026-12-04",
) -> crawl_notices.NoticeCandidate:
    return crawl_notices.NoticeCandidate(
        url=DETAIL_URL,
        title=title,
        portal="jwc",
        notice_type="notice",
        category="通知公告",
        kind="html",
        listing_date=listing_date,
        discovered_from=LIST_URL,
    )


def _existing_item(
    *,
    title: str = NOTICE_TITLE,
    publish_date: str | None = "2026-12-01",
    listing_date: str | None = "2026-12-01",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "0123456789abcdef",
        "title": title,
        "source_portal": "jwc",
        "notice_type": "notice",
        "category": "通知公告",
        "source_url": DETAIL_URL,
        "publish_date": publish_date,
        "fetched_at": "2026-12-01T08:00:00+00:00",
        "content": "旧缓存正文，包含足够的内容以通过缓存完整性检查。",
        "attachment_links": [],
        "is_expired": False,
        "discovered_from": LIST_URL,
        "http_status": 200,
        "content_type": "text/html",
        "download_status": "downloaded",
        "file_path": "data/raw/notices/jwc/missing.html",
        "parse_error": None,
        "review_required": False,
        "review_reasons": [],
    }
    if listing_date is not None:
        item["listing_date"] = listing_date
    return item


def _install_crawl_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    responses: dict[str, FetchResult],
    calls: list[str],
) -> Path:
    manifest_path = tmp_path / "manifests" / "notices_manifest.json"
    monkeypatch.setattr(crawl_notices, "MANIFEST_PATH", manifest_path)
    monkeypatch.setattr(crawl_notices, "RAW_ROOT", tmp_path / "raw" / "notices")
    monkeypatch.setattr(crawl_notices, "LOG_PATH", tmp_path / "logs" / "crawl_notices.log")
    monkeypatch.setattr(crawl_notices, "AUTH_STATUS_PATH", tmp_path / "logs" / STATUS_PATH_NAME)
    monkeypatch.setattr(crawl_notices, "BLOCKLIST_PATH", tmp_path / "logs" / "ignored.json")

    class FakeFetcher:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        @property
        def has_auth_session(self) -> bool:
            return False

        def fetch(self, url: str) -> FetchResult:
            calls.append(url)
            return responses[url]

        def close(self) -> None:
            pass

    monkeypatch.setattr(crawl_notices, "PoliteFetcher", FakeFetcher)
    monkeypatch.setattr(
        crawl_notices,
        "_build_seeds",
        lambda *_args, **_kwargs: [
            ListingSeed("jwc", "通知公告", LIST_URL, notice_type="notice", max_pages=1)
        ],
    )
    return manifest_path


def _raw_notice_path(tmp_path: Path) -> Path:
    digest = hashlib.sha1(DETAIL_URL.encode("utf-8")).hexdigest()[:16]
    return tmp_path / "raw" / "notices" / "jwc" / f"{digest}.html"


def _write_manifest(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")


def _seed_downloaded_item(manifest_path: Path, tmp_path: Path) -> None:
    """写入已下载旧快照，确保断点缓存不会掩盖增量重抓逻辑。"""

    raw_path = _raw_notice_path(tmp_path)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_bytes(b"<html>old snapshot</html>")
    item = _existing_item()
    item["file_path"] = str(raw_path)
    _write_manifest(manifest_path, [item])


def _manifest_item(path: Path, source_url: str) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return next(item for item in payload["items"] if item["source_url"] == source_url)


def _status(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "logs" / STATUS_PATH_NAME
    return json.loads(path.read_text(encoding="utf-8"))


def test_should_refetch_incremental_detects_listing_date_and_title() -> None:
    existing = _existing_item()

    assert crawl_notices._should_refetch_incremental(existing, _candidate()) is True
    assert (
        crawl_notices._should_refetch_incremental(
            existing,
            _candidate(title=f"{NOTICE_TITLE}（更新）", listing_date="2026-12-01"),
        )
        is True
    )


def test_should_refetch_incremental_handles_missing_old_dates(
    tmp_path: Path,
) -> None:
    existing = _existing_item(publish_date=None, listing_date=None)
    assert crawl_notices._should_refetch_incremental(existing, _candidate()) is True


def test_should_refetch_incremental_skips_unchanged_notice() -> None:
    existing = _existing_item()
    candidate = _candidate(listing_date="2026-12-01")
    assert crawl_notices._should_refetch_incremental(existing, candidate) is False


def test_should_refetch_incremental_refetches_when_cache_body_missing() -> None:
    existing = _existing_item()
    existing["content"] = ""
    assert crawl_notices._should_refetch_incremental(existing, _candidate()) is True


def test_incremental_refetch_updates_publish_and_listing_date(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    responses = {
        LIST_URL: _fetch_result(LIST_URL, _listing_html("2026-12-04")),
        DETAIL_URL: _fetch_result(DETAIL_URL, _detail_html("2026-11-20")),
    }
    manifest_path = _install_crawl_env(monkeypatch, tmp_path, responses, calls)
    _seed_downloaded_item(manifest_path, tmp_path)

    assert crawl_notices.run("since", since_date=date(2026, 12, 1)) == 0

    assert calls == [LIST_URL, DETAIL_URL]
    item = _manifest_item(manifest_path, DETAIL_URL)
    # 详情页仍保留旧日期时，以较晚的列表页日期为准。
    assert item["publish_date"] == "2026-12-04"
    assert item["listing_date"] == "2026-12-04"
    assert "请符合条件的同学按时提交申请材料" in item["content"]
    assert _status(tmp_path)["changed_urls"] == [DETAIL_URL]


def test_incremental_refetch_is_idempotent_when_listing_date_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    responses = {
        LIST_URL: _fetch_result(LIST_URL, _listing_html("2026-12-04")),
        DETAIL_URL: _fetch_result(DETAIL_URL, _detail_html("2026-11-20")),
    }
    manifest_path = _install_crawl_env(monkeypatch, tmp_path, responses, calls)
    _seed_downloaded_item(manifest_path, tmp_path)

    assert crawl_notices.run("since", since_date=date(2026, 12, 1)) == 0
    assert crawl_notices.run("since", since_date=date(2026, 12, 1)) == 0

    # 第二次同步日期未再前进，只请求列表页，不会重复抓取详情。
    assert calls == [LIST_URL, DETAIL_URL, LIST_URL]
    item = _manifest_item(manifest_path, DETAIL_URL)
    assert item["publish_date"] == "2026-12-04"
    assert item["listing_date"] == "2026-12-04"
    assert _status(tmp_path)["changed_urls"] == []


def test_incremental_sync_skips_unchanged_old_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    responses = {
        LIST_URL: _fetch_result(LIST_URL, _listing_html("2026-12-01")),
    }
    manifest_path = _install_crawl_env(monkeypatch, tmp_path, responses, calls)
    _write_manifest(manifest_path, [_existing_item()])

    assert crawl_notices.run("since", since_date=date(2026, 12, 1)) == 0

    assert calls == [LIST_URL]
    assert _status(tmp_path)["changed_urls"] == []
    item = _manifest_item(manifest_path, DETAIL_URL)
    assert item["publish_date"] == "2026-12-01"


def test_build_seeds_since_includes_student_zone_guide_seed() -> None:
    class _NoopFetcher:
        def fetch(self, _url: str) -> Any:
            raise AssertionError("仅启用 jwc 时不应抓取首页")

    logger = logging.getLogger("crawl_notices")
    seeds = crawl_notices._build_seeds(
        "since",
        _NoopFetcher(),  # type: ignore[arg-type]
        logger,
        portals=["jwc"],
    )
    guide_seeds = [seed for seed in seeds if seed.url == crawl_notices.JWC_GUIDE_LIST]
    assert len(guide_seeds) == 1
    assert guide_seeds[0].notice_type == "guide"
    assert guide_seeds[0].max_pages == 2


def test_matches_guide_includes_handbook_and_gpa_and_filters_forms() -> None:
    assert crawl_notices._matches_notice_type(
        "浙江财经大学学分绩点计算方法(含盖章版）",
        "guide",
        (),
    )
    assert crawl_notices._matches_notice_type(
        "浙江财经大学通识课程学生手册",
        "guide",
        (),
    )
    assert not crawl_notices._matches_notice_type(
        "在读证明模板(中英)",
        "guide",
        (),
    )
    assert not crawl_notices._matches_notice_type(
        "浙江财经大学课程缓考申请表（2015版）",
        "guide",
        (),
    )


def test_incremental_sync_discovers_recent_guide_after_pinned_older_items(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guide_list_url = crawl_notices.JWC_GUIDE_LIST
    guide_page2_url = "https://jwc.zufe.edu.cn/fwzq/xszq/3.htm"
    pinned_old_url = "https://jwc.zufe.edu.cn/info/1051/7136.htm"
    recent_flow_url = (
        "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=8401"
    )
    old_flow_url = (
        "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=1373"
    )
    page1_html = f"""
    <html><body>
      <ul class="news-list">
        <li><a href="{pinned_old_url}">缓考申请注意事项 2025-03-05</a></li>
        <li><a href="{recent_flow_url}">浙江财经大学本科生准入申请流程 2026-12-07</a></li>
        <li><a href="{old_flow_url}">浙江财经大学课程成绩复核流程 2026-09-10</a></li>
      </ul>
      <a href="{guide_page2_url}">下一页</a>
    </body></html>
    """
    page2_html = """
    <html><body>
      <ul class="news-list">
        <li><a href="/info/1058/1382.htm">学校更名证明 2020-07-15</a></li>
      </ul>
    </body></html>
    """
    detail_html = """
    <html><head><title>浙江财经大学本科生准入申请流程</title></head>
    <body>
      <div id="vsb_content">
        <p>发布日期：2026-12-07</p>
        <p>学生登录教务系统提交准入申请，学院完成审核后报教务处备案。</p>
      </div>
    </body></html>
    """
    calls: list[str] = []
    responses = {
        guide_list_url: _fetch_result(guide_list_url, page1_html),
        guide_page2_url: _fetch_result(guide_page2_url, page2_html),
        recent_flow_url: _fetch_result(recent_flow_url, detail_html),
    }
    manifest_path = _install_crawl_env(monkeypatch, tmp_path, responses, calls)
    monkeypatch.setattr(
        crawl_notices,
        "_build_seeds",
        lambda *_args, **_kwargs: [
            ListingSeed("jwc", "学生专区", guide_list_url, notice_type="guide", max_pages=2)
        ],
    )

    assert crawl_notices.run("since", since_date=date(2026, 12, 1)) == 0

    assert recent_flow_url in calls
    assert pinned_old_url not in calls
    assert old_flow_url not in calls
    item = _manifest_item(manifest_path, recent_flow_url)
    assert item["notice_type"] == "guide"
    assert item["publish_date"] == "2026-12-07"
    assert _status(tmp_path)["changed_urls"] == [recent_flow_url]
