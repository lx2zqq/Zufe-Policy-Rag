"""FastAPI 应用入口。"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.v1.router import api_router
from app.core.config import jwt_secret_problem, settings
from app.core.database import AsyncSessionLocal, engine
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.services.llm import build_llm_clients
from app.services.qa.service import QAService
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)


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
    )
    try:
        yield
    finally:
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
