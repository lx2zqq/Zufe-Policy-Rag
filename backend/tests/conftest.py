"""pytest 公共夹具：隔离 SQLite 内存库、临时数据目录与 FastAPI 测试客户端。"""

import atexit
import os
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# 保证从仓库根目录直接执行 pytest 时也能导入 app 包。
BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ["JWT_SECRET"] = "phase1-test-secret-not-for-production"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite://"
os.environ["ADMIN_PASSWORD"] = "test-admin-password"
os.environ["NOTICE_SYNC_ENABLED"] = "false"
os.environ["NOTICE_SEMESTER_START_DATE"] = "2026-09-01"
# 隔离开发者本地 .env 中的官网检索开关，用例需要时通过 monkeypatch 显式开启。
os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] = "false"

# 单元测试不得写入仓库默认 data/ 目录；需要自定义路径的用例自行覆盖依赖或环境变量。
_TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="zufe-policy-rag-test-data-"))
atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)
os.environ["APP_DATA_DIR"] = str(_TEST_DATA_DIR)

from app.core.database import get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import User  # noqa: E402
from app.models.base import Base  # noqa: E402


@pytest_asyncio.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """每个测试独享内存数据库，且只创建认证测试所需的 users 表。"""

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[User.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def client(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client
    app.dependency_overrides.clear()
