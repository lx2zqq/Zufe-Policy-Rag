"""Phase 14.2：通知同步变更明细、抓取时间排序与未分类政策筛选。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.models.policy import PolicyDocument
from app.services.ingestion import notice_sync
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.notice_sync import NoticeSyncService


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

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


class _FakeBM25:
    async def rebuild_from_db(self, _session: AsyncSession) -> None:
        return None


def _notice_item(
    title: str,
    source_url: str,
    publish_date: str,
    content: str,
) -> dict[str, object]:
    return {
        "title": title,
        "source_portal": "zufe",
        "notice_type": "notice",
        "source_url": source_url,
        "publish_date": publish_date,
        # SQLite 会丢弃时区偏移，用 UTC 表示保证二次运行能正确判定“未变化”。
        "fetched_at": "2026-12-04T08:00:00+00:00",
        "content": content,
        "attachment_links": [],
        "is_expired": False,
    }


@pytest.mark.asyncio
async def test_notice_sync_persists_change_details(
    full_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notice_sync.settings, "deepseek_api_key", "")
    monkeypatch.setattr(notice_sync.settings, "zhipu_api_key", "")
    monkeypatch.setattr(notice_sync, "bm25_index", _FakeBM25())

    manifest_path = tmp_path / "notices_manifest.json"
    state_path = tmp_path / "notice_sync_state.json"
    status_path = tmp_path / "crawl_status.json"
    items = [
        _notice_item(
            "关于本学期选课安排的通知",
            "https://www.zufe.edu.cn/info/notice-1.htm",
            "2026-10-01",
            "第一条 本学期选课安排。",
        ),
        _notice_item(
            "关于期末考试安排的通知",
            "https://www.zufe.edu.cn/info/notice-2.htm",
            "2026-10-02",
            "第一条 期末考试安排。",
        ),
    ]

    async def runner(mode: str, since_days: int | None) -> str:
        write_manifest_json(manifest_path, items)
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
        first = await service.run(session, mode="incremental", since_days=2)
    assert first.added_count == 2

    first_run = first.state.recent_runs[0]
    assert [item["title"] for item in first_run["added_items"]] == [
        "关于本学期选课安排的通知",
        "关于期末考试安排的通知",
    ]
    assert first_run["updated_items"] == []
    added_item = first_run["added_items"][0]
    assert added_item["source_portal"] == "zufe"
    assert added_item["notice_type"] == "notice"
    assert added_item["publish_date"] == "2026-10-01"
    assert added_item["is_expired"] is False
    assert added_item["source_url"].endswith("notice-1.htm")

    # 仅修改第二条通知正文，应只出现在 updated_items 中。
    items[1]["content"] = "第一条 期末考试安排已更新。"
    async with full_db() as session:
        second = await service.run(session, mode="incremental", since_days=2)
    assert second.added_count == 0
    assert second.updated_count == 1

    second_run = second.state.recent_runs[0]
    assert second_run["added_items"] == []
    assert [item["title"] for item in second_run["updated_items"]] == [
        "关于期末考试安排的通知"
    ]
    assert second_run["updated_items"][0]["id"] == first_run["added_items"][1]["id"]

    payload = json.loads(state_path.read_text(encoding="utf-8"))
    assert payload["recent_runs"][0]["updated_items"][0]["title"] == (
        "关于期末考试安排的通知"
    )


def test_recent_runs_without_change_details_are_backward_compatible(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps(
            {
                "last_sync_at": "2026-12-04T00:00:00+00:00",
                "recent_runs": [
                    {
                        "ran_at": "2026-12-04T02:00:00+08:00",
                        "trigger": "scheduled",
                        "mode": "incremental",
                        "added_count": 1,
                        "updated_count": 0,
                        "image_updated_count": 0,
                        "elapsed_seconds": 1.5,
                        "status": "success",
                        "error": None,
                    }
                ],
            },
            ensure_ascii=False,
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

    assert state.recent_runs[0]["added_items"] == []
    assert state.recent_runs[0]["updated_items"] == []


def _snapshot(
    title: str,
    source_url: str,
    publish_date: date,
    fetched_at: datetime,
) -> NoticeSnapshot:
    return NoticeSnapshot(
        title=title,
        source_portal="zufe",
        notice_type="notice",
        source_url=source_url,
        publish_date=publish_date,
        fetched_at=fetched_at,
        content=f"{title}正文。",
        attachment_links=[],
        is_expired=False,
        is_pinned=False,
        embedding=None,
    )


@pytest.mark.asyncio
async def test_notices_sort_by_fetched_at(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        session.add_all(
            [
                _snapshot(
                    "通知A",
                    "https://www.zufe.edu.cn/info/a.htm",
                    date(2026, 12, 1),
                    datetime(2026, 1, 1, tzinfo=UTC),
                ),
                _snapshot(
                    "通知B",
                    "https://www.zufe.edu.cn/info/b.htm",
                    date(2026, 10, 1),
                    datetime(2026, 3, 1, tzinfo=UTC),
                ),
                _snapshot(
                    "通知C",
                    "https://www.zufe.edu.cn/info/c.htm",
                    date(2026, 11, 1),
                    datetime(2026, 2, 1, tzinfo=UTC),
                ),
            ]
        )
        await session.commit()

    async with _api_client(full_db) as client:
        fetched = await client.get(
            "/api/v1/notices",
            params={
                "sort_by": "fetched_at",
                "only_active": "false",
                "semester_only": "false",
            },
        )
        published = await client.get(
            "/api/v1/notices",
            params={"only_active": "false", "semester_only": "false"},
        )

    assert fetched.status_code == 200
    assert [item["title"] for item in fetched.json()["items"]] == [
        "通知B",
        "通知C",
        "通知A",
    ]
    assert published.status_code == 200
    assert [item["title"] for item in published.json()["items"]] == [
        "通知A",
        "通知C",
        "通知B",
    ]


def _policy(title: str, category: str | None, content_hash: str) -> PolicyDocument:
    return PolicyDocument(
        title=title,
        doc_number=None,
        source_portal="open",
        category=category,
        status="effective",
        applicable_grades=["all"],
        applicable_student_types=["本科生"],
        content_hash=content_hash,
    )


@pytest.mark.asyncio
async def test_policies_uncategorized_filter(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        session.add_all(
            [
                _policy("未分类空值", None, "a" * 64),
                _policy("未分类空串", "", "b" * 64),
                _policy("奖学金政策", "奖学金", "c" * 64),
            ]
        )
        await session.commit()

    async with _api_client(full_db) as client:
        uncategorized = await client.get(
            "/api/v1/policies", params={"uncategorized": "true"}
        )
        with_category = await client.get(
            "/api/v1/policies",
            params={"uncategorized": "true", "category": "奖学金"},
        )
        categorized = await client.get(
            "/api/v1/policies", params={"category": "奖学金"}
        )

    assert uncategorized.status_code == 200
    assert {item["title"] for item in uncategorized.json()["items"]} == {
        "未分类空值",
        "未分类空串",
    }
    # uncategorized 优先于 category，避免筛选条件互相抵消。
    assert with_category.status_code == 200
    assert {item["title"] for item in with_category.json()["items"]} == {
        "未分类空值",
        "未分类空串",
    }
    assert categorized.status_code == 200
    assert [item["title"] for item in categorized.json()["items"]] == ["奖学金政策"]
