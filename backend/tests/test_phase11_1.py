"""Phase 11.1：北京时间调度、同步执行历史与校历图片链路修复。"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import (
    get_current_user,
    get_llm_clients,
    get_notice_sync_service,
)
from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.main import create_app
from app.models import Base, NoticeSnapshot, PolicyDocument, PolicyRelation, User
from app.services.ingestion import ingestor
from app.services.ingestion.image_notices import ImageNoticeStats
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.notice_sync import (
    NoticeSyncService,
    NoticeSyncState,
    next_scheduled_at,
)
from app.services.llm import EmbeddingOutcome
from app.services.llm.client import CallMetadata

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SHANGHAI = ZoneInfo("Asia/Shanghai")
CALENDAR_URL = "https://jwc.zufe.edu.cn/info/calendar-2026.htm"
CALENDAR_IMAGE = "https://jwc.zufe.edu.cn/_upload/article/images/calendar.jpg"


@lru_cache(maxsize=1)
def _crawl_notices_module() -> ModuleType:
    return _load_script_module("phase111_crawl_notices", "crawl_notices.py")


@lru_cache(maxsize=1)
def _crawl_policies_module() -> ModuleType:
    return _load_script_module("phase111_crawl_policies", "crawl_policies.py")


def _load_script_module(name: str, filename: str) -> ModuleType:
    module_path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_next_scheduled_at_uses_shanghai_time(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.ingestion import notice_sync

    monkeypatch.setattr(notice_sync.settings, "notice_sync_hour", 2)
    before_hour = datetime(2026, 12, 4, 1, 30, tzinfo=SHANGHAI)
    assert next_scheduled_at(before_hour) == datetime(2026, 12, 4, 2, 0, tzinfo=SHANGHAI)

    after_hour = datetime(2026, 12, 4, 3, 0, tzinfo=SHANGHAI)
    assert next_scheduled_at(after_hour) == datetime(2026, 12, 5, 2, 0, tzinfo=SHANGHAI)

    # UTC 16:30 已是北京时间次日 00:30，必须按上海日期排到当天 02:00。
    utc_now = datetime(2026, 12, 3, 16, 30, tzinfo=UTC)
    assert next_scheduled_at(utc_now) == datetime(2026, 12, 4, 2, 0, tzinfo=SHANGHAI)


def test_old_sync_state_file_reads_with_defaults(tmp_path: Path) -> None:
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps(
            {
                "last_sync_at": "2026-12-03T08:00:00+00:00",
                "last_success_date": "2026-12-03",
                "added_count": 2,
                "updated_count": 1,
            }
        ),
        encoding="utf-8",
    )
    service = NoticeSyncService(
        state_path=state_path,
        manifest_path=tmp_path / "notices_manifest.json",
        crawl_status_path=tmp_path / "crawl_status.json",
        project_root=tmp_path,
    )
    state = service.read_state()
    assert state.added_count == 2
    # 旧状态文件没有认证水位线字段时应兼容为 None。
    assert state.last_auth_success_date is None
    assert state.last_trigger is None
    assert state.last_scheduled_at is None
    assert state.last_scheduled_status is None
    assert state.recent_runs == []


def test_notice_cache_refetch_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crawl = _crawl_notices_module()
    monkeypatch.setattr(crawl, "PROJECT_ROOT", tmp_path)
    raw_path = tmp_path / "raw" / "notice.html"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_text("<html></html>", encoding="utf-8")

    long_content = "第一学期9月7日开学，考试安排以教务处通知为准。" * 8
    base = {
        "download_status": "downloaded",
        "file_path": "raw/notice.html",
        "title": "2026-2027学年校历",
        "notice_type": "notice",
        "content": long_content,
        "attachment_links": [{"name": "配图", "url": CALENDAR_IMAGE}],
    }
    # 普通通知正文完整即可断点跳过，不要求图片附件。
    assert crawl._already_downloaded(base) is True
    assert crawl._already_downloaded({**base, "attachment_links": []}) is True

    calendar = {**base, "notice_type": "calendar"}
    # 校历正文完整且含图片时可断点跳过。
    assert crawl._already_downloaded(calendar) is True
    # 校历正文过短、为空、重复标题、占位文本或缺少图片时重抓。
    assert crawl._already_downloaded({**calendar, "content": "校历" * 10}) is False
    assert crawl._already_downloaded({**calendar, "content": ""}) is False
    assert crawl._already_downloaded({**calendar, "content": base["title"]}) is False
    assert crawl._already_downloaded({**calendar, "content": "正文暂未采集"}) is False
    assert (
        crawl._already_downloaded({**calendar, "content": "正文以图片或附件形式发布"})
        is False
    )
    assert crawl._already_downloaded({**calendar, "attachment_links": []}) is False

    # 普通通知正文异常仍重抓。
    assert crawl._already_downloaded({**base, "content": ""}) is False
    assert crawl._already_downloaded({**base, "content": base["title"]}) is False
    assert crawl._already_downloaded({**base, "content": "正文暂未采集"}) is False


def test_image_extraction_supports_lazy_load_attributes() -> None:
    crawl = _crawl_notices_module()
    html = (
        '<html><body><div id="vsb_content">'
        '<img orisrc="/_upload/calendar-origin.jpg" src="/_upload/blank.gif" alt="校历">'
        '<img data-original="/_upload/calendar-lazy.png" alt="校历懒加载">'
        '<img vurl="/_upload/calendar-vurl.webp" alt="校历vurl">'
        "</div></body></html>"
    ).encode()
    links = crawl._extract_attachment_urls(
        html,
        "https://jwc.zufe.edu.cn/info/calendar.htm",
        notice_type="calendar",
    )
    urls = {link["url"] for link in links}
    assert {
        "https://jwc.zufe.edu.cn/_upload/calendar-origin.jpg",
        "https://jwc.zufe.edu.cn/_upload/calendar-lazy.png",
        "https://jwc.zufe.edu.cn/_upload/calendar-vurl.webp",
    } <= urls


def test_policy_manifest_does_not_duplicate_non_html_attachment_url() -> None:
    crawl = _crawl_policies_module()
    candidate = crawl.Candidate(
        url="https://open.zufe.edu.cn/_upload/policy.pdf",
        title="浙江财经大学测试管理办法",
        portal="open",
        category="本科生管理类",
        kind="pdf",
        listing_date=None,
        discovered_from="https://open.zufe.edu.cn/info/list.htm",
    )
    item = crawl._build_manifest_item(
        candidate,
        SimpleNamespace(
            status_code=200,
            fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
            content_type="application/pdf",
        ),
        SimpleNamespace(
            ok=False,
            text="",
            parse_error=None,
            file_type="pdf",
            content_hash=None,
        ),
        None,
    )
    assert item["source_url"] == candidate.url
    assert item["attachment_url"] is None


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


def _calendar_item(content: str) -> dict[str, Any]:
    return {
        "title": "浙江财经大学2026-2027学年校历",
        "source_portal": "jwc",
        "notice_type": "calendar",
        "source_url": CALENDAR_URL,
        "publish_date": "2026-04-24",
        "fetched_at": "2026-12-04T08:00:00+08:00",
        "content": content,
        "attachment_links": [{"name": "校历原图", "url": CALENDAR_IMAGE}],
        "is_expired": False,
    }


def _existing_calendar(content: str) -> NoticeSnapshot:
    return NoticeSnapshot(
        title="浙江财经大学2026-2027学年校历",
        source_portal="jwc",
        notice_type="calendar",
        source_url=CALENDAR_URL,
        publish_date=date(2026, 4, 24),
        fetched_at=datetime(2026, 12, 3, tzinfo=UTC),
        content=content,
        attachment_links=[{"name": "校历原图", "url": CALENDAR_IMAGE}],
        is_expired=False,
        embedding=None,
    )


@pytest.mark.asyncio
async def test_ingest_preserves_transcribed_calendar_content(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcribed = "2026-2027学年校历：" + "第一学期9月7日开学，考试安排以教务处通知为准。" * 8
    calls: list[str] = []

    async def fake_transcribe(
        title: str,
        attachment_links: list[Any],
        project_root: Path,
    ) -> str:
        calls.append(title)
        return "不应覆盖已转写正文的新结果"

    monkeypatch.setattr(ingestor, "_transcribe_image_notice", fake_transcribe)

    async with full_db() as session:
        session.add(_existing_calendar(transcribed))
        await session.commit()

    manifest_path = tmp_path / "notices_manifest.json"
    write_manifest_json(manifest_path, [_calendar_item("2026-2027学年校历")])
    async with full_db() as session:
        stats = await ingestor.ingest_corpus(
            session,
            notices_manifest=manifest_path,
            project_root=tmp_path,
        )
        await session.commit()
        notice = await session.scalar(
            select(NoticeSnapshot).where(NoticeSnapshot.source_url == CALENDAR_URL)
        )

    assert calls == []
    assert stats.notices_updated == 1
    assert notice is not None
    assert notice.content == transcribed


@pytest.mark.asyncio
async def test_ingest_still_transcribes_short_existing_content(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def fake_transcribe(
        title: str,
        attachment_links: list[Any],
        project_root: Path,
    ) -> str:
        calls.append(title)
        return "图片转写后的完整校历正文：" + "第一学期9月7日开学。" * 10

    monkeypatch.setattr(ingestor, "_transcribe_image_notice", fake_transcribe)
    async with full_db() as session:
        session.add(_existing_calendar("2026-2027学年校历"))
        await session.commit()

    manifest_path = tmp_path / "notices_manifest.json"
    write_manifest_json(manifest_path, [_calendar_item("2026-2027学年校历")])
    async with full_db() as session:
        await ingestor.ingest_corpus(
            session,
            notices_manifest=manifest_path,
            project_root=tmp_path,
        )
        await session.commit()
        notice = await session.scalar(
            select(NoticeSnapshot).where(NoticeSnapshot.source_url == CALENDAR_URL)
        )

    assert calls == ["浙江财经大学2026-2027学年校历"]
    assert notice is not None
    assert notice.content.startswith("图片转写后的完整校历正文")


class _FakeBM25:
    def __init__(self) -> None:
        self.rebuild_calls = 0

    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        self.rebuild_calls += 1


@pytest.mark.asyncio
async def test_notice_sync_records_trigger_and_recent_runs(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.ingestion import notice_sync

    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    fake_bm25 = _FakeBM25()
    monkeypatch.setattr(notice_sync, "bm25_index", fake_bm25)

    manifest_path = tmp_path / "notices_manifest.json"
    state_path = tmp_path / "notice_sync_state.json"
    status_path = tmp_path / "crawl_status.json"

    async def runner(mode: str, since_days: int | None) -> str:
        write_manifest_json(
            manifest_path,
            [
                {
                    "title": "关于本学期选课安排的通知",
                    "source_portal": "zufe",
                    "notice_type": "notice",
                    "source_url": "https://www.zufe.edu.cn/info/notice-1.htm",
                    "publish_date": "2026-10-01",
                    "fetched_at": "2026-12-04T08:00:00+08:00",
                    "content": "本学期选课安排正文。",
                    "attachment_links": [],
                    "is_expired": False,
                }
            ],
        )
        status_path.write_text("{}", encoding="utf-8")
        return ""

    service = NoticeSyncService(
        runner=runner,
        state_path=state_path,
        manifest_path=manifest_path,
        crawl_status_path=status_path,
        project_root=tmp_path,
    )

    async with full_db() as session:
        first = await service.run(
            session,
            mode="incremental",
            since_days=2,
            trigger="scheduled",
        )
    assert first.state.last_trigger == "scheduled"
    assert first.state.last_scheduled_status == "success"
    assert first.state.last_scheduled_at == first.state.recent_runs[0]["ran_at"]
    assert first.state.last_success_date == datetime.now(SHANGHAI).date().isoformat()

    async with full_db() as session:
        second = await service.run(
            session,
            mode="incremental",
            since_days=2,
            trigger="startup",
        )
    assert second.state.last_trigger == "startup"
    assert second.state.last_scheduled_status == "success"
    assert [run["trigger"] for run in second.state.recent_runs] == [
        "startup",
        "scheduled",
    ]
    assert all(run["status"] == "success" for run in second.state.recent_runs)
    assert fake_bm25.rebuild_calls == 2


def _user(role: str = "admin") -> User:
    return User(
        id=1,
        username="phase111",
        password_hash="not-used",
        role=role,
        grade=None,
        student_type="本科生",
    )


async def _seed_admin_data(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, int]:
    async with factory() as session:
        new_document = PolicyDocument(
            title="浙江财经大学测试管理办法（2026版）",
            doc_number="浙财大〔2026〕1号",
            source_portal="open",
            status="effective",
            issue_date=date(2026, 1, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="1" * 64,
        )
        old_document = PolicyDocument(
            title="浙江财经大学测试管理办法（2020版）",
            doc_number="浙财大〔2020〕1号",
            source_portal="open",
            status="repealed",
            issue_date=date(2020, 1, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="2" * 64,
        )
        notice = NoticeSnapshot(
            title="浙江财经大学2026-2027学年校历",
            source_portal="jwc",
            notice_type="calendar",
            source_url=CALENDAR_URL,
            publish_date=date(2026, 4, 24),
            fetched_at=datetime(2026, 12, 3, tzinfo=UTC),
            content="2026-2027学年校历",
            attachment_links=[{"name": "校历原图", "url": CALENDAR_IMAGE}],
            is_expired=False,
            embedding=None,
        )
        session.add_all([new_document, old_document, notice])
        await session.flush()
        relation = PolicyRelation(
            new_doc_id=new_document.id,
            old_doc_id=old_document.id,
            relation_type="repeals",
            evidence_clause="原办法同时废止。",
        )
        session.add(relation)
        await session.commit()
        return {
            "new": new_document.id,
            "old": old_document.id,
            "relation": relation.id,
            "notice": notice.id,
        }


class _FakeDeepSeek:
    is_configured = True


class _FakeEmbedding:
    is_configured = True

    async def embed_texts(
        self,
        texts: list[str],
        *,
        batch_size: int = 16,
    ) -> EmbeddingOutcome:
        return EmbeddingOutcome(
            vectors=[[0.1, 0.2, 0.3, 0.4] for _ in texts],
            metadata=CallMetadata(
                provider="zhipu",
                model="fake-embedding",
                prompt_tokens=len(texts),
            ),
        )


class _FakeSyncService:
    is_running = False

    def auth_state_exists(self) -> bool:
        return True

    def read_state(self) -> NoticeSyncState:
        return NoticeSyncState(
            last_sync_at="2026-12-04T00:00:00+00:00",
            last_success_date="2026-12-04",
            last_trigger="scheduled",
            last_scheduled_at="2026-12-04T02:00:00+08:00",
            last_scheduled_status="success",
            recent_runs=[
                {
                    "ran_at": "2026-12-04T02:00:00+08:00",
                    "trigger": "scheduled",
                    "mode": "incremental",
                    "added_count": 3,
                    "updated_count": 1,
                    "image_updated_count": 1,
                    "elapsed_seconds": 12.5,
                    "status": "success",
                    "error": None,
                }
            ],
        )


@asynccontextmanager
async def _api_client(
    factory: async_sessionmaker[AsyncSession],
    *,
    user: User,
    clients: Any = None,
    sync_service: Any = None,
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
    app.dependency_overrides[get_current_user] = lambda: user
    if clients is not None:
        app.dependency_overrides[get_llm_clients] = lambda: clients
    if sync_service is not None:
        app.dependency_overrides[get_notice_sync_service] = lambda: sync_service
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_sync_status_exposes_schedule_and_history(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with _api_client(
        full_db,
        user=_user(),
        sync_service=_FakeSyncService(),
    ) as client:
        response = await client.get("/api/v1/admin/notices/sync-status")

    assert response.status_code == 200
    body = response.json()
    assert body["sync_hour"] == 2
    assert body["next_scheduled_at"]
    assert body["last_trigger"] == "scheduled"
    assert body["last_scheduled_status"] == "success"
    assert body["recent_runs"][0]["trigger"] == "scheduled"
    assert body["recent_runs"][0]["image_updated_count"] == 1


@pytest.mark.asyncio
async def test_admin_policy_relation_list_and_delete(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_admin_data(full_db)
    fake_bm25 = _FakeBM25()
    monkeypatch.setattr(admin_module, "bm25_index", fake_bm25)

    async with _api_client(full_db, user=_user()) as client:
        listing = await client.get("/api/v1/admin/policy-relations")
        assert listing.status_code == 200
        body = listing.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["new_doc_id"] == ids["new"]
        assert item["new_status"] == "effective"
        assert item["new_issue_date"] == "2026-01-01"
        assert item["old_status"] == "repealed"
        assert item["old_issue_date"] == "2020-01-01"

        deleted = await client.delete(
            f"/api/v1/admin/policy-relations/{ids['relation']}"
        )
        assert deleted.status_code == 204
        missing = await client.delete(
            f"/api/v1/admin/policy-relations/{ids['relation']}"
        )
        assert missing.status_code == 404

    assert fake_bm25.rebuild_calls == 1


@pytest.mark.asyncio
async def test_admin_parse_image_updates_content_and_index(
    full_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed_admin_data(full_db)
    fake_bm25 = _FakeBM25()
    monkeypatch.setattr(admin_module, "bm25_index", fake_bm25)

    async def fake_parse_image_notices(
        session: AsyncSession,
        *,
        client: Any,
        notice_ids: list[int],
        force: bool,
        base_dir: Path | None = None,
        allowed_dir: Path | None = None,
        allow_local: bool = True,
    ) -> ImageNoticeStats:
        assert notice_ids == [ids["notice"]]
        assert force is True
        assert allow_local is False
        notice = await session.get(NoticeSnapshot, ids["notice"])
        assert notice is not None
        notice.content = (
            "2026-2027学年校历：第一学期9月7日开学，"
            "期末考试安排在2027年1月，具体以教务处通知为准。"
        )
        notice.embedding = None
        return ImageNoticeStats(
            candidates=1,
            processed=1,
            updated=1,
            updated_ids=[ids["notice"]],
        )

    monkeypatch.setattr(admin_module, "parse_image_notices", fake_parse_image_notices)
    clients = SimpleNamespace(deepseek=_FakeDeepSeek(), embedding=_FakeEmbedding())

    async with _api_client(full_db, user=_user(), clients=clients) as client:
        response = await client.post(
            f"/api/v1/admin/notices/{ids['notice']}/parse-image"
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["updated"] is True
    assert body["notice"]["content"].startswith("2026-2027学年校历：第一学期")
    assert body["warnings"] == []
    assert fake_bm25.rebuild_calls == 1
