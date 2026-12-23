"""FastAPI 应用入口。"""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import datetime

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.v1.router import api_router
from app.core.config import jwt_secret_problem, settings
from app.core.database import AsyncSessionLocal, engine
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.services.ingestion.notice_sync import (
    SHANGHAI_TZ,
    NoticeSyncInProgressError,
    NoticeSyncService,
    SyncTrigger,
    next_scheduled_at,
)
from app.services.llm import build_llm_clients
from app.services.qa.service import QAService
from app.services.qa.session_store import recover_orphaned_streaming_records
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)

NOTICE_SYNC_STARTUP_DELAY_SECONDS = 5
NOTICE_SYNC_CATCH_UP_RETRIES = 3
NOTICE_SYNC_RETRY_SECONDS = 600


def _background_sync_allowed() -> bool:
    """pytest 或显式关闭配置下不启动后台抓取，避免干扰单元测试。"""

    if not settings.notice_sync_enabled:
        return False
    return "pytest" not in sys.modules


async def _run_notice_sync(app: FastAPI, *, trigger: SyncTrigger) -> bool:
    service: NoticeSyncService = app.state.notice_sync_service
    if not service.read_state().enabled_portals:
        logger.info("后台通知同步跳过（%s）：未启用任何通知同步来源", trigger)
        return True
    try:
        async with AsyncSessionLocal() as session:
            result = await service.run(
                session,
                mode="incremental",
                since_days=2,
                trigger=trigger,
            )
        logger.info(
            "后台通知同步完成：新增 %s，更新 %s，向量 %s",
            result.added_count,
            result.updated_count,
            result.embedded_count,
        )
        return True
    except NoticeSyncInProgressError:
        logger.info("后台通知同步跳过：已有任务正在执行")
        return True
    except Exception:
        logger.exception("后台通知同步失败")
        return False


async def _notice_sync_loop(app: FastAPI) -> None:
    await asyncio.sleep(NOTICE_SYNC_STARTUP_DELAY_SECONDS)
    service: NoticeSyncService = app.state.notice_sync_service
    today = datetime.now(SHANGHAI_TZ).date().isoformat()
    if service.read_state().last_success_date != today:
        for attempt in range(NOTICE_SYNC_CATCH_UP_RETRIES):
            if await _run_notice_sync(app, trigger="startup"):
                break
            if attempt + 1 < NOTICE_SYNC_CATCH_UP_RETRIES:
                await asyncio.sleep(NOTICE_SYNC_RETRY_SECONDS)

    while True:
        now = datetime.now(SHANGHAI_TZ)
        next_run = next_scheduled_at(now)
        await asyncio.sleep(max(60.0, (next_run - now).total_seconds()))
        for attempt in range(NOTICE_SYNC_CATCH_UP_RETRIES):
            if await _run_notice_sync(app, trigger="scheduled"):
                break
            if attempt + 1 < NOTICE_SYNC_CATCH_UP_RETRIES:
                await asyncio.sleep(NOTICE_SYNC_RETRY_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    app.state.bm25_ready = False
    try:
        async with AsyncSessionLocal() as session:
            await bm25_index.rebuild_from_db(session)
        app.state.bm25_ready = bm25_index.is_ready
    except Exception:
        logger.exception("BM25 索引启动加载失败，健康检查将显示未就绪")

    llm_clients = build_llm_clients()
    app.state.llm_clients = llm_clients
    app.state.qa_service = QAService(
        deepseek=llm_clients.deepseek,
        embedding=llm_clients.embedding,
        reranker=llm_clients.reranker,
        bm25=bm25_index,
        session_factory=AsyncSessionLocal,
    )
    try:
        async with AsyncSessionLocal() as session:
            recovered = await recover_orphaned_streaming_records(session)
        if recovered:
            logger.warning("启动时已将 %s 条遗留 streaming 问答记录收口为 failed", recovered)
    except Exception:
        logger.exception("启动时清理遗留 streaming 问答记录失败")
    app.state.notice_sync_service = NoticeSyncService()
    sync_task: asyncio.Task[None] | None = None
    if _background_sync_allowed():
        sync_task = asyncio.create_task(
            _notice_sync_loop(app),
            name="notice-sync-background",
        )
        app.state.notice_sync_task = sync_task
    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            with suppress(asyncio.CancelledError):
                await sync_task
        await app.state.qa_service.stream_manager.shutdown()
        await llm_clients.aclose()
        await engine.dispose()


def create_app() -> FastAPI:
    secret_problem = jwt_secret_problem(settings)
    if secret_problem:
        raise RuntimeError(secret_problem)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="浙江财经大学学生政策问答系统后端 API（Phase 8.6）",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )
    app.state.bm25_ready = False

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.api_v1_prefix)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "docs": "/docs",
            "health": f"{settings.api_v1_prefix}/health",
        }

    return app


app = create_app()
