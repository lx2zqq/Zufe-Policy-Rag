"""管理端通知刷新：调用白名单爬虫、入库并重建 BM25。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.notice import NoticeSnapshot
from app.services.ingestion.ingestor import ingest_corpus
from app.services.retrieval.bm25_index import bm25_index

PROJECT_ROOT = Path(__file__).resolve().parents[4]
NOTICE_SCRIPT = PROJECT_ROOT / "scripts" / "crawl_notices.py"
NOTICE_MANIFEST = PROJECT_ROOT / "data" / "manifests" / "notices_manifest.json"

CrawlerRunner = Callable[[str], Awaitable[str | None]]


@dataclass(slots=True)
class NoticeRefreshResult:
    mode: str
    notices_new: int
    notices_updated: int
    notices_skipped: int
    notices_failed: int
    total_notices: int
    elapsed_seconds: float
    bm25: dict[str, object]
    log_tail: str | None = None


class NoticeRefreshService:
    """爬虫执行器可注入，单元测试无需联网。"""

    def __init__(self, runner: CrawlerRunner | None = None) -> None:
        self.runner = runner or _run_default_crawler

    async def refresh(self, session: AsyncSession, *, mode: str) -> NoticeRefreshResult:
        if mode not in {"smoke", "full"}:
            raise AppError(422, "INVALID_CRAWL_MODE", "刷新模式仅支持 smoke 或 full")
        started = time.perf_counter()
        log_tail = await self.runner(mode)
        if not NOTICE_MANIFEST.exists():
            raise AppError(
                502,
                "NOTICE_MANIFEST_MISSING",
                "通知采集完成但未生成核验清单，请检查爬虫日志",
            )
        try:
            stats = await ingest_corpus(
                session,
                notices_manifest=NOTICE_MANIFEST,
                project_root=PROJECT_ROOT,
            )
            await session.commit()
        except Exception as exc:
            await session.rollback()
            raise AppError(
                502,
                "NOTICE_INGEST_FAILED",
                f"通知快照入库失败：{exc}",
            ) from exc

        await bm25_index.rebuild_from_db(session)
        total_notices = int(await session.scalar(select(func.count(NoticeSnapshot.id))) or 0)
        return NoticeRefreshResult(
            mode=mode,
            notices_new=stats.notices_new,
            notices_updated=stats.notices_updated,
            notices_skipped=stats.notices_skipped,
            notices_failed=stats.notices_failed,
            total_notices=total_notices,
            elapsed_seconds=round(time.perf_counter() - started, 3),
            bm25=bm25_index.health(),
            log_tail=log_tail[-1500:] if log_tail else None,
        )


async def _run_default_crawler(mode: str) -> str:
    return await asyncio.to_thread(_run_crawler_subprocess, mode)


def _run_crawler_subprocess(mode: str) -> str:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, str(NOTICE_SCRIPT), f"--{mode}"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppError(504, "CRAWL_TIMEOUT", "通知采集超时") from exc
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        raise AppError(
            502,
            "CRAWL_FAILED",
            f"通知采集失败（退出码 {completed.returncode}）",
            detail=output[-1500:],
        )
    return output
