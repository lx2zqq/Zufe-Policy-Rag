"""认证闭环测试：注册、登录、JWT 鉴权与管理员种子账号。"""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.admin_seed import seed_admin


async def test_register_login_and_me(client: AsyncClient) -> None:
    payload = {
        "username": "student_2023",
        "password": "SecurePass123",
        "grade": "2023",
        "student_type": "本科生",
    }

    register_response = await client.post("/api/v1/auth/register", json=payload)
    assert register_response.status_code == 201
    register_body = register_response.json()
    assert register_body["token_type"] == "bearer"
    assert register_body["access_token"]
    assert register_body["user"]["username"] == "student_2023"
    assert register_body["user"]["role"] == "student"
    assert register_body["user"]["grade"] == "2023"
    assert "password_hash" not in register_body["user"]

    login_response = await client.post(
        "/api/v1/auth/login",
        json={"username": "student_2023", "password": "SecurePass123"},
    )
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    me_response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["student_type"] == "本科生"


async def test_duplicate_username_returns_conflict(client: AsyncClient) -> None:
    payload = {"username": "duplicate_user", "password": "SecurePass123"}
    first = await client.post("/api/v1/auth/register", json=payload)
    second = await client.post("/api/v1/auth/register", json=payload)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["code"] == "USERNAME_EXISTS"
    assert second.json()["message"] == "该用户名已被注册"


async def test_wrong_password_and_missing_token(client: AsyncClient) -> None:
    await client.post(
        "/api/v1/auth/register",
        json={"username": "login_test", "password": "SecurePass123"},
    )

    bad_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "login_test", "password": "WrongPass123"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["code"] == "INVALID_CREDENTIALS"

    no_token = await client.get("/api/v1/auth/me")
    assert no_token.status_code == 401
    assert no_token.json()["code"] == "NOT_AUTHENTICATED"

    bad_token = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert bad_token.status_code == 401
    assert bad_token.json()["code"] == "INVALID_TOKEN"


async def test_validation_error_uses_unified_format(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/register",
        json={"username": "ab", "password": "short"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["message"] == "请求参数校验失败"
    assert isinstance(body["detail"], list)


async def test_admin_seed_is_idempotent_and_can_login(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        first = await seed_admin(session, "root_admin", "AdminPass123")
        second = await seed_admin(session, "root_admin", "AdminPass123")
        forced = await seed_admin(
            session, "root_admin", "NewAdminPass123", force=True
        )

    assert first == "created"
    assert second == "exists"
    assert forced == "updated"

    login_response = await client.post(
        "/api/v1/auth/login",
        json={"username": "root_admin", "password": "NewAdminPass123"},
    )
    assert login_response.status_code == 200
    assert login_response.json()["user"]["role"] == "admin"
