"""系统健康检查：数据库、pgvector 与 BM25 索引状态。"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.core.config import settings
from app.core.database import get_db
from app.schemas.health import ComponentHealth, HealthResponse

DATABASE_ERROR_MESSAGE = "PostgreSQL 连接失败，请检查数据库服务"
PGVECTOR_ERROR_MESSAGE = "pgvector 检查失败，请确认数据库连接与扩展安装"

logger = logging.getLogger(__name__)

router = APIRouter(tags=["系统"])


async def _check_database(db: AsyncSession) -> ComponentHealth:
    try:
        await db.execute(text("SELECT 1"))
        return ComponentHealth(status="ok", detail="PostgreSQL 连接正常")
    except Exception:  # 健康检查必须吞掉底层异常并返回可读状态
        logger.exception("数据库健康检查失败")
        return ComponentHealth(status="error", detail=DATABASE_ERROR_MESSAGE)


async def _check_pgvector(db: AsyncSession) -> ComponentHealth:
    try:
        result = await db.execute(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )
        version = result.scalar_one_or_none()
        if version is None:
            return ComponentHealth(status="error", detail="pgvector 扩展未安装")
        return ComponentHealth(status="ok", detail=f"pgvector {version} 已启用")
    except Exception:
        logger.exception("pgvector 健康检查失败")
        return ComponentHealth(status="error", detail=PGVECTOR_ERROR_MESSAGE)


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="检查 FastAPI、PostgreSQL、pgvector 与 BM25 状态",
)
async def health_check(
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> HealthResponse:
    database = await _check_database(db)
    if database.status == "ok":
        pgvector = await _check_pgvector(db)
    else:
        pgvector = ComponentHealth(status="error", detail="数据库不可用，跳过扩展检查")

    # Phase 1 尚未加载 BM25 内存索引，待 Phase 3 接入后由生命周期更新。
    bm25 = ComponentHealth(
        status="not_initialized",
        detail="内存 BM25 索引将在 Phase 3 接入",
    )

    healthy = database.status == "ok" and pgvector.status == "ok"
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if healthy else "degraded",
        service=settings.app_name,
        version=__version__,
        timestamp=datetime.now(UTC),
        database=database,
        pgvector=pgvector,
        bm25=bm25,
    )
