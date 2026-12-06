"""Phase 15.1：通知删除拉黑、来源编辑与爬虫栏目过滤/真增量同步。"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.v1 import admin as admin_api
from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeChunk, NoticeSnapshot, ProcessChecklist
from app.models.user import User
from app.schemas.admin import NoticeUpdateRequest
from app.services.ingestion import notice_blocklist, notice_sync
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.notice_sync import NoticeSyncService

SCRIPTS_ROOT = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import crawl_notices  # noqa: E402
from _crawl_common import extract_links  # noqa: E402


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
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    admin = User(
        id=1,
        username="phase151",
        password_hash="not-used",
        role="admin",
        grade=None,
        student_type="本科生",
    )

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: admin
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


class _FakeBM25:
    def __init__(self) -> None:
        self.calls = 0

    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        self.calls += 1


def _snapshot(
    title: str,
    source_url: str,
    *,
    publish_date: date = date(2026, 10, 1),
    content: str | None = None,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="zufe",
        notice_type="notice",
        source_url=source_url,
        publish_date=publish_date,
        fetched_at=datetime(2026, 12, 4, tzinfo=UTC),
        content=content or f"{title}正文。",
        attachment_links=[],
        is_expired=False,
        is_pinned=False,
        embedding=None,
    )


def _notice_item(title: str, source_url: str) -> dict[str, object]:
    return {
        "title": title,
        "source_portal": "zufe",
        "notice_type": "notice",
        "source_url": source_url,
        "publish_date": "2026-10-01",
        "fetched_at": "2026-12-04T08:00:00+00:00",
        "content": f"{title}正文，第一条测试内容。",
        "attachment_links": [],
        "is_expired": False,
    }


@pytest.mark.asyncio
async def test_delete_notice_cascades_blacklists_and_removes_manifest(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(admin_api, "bm25_index", _FakeBM25())
    deleted_url = "https://www.zufe.edu.cn/info/delete-me.htm"
    kept_url = "https://www.zufe.edu.cn/info/keep-me.htm"
    manifest_path = tmp_path / "manifests" / "notices_manifest.json"
    write_manifest_json(
        manifest_path,
        [
            {"title": "待删除通知", "source_url": deleted_url},
            {"title": "保留通知", "source_url": kept_url},
        ],
    )

    async with full_db() as session:
        notice = _snapshot("待删除通知", deleted_url)
        session.add(notice)
        await session.flush()
        notice_id = notice.id
        session.add_all(
            [
                NoticeChunk(notice_id=notice_id, chunk_index=0, content="切片一"),
                NoticeChunk(notice_id=notice_id, chunk_index=1, content="切片二"),
                ProcessChecklist(
                    process_name="引用该通知的流程",
                    steps_json={},
                    source_doc_ids=[],
                    source_notice_ids=[notice_id, 999],
                ),
                ProcessChecklist(
                    process_name="无关流程",
                    steps_json={},
                    source_doc_ids=[],
                    source_notice_ids=[999],
                ),
            ]
        )
        await session.commit()

    async with _api_client(full_db) as client:
        response = await client.delete(f"/api/v1/admin/notices/{notice_id}")
    assert response.status_code == 204

    async with full_db() as session:
        assert await session.get(NoticeSnapshot, notice_id) is None
        chunk_count = int(
            await session.scalar(
                select(func.count(NoticeChunk.id)).where(
                    NoticeChunk.notice_id == notice_id
                )
            )
            or 0
        )
        assert chunk_count == 0
        referenced = await session.scalar(
            select(ProcessChecklist).where(
                ProcessChecklist.process_name == "引用该通知的流程"
            )
        )
        untouched = await session.scalar(
            select(ProcessChecklist).where(
                ProcessChecklist.process_name == "无关流程"
            )
        )
    assert referenced is not None and referenced.source_notice_ids == [999]
    assert untouched is not None and untouched.source_notice_ids == [999]

    blocked_path = tmp_path / "logs" / "ignored_notice_urls.json"
    assert json.loads(blocked_path.read_text(encoding="utf-8")) == [deleted_url]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert [item["source_url"] for item in manifest["items"]] == [kept_url]

    async with _api_client(full_db) as client:
        missing = await client.delete(f"/api/v1/admin/notices/{notice_id}")
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOTICE_NOT_FOUND"


@pytest.mark.asyncio
async def test_blocklisted_notice_url_never_revives(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    blocked_url = "https://www.zufe.edu.cn/info/blocked.htm"
    allowed_url = "https://www.zufe.edu.cn/info/allowed.htm"
    notice_blocklist.add_blocked_notice_url(blocked_url)
    manifest_path = tmp_path / "notices_manifest.json"
    write_manifest_json(
        manifest_path,
        [
            _notice_item("已拉黑通知", blocked_url),
            _notice_item("正常通知", allowed_url),
        ],
    )

    async with full_db() as session:
        stats = await ingest_corpus(
            session,
            notices_manifest=manifest_path,
            project_root=tmp_path,
        )
        await session.commit()
    assert stats.notices_new == 1

    # 再次全量入库仍不会复活黑名单 URL。
    async with full_db() as session:
        await ingest_corpus(
            session,
            notices_manifest=manifest_path,
            project_root=tmp_path,
        )
        await session.commit()
        urls = list(await session.scalars(select(NoticeSnapshot.source_url)))

    assert urls == [allowed_url]


@pytest.mark.asyncio
async def test_patch_notice_source_url_validation_and_conflict(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(admin_api, "bm25_index", _FakeBM25())
    first_url = "https://www.zufe.edu.cn/info/first.htm"
    second_url = "https://www.zufe.edu.cn/info/second.htm"
    async with full_db() as session:
        first = _snapshot("第一条通知", first_url)
        second = _snapshot("第二条通知", second_url)
        session.add_all([first, second])
        await session.commit()
        first_id = first.id

    async with _api_client(full_db) as client:
        updated = await client.patch(
            f"/api/v1/admin/notices/{first_id}",
            json={"source_url": "https://www.zufe.edu.cn/info/renamed.htm"},
        )
        assert updated.status_code == 200
        assert updated.json()["notice"]["source_url"].endswith("renamed.htm")

        blank = await client.patch(
            f"/api/v1/admin/notices/{first_id}",
            json={"source_url": None},
        )
        assert blank.status_code == 422

        invalid = await client.patch(
            f"/api/v1/admin/notices/{first_id}",
            json={"source_url": "ftp://www.zufe.edu.cn/info/bad.htm"},
        )
        assert invalid.status_code == 422

        conflict = await client.patch(
            f"/api/v1/admin/notices/{first_id}",
            json={"source_url": second_url},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "NOTICE_URL_CONFLICT"

    with pytest.raises(ValidationError):
        NoticeUpdateRequest(source_url="javascript:alert(1)")


def test_extract_links_skips_navigation_and_reads_parent_dates() -> None:
    html = """
    <html><body>
      <header><a href="/info/header.htm">页头通知 2026-01-01</a></header>
      <nav class="top-nav"><a href="/info/nav.htm">导航通知 2026-02-02</a></nav>
      <div class="left-nav"><a href="/info/left.htm">左栏通知 2026-03-03</a></div>
      <div class="breadcrumb"><a href="/info/crumb.htm">面包屑 2026-04-04</a></div>
      <ul class="news-list">
        <li><a href="/info/list-a.htm">关于选课安排的通知</a><span>2026-05-05</span></li>
        <li><span>2026-06-06</span><a href="/info/list-b.htm">关于考试安排的通知</a></li>
      </ul>
      <table>
        <tr><td><a href="/info/table-a.htm">关于毕业审核的通知</a></td><td>2026-07-07</td></tr>
      </table>
      <footer><a href="/info/footer.htm">页脚 2026-08-08</a></footer>
    </body></html>
    """
    links = extract_links(
        html.encode("utf-8"),
        "https://jwc.zufe.edu.cn/tzgg/tzgg.htm",
    )
    by_url = {link.url: link for link in links}

    assert set(by_url) == {
        "https://jwc.zufe.edu.cn/info/list-a.htm",
        "https://jwc.zufe.edu.cn/info/list-b.htm",
        "https://jwc.zufe.edu.cn/info/table-a.htm",
    }
    assert by_url["https://jwc.zufe.edu.cn/info/list-a.htm"].listing_date == date(
        2026, 5, 5
    )
    assert by_url["https://jwc.zufe.edu.cn/info/list-b.htm"].listing_date == date(
        2026, 6, 6
    )
    assert by_url["https://jwc.zufe.edu.cn/info/table-a.htm"].listing_date == date(
        2026, 7, 7
    )


def test_is_detail_url_filters_column_pages() -> None:
    assert not crawl_notices._is_detail_url(
        "https://jwc.zufe.edu.cn/tzgg/tzgg/ksgll.htm",
        "jwc",
        "notice",
    )
    assert not crawl_notices._is_detail_url(
        "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026",
        "jwc",
        "notice",
    )
    assert not crawl_notices._is_detail_url(
        "https://jwc.zufe.edu.cn/jxap/xl.htm",
        "jwc",
        "calendar",
    )
    assert not crawl_notices._is_detail_url(
        (
            "https://xsgl.zufe.edu.cn/Website/Home/NewsList?"
            "A05BB00490ECD62A4B59A82AB8EFF3673F4A347BDE1DD926D1C8B869704CD075.shtml"
        ),
        "xsgl",
        "notice",
    )
    assert not crawl_notices._is_detail_url(
        "https://xsgl.zufe.edu.cn/Website/StuHelp/BZMore",
        "xsgl",
        "notice",
    )

    assert crawl_notices._is_detail_url(
        "https://jwc.zufe.edu.cn/info/1040/7992.htm",
        "jwc",
        "notice",
    )
    assert crawl_notices._is_detail_url(
        (
            "https://jwc.zufe.edu.cn/contentdt.jsp?"
            "urltype=news.NewsContentUrl&wbtreeid=1027&wbnewsid=8318"
        ),
        "jwc",
        "notice",
    )
    assert crawl_notices._is_detail_url(
        "https://jwc.zufe.edu.cn/upload/2026/notice.pdf",
        "jwc",
        "notice",
    )

    for title in (
        "考试管理类",
        "教学安排",
        "毕业论文",
        "教务管理类",
        "教学改革类",
        "专业建设类",
        "课程建设类",
        "教材建设类",
        "论文实习类",
        "实验课程类",
        "学科竞赛类",
        "综合管理类",
    ):
        assert crawl_notices._is_navigation_title(title)


@pytest.mark.asyncio
async def test_incremental_sync_uses_last_success_date_and_changed_urls(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())
    # 本用例只验证 last_success_date 推导，隔离本机可能存在的认证状态文件。
    monkeypatch.setattr(
        notice_sync,
        "resolve_auth_state_path",
        lambda: tmp_path / "missing_zufe_state.json",
    )

    manifest_path = tmp_path / "notices_manifest.json"
    state_path = tmp_path / "notice_sync_state.json"
    status_path = tmp_path / "crawl_status.json"
    old_url = "https://www.zufe.edu.cn/info/old.htm"
    new_url = "https://www.zufe.edu.cn/info/new.htm"
    state_path.write_text(
        json.dumps({"last_success_date": "2026-12-04"}),
        encoding="utf-8",
    )
    calls: list[tuple[str, int | None, date | None]] = []

    async def runner(
        mode: str,
        since_days: int | None,
        since_date: date | None,
    ) -> str:
        calls.append((mode, since_days, since_date))
        write_manifest_json(
            manifest_path,
            [
                _notice_item("旧通知", old_url),
                _notice_item("新通知", new_url),
            ],
        )
        status_path.write_text(
            json.dumps({"changed_urls": [new_url]}, ensure_ascii=False),
            encoding="utf-8",
        )
        return ""

    service = NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=manifest_path,
        crawl_status_path=status_path,
        project_root=tmp_path,
    )

    async with full_db() as session:
        result = await service.run(session, mode="incremental", since_days=2)
    assert result.added_count == 1
    assert calls == [("incremental", 2, date(2026, 12, 3))]

    async with full_db() as session:
        urls = list(await session.scalars(select(NoticeSnapshot.source_url)))
    assert urls == [new_url]

    # 调用方显式指定 since_date 时优先于 last_success_date 推导。
    async with full_db() as session:
        await service.run(
            session,
            mode="incremental",
            since_days=2,
            since_date=date(2026, 11, 20),
        )
    assert calls[-1][2] == date(2026, 11, 20)


@pytest.mark.asyncio
async def test_incremental_sync_skips_when_changed_urls_empty(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())

    async def unexpected_ingest(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("changed_urls 为空时不应重放清单")

    monkeypatch.setattr(notice_sync, "ingest_corpus", unexpected_ingest)
    manifest_path = tmp_path / "notices_manifest.json"
    state_path = tmp_path / "notice_sync_state.json"
    status_path = tmp_path / "crawl_status.json"
    state_path.write_text(
        json.dumps({"last_success_date": "2026-12-04"}),
        encoding="utf-8",
    )

    async def runner(
        mode: str,
        since_days: int | None,
        since_date: date | None,
    ) -> str:
        write_manifest_json(
            manifest_path,
            [_notice_item("旧清单通知", "https://www.zufe.edu.cn/info/stale.htm")],
        )
        status_path.write_text(
            json.dumps({"changed_urls": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        return ""

    service = NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=manifest_path,
        crawl_status_path=status_path,
        project_root=tmp_path,
    )

    async with full_db() as session:
        result = await service.run(session, mode="incremental", since_days=2)
        total = int(await session.scalar(select(func.count(NoticeSnapshot.id))) or 0)

    assert result.added_count == 0
    assert total == 0


def test_crawl_status_records_changed_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status_path = tmp_path / "crawl_notices_status.json"
    monkeypatch.setattr(crawl_notices, "AUTH_STATUS_PATH", status_path)
    changed = [
        "https://www.zufe.edu.cn/info/b.htm",
        "https://www.zufe.edu.cn/info/a.htm",
    ]

    crawl_notices._write_auth_status(
        "since-2026-12-03",
        None,
        crawl_notices.CrawlAuthState(),
        candidate_count=2,
        selected_count=2,
        changed_urls=changed,
        since_date=date(2026, 12, 3),
    )

    payload = json.loads(status_path.read_text(encoding="utf-8"))
    assert payload["since_date"] == "2026-12-03"
    assert payload["changed_urls"] == sorted(changed)
