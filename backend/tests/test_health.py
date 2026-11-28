"""健康检查接口测试：覆盖健康、扩展缺失与数据库不可用三种状态。"""

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.database import get_db
from app.main import create_app


class FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value


class FakeSession:
    def __init__(self, *, db_ok: bool = True, vector_version: str | None = "0.8.0") -> None:
        self.db_ok = db_ok
        self.vector_version = vector_version

    async def execute(self, statement: object) -> FakeResult:
        if not self.db_ok:
            raise ConnectionError("数据库连接被拒绝")
        sql = str(statement)
        if "pg_extension" in sql:
            return FakeResult(self.vector_version)
        return FakeResult(1)


@pytest_asyncio.fixture
async def health_client() -> AsyncIterator[tuple[AsyncClient, dict[str, FakeSession]]]:
    app = create_app()
    state = {"session": FakeSession()}

    async def override_get_db() -> AsyncIterator[FakeSession]:
        yield state["session"]

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, state
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_health_ok(health_client: tuple[AsyncClient, dict[str, FakeSession]]) -> None:
    client, state = health_client
    state["session"] = FakeSession()

    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"]["status"] == "ok"
    assert body["pgvector"]["status"] == "ok"
    assert "0.8.0" in body["pgvector"]["detail"]
    assert body["bm25"]["status"] == "not_initialized"


@pytest.mark.asyncio
async def test_health_missing_vector_extension(
    health_client: tuple[AsyncClient, dict[str, FakeSession]],
) -> None:
    client, state = health_client
    state["session"] = FakeSession(vector_version=None)

    response = await client.get("/api/v1/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"]["status"] == "ok"
    assert body["pgvector"]["status"] == "error"
    assert "未安装" in body["pgvector"]["detail"]


@pytest.mark.asyncio
async def test_health_database_failure(
    health_client: tuple[AsyncClient, dict[str, FakeSession]],
) -> None:
    client, state = health_client
    state["session"] = FakeSession(db_ok=False)

    response = await client.get("/api/v1/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["database"]["status"] == "error"
    assert body["pgvector"]["status"] == "error"
    assert "跳过扩展检查" in body["pgvector"]["detail"]
