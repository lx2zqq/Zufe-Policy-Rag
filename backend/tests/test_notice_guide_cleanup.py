"""Phase 2 数据收敛：指南转置顶通知、陈旧模板归档与规则绑定回归。"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.services.policy_assistance.seed_loader import _bind_notice_source

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "fix_notice_guides.py"
SEED_PATH = (
    REPO_ROOT
    / "backend"
    / "app"
    / "services"
    / "policy_assistance"
    / "seeds"
    / "defer_exam.json"
)
KEEP_URLS = (
    "https://jwc.zufe.edu.cn/info/1051/7136.htm",
    "https://jwc.zufe.edu.cn/info/1058/1383.htm",
    "https://jwc.zufe.edu.cn/info/1058/1386.htm",
)
EXPIRE_URLS = (
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=1373",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1339",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1340",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1345",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=1376",
)


@lru_cache(maxsize=1)
def _cleanup_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("fix_notice_guides", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 fix_notice_guides.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest_asyncio.fixture
async def notice_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[NoticeSnapshot.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _guide_item(url: str, title: str) -> dict[str, Any]:
    return {
        "title": title,
        "source_portal": "jwc",
        "notice_type": "guide",
        "source_url": url,
        "publish_date": "2020-01-01",
        "fetched_at": "2026-12-02T12:16:09+00:00",
        "content": f"{title}正文。",
        "attachment_links": [],
        "is_expired": False,
    }


def _seed_manifest(path: Path) -> list[dict[str, Any]]:
    items = [
        *[_guide_item(url, f"长期说明{index}") for index, url in enumerate(KEEP_URLS)],
        *[_guide_item(url, f"陈旧模板{index}") for index, url in enumerate(EXPIRE_URLS)],
        {
            **_guide_item("https://jwc.zufe.edu.cn/info/other.htm", "普通通知"),
            "notice_type": "notice",
        },
    ]
    path.write_text(
        json.dumps(
            {
                "items": items,
                "generated_at": "2026-12-04T00:00:00+00:00",
                "mode": "full",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return items


@pytest.mark.asyncio
async def test_guide_cleanup_script_is_idempotent(
    notice_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    cleanup = _cleanup_module()
    manifest_path = tmp_path / "notices_manifest.json"
    items = _seed_manifest(manifest_path)

    async with notice_db() as session:
        for item in items:
            session.add(
                NoticeSnapshot(
                    title=item["title"],
                    source_portal="jwc",
                    notice_type=item["notice_type"],
                    source_url=item["source_url"],
                    publish_date=None,
                    content=item["content"],
                    attachment_links=[],
                    is_expired=False,
                )
            )
        await session.commit()

        preview = await cleanup.apply_guide_cleanup(
            session,
            manifest_path,
            dry_run=True,
        )
        assert len(preview.db_pinned_changes) == len(KEEP_URLS)
        assert len(preview.db_expired_changes) == len(EXPIRE_URLS)
        assert preview.manifest_changes == len(KEEP_URLS) + len(EXPIRE_URLS)
        assert json.loads(manifest_path.read_text(encoding="utf-8"))["items"][0][
            "notice_type"
        ] == "guide"

        first = await cleanup.apply_guide_cleanup(session, manifest_path)
        assert len(first.db_pinned_changes) == len(KEEP_URLS)
        assert len(first.db_expired_changes) == len(EXPIRE_URLS)
        assert first.manifest_changes == len(KEEP_URLS) + len(EXPIRE_URLS)
        assert not first.db_missing
        assert not first.manifest_missing

        second = await cleanup.apply_guide_cleanup(session, manifest_path)
        assert not second.db_pinned_changes
        assert not second.db_expired_changes
        assert second.manifest_changes == 0

        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert payload["generated_at"] == "2026-12-04T00:00:00+00:00"
        assert payload["mode"] == "full"
        by_url = {item["source_url"]: item for item in payload["items"]}
        for url in KEEP_URLS:
            assert by_url[url]["notice_type"] == "notice"
            assert by_url[url]["is_pinned"] is False
            assert by_url[url]["keep_forever"] is True
            assert by_url[url]["is_expired"] is False
        for url in EXPIRE_URLS:
            assert by_url[url]["is_expired"] is True
            assert by_url[url]["is_expired_override"] is True
        assert by_url["https://jwc.zufe.edu.cn/info/other.htm"]["notice_type"] == "notice"

        rows = list(
            await session.scalars(select(NoticeSnapshot).order_by(NoticeSnapshot.id))
        )
        rows_by_url = {row.source_url: row for row in rows}
        for url in KEEP_URLS:
            notice = rows_by_url[url]
            assert notice.notice_type == "notice"
            assert notice.is_pinned is False
            assert notice.keep_forever is True
            assert notice.is_expired is False
        for url in EXPIRE_URLS:
            notice = rows_by_url[url]
            assert notice.is_expired is True
            assert notice.is_expired_override is True


@pytest.mark.asyncio
async def test_defer_exam_rule_still_binds_migrated_notice(
    notice_db: async_sessionmaker[AsyncSession],
) -> None:
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    notice_source = next(
        source for source in seed["sources"] if source["source_key"] == "notice_7136"
    )
    assert "notice_type" not in (notice_source.get("bind_hint") or {})

    async with notice_db() as session:
        session.add(
            NoticeSnapshot(
                title="缓考申请注意事项",
                source_portal="jwc",
                notice_type="notice",
                source_url="https://jwc.zufe.edu.cn/info/1051/7136.htm",
                content="缓考申请注意事项正文。",
                attachment_links=[],
                is_expired=False,
                is_pinned=True,
            )
        )
        await session.commit()

        bound, error = await _bind_notice_source(session, notice_source)
        assert error is None
        assert bound["notice_id"] is not None
        assert bound["title"] == "缓考申请注意事项"
