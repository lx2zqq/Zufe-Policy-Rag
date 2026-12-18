"""管理端通知刷新：调用白名单爬虫、入库并重建 BM25。"""

from __future__ import annotations

import asyncio
import logging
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
from app.services.ingestion import notice_blocklist
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.notice_lock import (
    release_notice_operation,
    try_acquire_notice_operation,
)
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _project_root() -> Path:
    configured = os.environ.get("APP_PROJECT_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    data_dir = os.environ.get("APP_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir).expanduser().resolve().parent
    return _default_project_root()


def _data_dir() -> Path:
    configured = os.environ.get("APP_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return _default_project_root() / "data"


def _notice_manifest() -> Path:
    return notice_blocklist.resolve_notice_manifest_path()


def _notice_script() -> Path:
    return _project_root() / "scripts" / "crawl_notices.py"


PROJECT_ROOT = _project_root()
NOTICE_SCRIPT = _notice_script()
NOTICE_MANIFEST = _notice_manifest()

# 同时兼容运行时环境变量与测试对模块常量的 monkeypatch。
_INITIAL_PROJECT_ROOT = PROJECT_ROOT
_INITIAL_NOTICE_SCRIPT = NOTICE_SCRIPT
_INITIAL_NOTICE_MANIFEST = NOTICE_MANIFEST


def _active_project_root() -> Path:
    if PROJECT_ROOT != _INITIAL_PROJECT_ROOT:
        return PROJECT_ROOT
    return _project_root()


def _active_notice_script() -> Path:
    if NOTICE_SCRIPT != _INITIAL_NOTICE_SCRIPT:
        return NOTICE_SCRIPT
    return _active_project_root() / "scripts" / "crawl_notices.py"


def _active_notice_manifest() -> Path:
    if NOTICE_MANIFEST != _INITIAL_NOTICE_MANIFEST:
        return NOTICE_MANIFEST
    return _notice_manifest()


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
        if not try_acquire_notice_operation():
            raise AppError(
                409,
                "NOTICE_REFRESH_IN_PROGRESS",
                "已有通知刷新任务正在执行，请稍后重试",
            )

        try:
            started = time.perf_counter()
            try:
                log_tail = await self.runner(mode)
            except AppError:
                raise
            except Exception as exc:
                logger.exception("通知采集进程异常")
                raise AppError(
                    502,
                    "CRAWL_FAILED",
                    "通知采集失败，请稍后重试",
                ) from exc

            manifest = _active_notice_manifest()
            if not manifest.exists():
                raise AppError(
                    502,
                    "NOTICE_MANIFEST_MISSING",
                    "通知采集完成但未生成核验清单，请检查爬虫日志",
                )
            try:
                stats = await ingest_corpus(
                    session,
                    notices_manifest=manifest,
                    project_root=_active_project_root(),
                )
                await session.commit()
            except Exception as exc:
                await session.rollback()
                logger.exception("通知快照入库失败")
                raise AppError(
                    502,
                    "NOTICE_INGEST_FAILED",
                    "通知快照入库失败，请稍后重试",
                ) from exc

            try:
                await bm25_index.rebuild_from_db(session)
            except Exception as exc:
                logger.exception("通知刷新后重建 BM25 索引失败")
                raise AppError(
                    500,
                    "BM25_REBUILD_FAILED",
                    "通知已入库，但检索索引重建失败，请稍后重试",
                ) from exc

            total_notices = int(
                await session.scalar(select(func.count(NoticeSnapshot.id))) or 0
            )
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
        finally:
            release_notice_operation()


async def _run_default_crawler(mode: str) -> str:
    return await asyncio.to_thread(_run_crawler_subprocess, mode)


def _run_crawler_subprocess(mode: str) -> str:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, str(_active_notice_script()), f"--{mode}"],
            cwd=_active_project_root(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        logger.exception("通知采集超时")
        raise AppError(504, "CRAWL_TIMEOUT", "通知采集超时") from exc
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        logger.error(
            "通知采集失败（退出码 %s）：%s",
            completed.returncode,
            output[-1500:],
        )
        raise AppError(502, "CRAWL_FAILED", "通知采集失败，请稍后重试")
    return output
