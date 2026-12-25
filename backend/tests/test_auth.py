"""认证闭环测试：注册、登录、JWT 鉴权与管理员种子账号。"""

from datetime import UTC, date, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import validate_password_bytes
from app.models.user import User
from app.schemas.admin import AdminPasswordResetRequest, AdminUserUpdateRequest
from app.schemas.auth import (
    ChangePasswordRequest,
    ProfileUpdateRequest,
    RegisterRequest,
)
from app.schemas.grade import normalize_and_validate_grade
from app.schemas.qa import AskRequest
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


async def test_disabled_account_cannot_login_or_use_token(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    register = await client.post(
        "/api/v1/auth/register",
        json={"username": "disabled_user", "password": "SecurePass123"},
    )
    token = register.json()["access_token"]

    async with session_factory() as session:
        user = await session.scalar(
            select(User).where(User.username == "disabled_user")
        )
        assert user is not None
        user.is_active = False
        await session.commit()

    login_response = await client.post(
        "/api/v1/auth/login",
        json={"username": "disabled_user", "password": "SecurePass123"},
    )
    assert login_response.status_code == 403
    assert login_response.json()["code"] == "ACCOUNT_DISABLED"
    assert login_response.json()["message"] == "该账号已被停用，请联系管理员"

    me_response = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_response.status_code == 403
    assert me_response.json()["code"] == "ACCOUNT_DISABLED"


async def test_update_profile_and_change_password(client: AsyncClient) -> None:
    register = await client.post(
        "/api/v1/auth/register",
        json={
            "username": "profile_user",
            "password": "SecurePass123",
            "grade": "2023",
            "student_type": "本科生",
        },
    )
    token = register.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    updated = await client.patch(
        "/api/v1/auth/me",
        json={"grade": "2024", "student_type": "研究生"},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["grade"] == "2024"
    assert updated.json()["student_type"] == "研究生"
    assert updated.json()["is_active"] is True

    cleared = await client.patch(
        "/api/v1/auth/me",
        json={"grade": None},
        headers=headers,
    )
    assert cleared.status_code == 200
    assert cleared.json()["grade"] is None

    invalid_grade = await client.patch(
        "/api/v1/auth/me",
        json={"grade": "24"},
        headers=headers,
    )
    assert invalid_grade.status_code == 422

    empty_update = await client.patch("/api/v1/auth/me", json={}, headers=headers)
    assert empty_update.status_code == 422

    same_password = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "SecurePass123",
            "new_password": "SecurePass123",
        },
        headers=headers,
    )
    assert same_password.status_code == 422

    wrong_current = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "WrongPass123",
            "new_password": "NewSecurePass456",
        },
        headers=headers,
    )
    assert wrong_current.status_code == 400
    assert wrong_current.json()["code"] == "INVALID_CURRENT_PASSWORD"

    too_long_bytes = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "SecurePass123",
            "new_password": "密" * 25,
        },
        headers=headers,
    )
    assert too_long_bytes.status_code == 422
    assert "UTF-8" not in too_long_bytes.text
    assert "72" not in too_long_bytes.text

    changed = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "SecurePass123",
            "new_password": "NewSecurePass456",
        },
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["message"] == "密码修改成功"

    old_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "profile_user", "password": "SecurePass123"},
    )
    assert old_login.status_code == 401

    new_login = await client.post(
        "/api/v1/auth/login",
        json={"username": "profile_user", "password": "NewSecurePass456"},
    )
    assert new_login.status_code == 200


def test_password_too_long_message_is_user_friendly() -> None:
    over_limit = "密" * 25
    with pytest.raises(AppError) as exc_info:
        validate_password_bytes(over_limit)
    assert "32 个字符以内" in exc_info.value.message
    assert "UTF-8" not in exc_info.value.message
    assert "72" not in exc_info.value.message

    for model_cls, payload in (
        (RegisterRequest, {"username": "valid_user", "password": over_limit}),
        (
            ChangePasswordRequest,
            {"current_password": "OldPassword1", "new_password": over_limit},
        ),
        (AdminPasswordResetRequest, {"new_password": over_limit}),
    ):
        with pytest.raises(ValidationError) as val_exc:
            model_cls.model_validate(payload)
        text = str(val_exc.value)
        assert "32 个字符以内" in text
        assert "UTF-8" not in text
        assert "72 字节" not in text


def test_grade_normalization_and_validation_across_schemas() -> None:
    today = date(2026, 12, 24)
    assert normalize_and_validate_grade(None, today=today) is None
    assert normalize_and_validate_grade("   ", today=today) is None
    assert normalize_and_validate_grade("2019", today=today) == "2019"
    assert normalize_and_validate_grade(" 2019级 ", today=today) == "2019"
    assert normalize_and_validate_grade("2027级", today=today) == "2027"

    for bad_format in ("24", "abc", "2022年"):
        with pytest.raises(ValueError, match="请输入 4 位入学年份，例如 2022"):
            normalize_and_validate_grade(bad_format, today=today)

    for out_of_range in ("1999", "2099"):
        with pytest.raises(ValueError, match="入学年份需在 2000–2027 之间"):
            normalize_and_validate_grade(out_of_range, today=today)

    reg = RegisterRequest(username="grade_ok", password="SecurePass123", grade="2019级")
    assert reg.grade == "2019"
    prof = ProfileUpdateRequest(grade=" 2021级 ")
    assert prof.grade == "2021"
    admin_upd = AdminUserUpdateRequest(grade="2018")
    assert admin_upd.grade == "2018"
    ask = AskRequest(question="奖学金条件", grade="2020级")
    assert ask.grade == "2020"
    ask_blank = AskRequest(question="奖学金条件", grade="")
    assert ask_blank.grade is None

    for model_cls, payload in (
        (RegisterRequest, {"username": "grade_bad", "password": "SecurePass123", "grade": "24"}),
        (ProfileUpdateRequest, {"grade": "1999"}),
        (AdminUserUpdateRequest, {"grade": "2099"}),
        (AskRequest, {"question": "奖学金", "grade": "abc"}),
    ):
        with pytest.raises(ValidationError) as exc_info:
            model_cls.model_validate(payload)
        assert any(
            marker in str(exc_info.value)
            for marker in ("请输入 4 位入学年份，例如 2022", "入学年份需在 2000–")
        )


async def test_register_and_profile_accept_custom_grade_and_suffix(
    client: AsyncClient,
) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "username": "custom_grade_user",
            "password": "SecurePass123",
            "grade": "2019级",
            "student_type": "本科生",
        },
    )
    assert reg.status_code == 201, reg.text
    assert reg.json()["user"]["grade"] == "2019"
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    upd = await client.patch(
        "/api/v1/auth/me",
        json={"grade": "2015级"},
        headers=headers,
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["grade"] == "2015"

    cleared = await client.patch(
        "/api/v1/auth/me",
        json={"grade": ""},
        headers=headers,
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["grade"] is None

    out_of_range = await client.patch(
        "/api/v1/auth/me",
        json={"grade": "1999"},
        headers=headers,
    )
    assert out_of_range.status_code == 422


async def test_jwt_expired_tampered_wrong_type_and_missing_user(
    client: AsyncClient,
) -> None:
    now = datetime.now(UTC)

    expired_token = jwt.encode(
        {
            "sub": "1",
            "role": "student",
            "type": "access",
            "tv": 1,
            "iat": now - timedelta(hours=2),
            "exp": now - timedelta(minutes=5),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    expired = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired.status_code == 401
    assert expired.json()["code"] == "TOKEN_EXPIRED"

    tampered_token = jwt.encode(
        {
            "sub": "1",
            "role": "student",
            "type": "access",
            "tv": 1,
            "iat": now,
            "exp": now + timedelta(minutes=30),
        },
        "wrong-secret-key-for-tamper-test",
        algorithm=settings.jwt_algorithm,
    )
    tampered = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tampered_token}"},
    )
    assert tampered.status_code == 401
    assert tampered.json()["code"] == "INVALID_TOKEN"

    wrong_type_token = jwt.encode(
        {
            "sub": "1",
            "role": "student",
            "type": "refresh",
            "tv": 1,
            "iat": now,
            "exp": now + timedelta(minutes=30),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    wrong_type = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {wrong_type_token}"},
    )
    assert wrong_type.status_code == 401
    assert wrong_type.json()["code"] == "INVALID_TOKEN"

    missing_user_token = jwt.encode(
        {
            "sub": "999999",
            "role": "student",
            "type": "access",
            "tv": 1,
            "iat": now,
            "exp": now + timedelta(minutes=30),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    missing_user = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {missing_user_token}"},
    )
    assert missing_user.status_code == 401
    assert missing_user.json()["code"] == "USER_NOT_FOUND"

    basic_scheme = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert basic_scheme.status_code == 401
    assert basic_scheme.json()["code"] == "NOT_AUTHENTICATED"
