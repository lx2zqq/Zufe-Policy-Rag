"""用户管理、问答限流、公开统计与教务处会话更新测试。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_notice_sync_service, get_qa_service
from app.api.v1 import admin as admin_module
from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_password
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.ingestion import zufe_auth as zufe_auth_module
from app.services.ingestion.notice_sync import NoticeSyncService
from app.services.ingestion.zufe_auth import (
    ZufeAuthError,
    cookie_header_to_storage_state,
    normalize_storage_state,
    verify_zufe_cookies,
)


@pytest_asyncio.fixture
async def user_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


async def _seed(user_db: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with user_db() as session:
        admin = User(
            username="admin",
            password_hash=hash_password("AdminPass123"),
            role="admin",
            student_type="本科生",
            is_active=True,
        )
        student = User(
            username="student",
            password_hash=hash_password("StudentPass123"),
            role="student",
            grade="2023",
            student_type="本科生",
            is_active=True,
        )
        student_two = User(
            username="student_two",
            password_hash=hash_password("StudentPass456"),
            role="student",
            grade="2024",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([admin, student, student_two])
        await session.flush()

        first_session = QaSession(user_id=student.id, title="会话一")
        second_session = QaSession(user_id=student.id, title="会话二")
        other_session = QaSession(user_id=student_two.id, title="其他会话")
        session.add_all([first_session, second_session, other_session])
        await session.flush()
        session.add_all(
            [
                QaRecord(session_id=first_session.id, question="问题一", answer="回答一"),
                QaRecord(session_id=first_session.id, question="问题二", answer="回答二"),
                QaRecord(session_id=second_session.id, question="问题三", answer="回答三"),
                QaRecord(session_id=other_session.id, question="问题四", answer="回答四"),
            ]
        )

        effective = PolicyDocument(
            title="有效政策",
            source_portal="open",
            status="effective",
            content_hash="a" * 64,
        )
        pending = PolicyDocument(
            title="待审核政策",
            source_portal="open",
            status="pending_review",
            content_hash="b" * 64,
        )
        session.add_all([effective, pending])
        await session.flush()
        session.add_all(
            [
                PolicyChunk(
                    document_id=effective.id,
                    content="第一条 测试内容。",
                    chunk_index=0,
                ),
                PolicyChunk(
                    document_id=pending.id,
                    content="第二条 测试内容。",
                    chunk_index=0,
                ),
            ]
        )
        session.add_all(
            [
                NoticeSnapshot(
                    title="通知一",
                    source_portal="xsgl",
                    notice_type="notice",
                    source_url="https://xsgl.zufe.edu.cn/notice-1.htm",
                ),
                NoticeSnapshot(
                    title="通知二",
                    source_portal="jwc",
                    notice_type="notice",
                    source_url="https://jwc.zufe.edu.cn/notice-2.htm",
                ),
            ]
        )
        session.add(ProcessChecklist(process_name="测试流程"))
        await session.commit()
        return {
            "admin": admin.id,
            "student": student.id,
            "student_two": student_two.id,
        }


def _user(user_id: int, role: str = "student") -> User:
    return User(
        id=user_id,
        username=f"user{user_id}",
        password_hash="not-used",
        role=role,
        student_type="本科生",
        is_active=True,
    )


class FakeQaService:
    def __init__(self) -> None:
        self.ask_calls = 0

    async def ask(self, db: AsyncSession, **_: Any) -> SimpleNamespace:
        self.ask_calls += 1
        return SimpleNamespace(
            answer="测试回答",
            mode="G3",
            session_id=None,
            record_id=None,
            citations=[],
            has_version_conflict=False,
            is_abstained=False,
            degraded=False,
            latency_ms=1,
            prompt_tokens=0,
            completion_tokens=0,
            warnings=[],
            clarification=None,
            trace={},
        )

    async def validate_session_access(
        self,
        db: AsyncSession,
        *,
        session_id: int | None,
        user_id: int,
    ) -> None:
        return None

    async def stream_ask(self, db: AsyncSession, **_: Any):
        yield SimpleNamespace(event="done", data={"mode": "G3", "answer": "测试回答"})


@asynccontextmanager
async def _client(
    user_db: async_sessionmaker[AsyncSession],
    state: dict[str, Any],
    *,
    qa_service: Any = None,
    notice_sync_service: NoticeSyncService | None = None,
    authenticate: bool = True,
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with user_db() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def override_user() -> User:
        return state["user"]

    app.dependency_overrides[get_db] = override_get_db
    if authenticate:
        app.dependency_overrides[get_current_user] = override_user
    if qa_service is not None:
        app.dependency_overrides[get_qa_service] = lambda: qa_service
    if notice_sync_service is not None:
        app.dependency_overrides[get_notice_sync_service] = (
            lambda: notice_sync_service
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_public_stats_without_login(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(user_db)
    async with _client(user_db, {}, authenticate=False) as client:
        response = await client.get("/api/v1/health/public-stats")

    assert response.status_code == 200
    assert response.json() == {
        "effective_policies": 1,
        "total_policy_chunks": 2,
        "total_notices": 2,
        "total_processes": 1,
    }


@pytest.mark.asyncio
async def test_qa_requires_bearer_login_and_rejects_disabled_token(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    async with _client(
        user_db,
        {},
        qa_service=FakeQaService(),
        authenticate=False,
    ) as client:
        no_token = await client.post("/api/v1/qa/ask", json={"question": "测试"})
        assert no_token.status_code == 401
        assert no_token.json()["code"] == "NOT_AUTHENTICATED"

        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "StudentPass123"},
        )
        assert login.status_code == 200, login.text
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        authenticated = await client.post(
            "/api/v1/qa/ask",
            json={"question": "测试"},
            headers=headers,
        )
        assert authenticated.status_code == 200, authenticated.text

        async with user_db() as session:
            user = await session.get(User, ids["student"])
            assert user is not None
            user.is_active = False
            await session.commit()

        disabled = await client.post(
            "/api/v1/qa/ask",
            json={"question": "测试"},
            headers=headers,
        )
        assert disabled.status_code == 403
        assert disabled.json()["code"] == "ACCOUNT_DISABLED"


@pytest.mark.asyncio
async def test_qa_rate_limit_student_and_admin_exemption(
    user_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(user_db)
    monkeypatch.setattr(settings, "qa_rate_limit_per_minute", 1)
    monkeypatch.setattr(settings, "qa_rate_limit_per_day", 100)
    service = FakeQaService()
    state = {"user": _user(2)}
    async with _client(user_db, state, qa_service=service) as client:
        first = await client.post("/api/v1/qa/ask", json={"question": "测试"})
        second = await client.post("/api/v1/qa/ask", json={"question": "测试"})

        state["user"] = _user(1, "admin")
        admin_first = await client.post("/api/v1/qa/ask", json={"question": "测试"})
        admin_second = await client.post("/api/v1/qa/ask", json={"question": "测试"})

        state["user"] = _user(3)
        stream_first = await client.post(
            "/api/v1/qa/stream",
            json={"question": "测试"},
        )
        stream_second = await client.post(
            "/api/v1/qa/stream",
            json={"question": "测试"},
        )

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["code"] == "QA_RATE_LIMITED"
    assert admin_first.status_code == 200
    assert admin_second.status_code == 200
    assert stream_first.status_code == 200
    assert stream_second.status_code == 429
    assert stream_second.json()["code"] == "QA_RATE_LIMITED"
    assert service.ask_calls == 3


@pytest.mark.asyncio
async def test_admin_user_list_pagination_and_filters(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state) as client:
        response = await client.get(
            "/api/v1/admin/users",
            params={"page": 1, "page_size": 10, "q": "student", "role": "student"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == 2
        assert body["pages"] == 1
        assert [item["username"] for item in body["items"]] == [
            "student_two",
            "student",
        ]
        counts = {
            item["username"]: (item["session_count"], item["qa_count"])
            for item in body["items"]
        }
        assert counts["student"] == (2, 3)
        assert counts["student_two"] == (1, 1)
        assert all(item["is_active"] is True for item in body["items"])

        second_page = await client.get(
            "/api/v1/admin/users",
            params={"page": 2, "page_size": 1, "role": "student"},
        )
        assert second_page.status_code == 200
        assert second_page.json()["total"] == 2
        assert second_page.json()["pages"] == 2
        assert len(second_page.json()["items"]) == 1

        invalid_role = await client.get(
            "/api/v1/admin/users",
            params={"role": "teacher"},
        )
        assert invalid_role.status_code == 422
        assert invalid_role.json()["code"] == "INVALID_USER_ROLE"


@pytest.mark.asyncio
async def test_admin_disables_user_and_health_report_counts(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state) as client:
        health = await client.get("/api/v1/admin/health-report")
        assert health.status_code == 200
        assert health.json()["total_users"] == 3
        assert health.json()["active_users"] == 3

        disabled = await client.patch(
            f"/api/v1/admin/users/{ids['student']}",
            json={"is_active": False},
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["user"]["is_active"] is False

        health_after = await client.get("/api/v1/admin/health-report")
        assert health_after.json()["total_users"] == 3
        assert health_after.json()["active_users"] == 2

        login = await client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "StudentPass123"},
        )
        assert login.status_code == 403
        assert login.json()["code"] == "ACCOUNT_DISABLED"


@pytest.mark.asyncio
async def test_admin_user_self_protection_and_last_admin(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state) as client:
        self_role = await client.patch(
            f"/api/v1/admin/users/{ids['admin']}",
            json={"role": "student"},
        )
        assert self_role.status_code == 400
        assert self_role.json()["code"] == "CANNOT_MODIFY_SELF_ROLE"

        self_disable = await client.patch(
            f"/api/v1/admin/users/{ids['admin']}",
            json={"is_active": False},
        )
        assert self_disable.status_code == 400
        assert self_disable.json()["code"] == "CANNOT_DISABLE_SELF"

    # 当前管理员不在库中时，仍必须保护库内最后一个启用管理员。
    state = {"user": _user(999, "admin")}
    async with _client(user_db, state) as client:
        demote_last = await client.patch(
            f"/api/v1/admin/users/{ids['admin']}",
            json={"role": "student"},
        )
        assert demote_last.status_code == 400
        assert demote_last.json()["code"] == "LAST_ADMIN_REQUIRED"

        disable_last = await client.patch(
            f"/api/v1/admin/users/{ids['admin']}",
            json={"is_active": False},
        )
        assert disable_last.status_code == 400
        assert disable_last.json()["code"] == "LAST_ADMIN_REQUIRED"


@pytest.mark.asyncio
async def test_admin_resets_user_password(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state) as client:
        reset = await client.post(
            f"/api/v1/admin/users/{ids['student']}/reset-password",
            json={"new_password": "ResetPass789"},
        )
        assert reset.status_code == 200, reset.text
        assert reset.json()["message"] == "密码已重置"

        old_login = await client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "StudentPass123"},
        )
        assert old_login.status_code == 401

        new_login = await client.post(
            "/api/v1/auth/login",
            json={"username": "student", "password": "ResetPass789"},
        )
        assert new_login.status_code == 200

        too_short = await client.post(
            f"/api/v1/admin/users/{ids['student']}/reset-password",
            json={"new_password": "short"},
        )
        assert too_short.status_code == 422


def test_cookie_header_parsing_builds_playwright_state() -> None:
    storage_state = cookie_header_to_storage_state(
        "Cookie: JSESSIONID=abc123; path=/jwc; domain=.zufe.edu.cn; "
        "HttpOnly; Secure; SameSite=Lax"
    )

    assert storage_state["origins"] == []
    cookies = storage_state["cookies"]
    assert len(cookies) == 1
    cookie = cookies[0]
    assert cookie["name"] == "JSESSIONID"
    assert cookie["value"] == "abc123"
    assert cookie["path"] == "/jwc"
    assert cookie["domain"] == ".zufe.edu.cn"
    assert cookie["httpOnly"] is True
    assert cookie["secure"] is True
    assert cookie["sameSite"] == "Lax"


def test_storage_state_normalization_and_validation() -> None:
    normalized = normalize_storage_state(
        {
            "cookies": [{"name": "token", "value": "1"}],
            "origins": [{"origin": "https://jwc.zufe.edu.cn"}],
        }
    )
    cookie = normalized["cookies"][0]
    assert cookie["domain"] == "jwc.zufe.edu.cn"
    assert cookie["path"] == "/"
    assert normalized["origins"] == [{"origin": "https://jwc.zufe.edu.cn"}]

    from_json = normalize_storage_state(
        json.dumps({"cookies": [{"name": "token", "value": "2"}]})
    )
    assert from_json["cookies"][0]["value"] == "2"

    with pytest.raises(ZufeAuthError):
        normalize_storage_state({"cookies": []})
    with pytest.raises(ZufeAuthError):
        normalize_storage_state("")


class _FakeVerifyCookies:
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str, str]] = []

    def set(
        self,
        name: str,
        value: str,
        domain: str = "",
        path: str = "/",
    ) -> None:
        self.items.append((name, value, domain, path))


class _FakeVerifyResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.url = zufe_auth_module.DEFAULT_LOGIN_PORTAL_URL


class _FakeAsyncClient:
    response_text = ""
    instances: list[_FakeAsyncClient] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.cookies = _FakeVerifyCookies()
        type(self).instances.append(self)

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def get(self, url: str) -> _FakeVerifyResponse:
        return _FakeVerifyResponse(type(self).response_text)


@pytest.mark.asyncio
async def test_verify_zufe_cookies_loads_domain_path_and_ignores_plain_login_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeAsyncClient.instances = []
    _FakeAsyncClient.response_text = (
        '<html><body><nav>login</nav><form action="/search"></form></body></html>'
    )
    monkeypatch.setattr(zufe_auth_module.httpx, "AsyncClient", _FakeAsyncClient)

    await verify_zufe_cookies(
        [
            {"name": "JSESSIONID", "value": "a", "domain": ".zufe.edu.cn", "path": "/"},
            {
                "name": "JSESSIONID",
                "value": "b",
                "domain": "jwc.zufe.edu.cn",
                "path": "/jwc",
            },
        ]
    )

    client = _FakeAsyncClient.instances[0]
    assert client.cookies.items == [
        ("JSESSIONID", "a", ".zufe.edu.cn", "/"),
        ("JSESSIONID", "b", "jwc.zufe.edu.cn", "/jwc"),
    ]
    assert "Mozilla" in client.kwargs["headers"]["User-Agent"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "html",
    [
        "<html><head><title>统一身份认证平台</title></head></html>",
        '<html><body><form action="/cas/login?service=x"></form></body></html>',
        '<html><body><form action="https://authserver.zufe.edu.cn/login"></form></body></html>',
    ],
)
async def test_verify_zufe_cookies_detects_cas_login_page(
    monkeypatch: pytest.MonkeyPatch,
    html: str,
) -> None:
    _FakeAsyncClient.instances = []
    _FakeAsyncClient.response_text = html
    monkeypatch.setattr(zufe_auth_module.httpx, "AsyncClient", _FakeAsyncClient)

    with pytest.raises(ZufeAuthError, match="登录页内容"):
        await verify_zufe_cookies(
            [{"name": "JSESSIONID", "value": "abc", "path": "/"}]
        )


@pytest.mark.asyncio
async def test_admin_updates_notice_auth_session(
    user_db: async_sessionmaker[AsyncSession],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed(user_db)
    auth_path = tmp_path / "zufe_state.json"
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps({"auth_expired": True, "auth_message": "已过期"}, ensure_ascii=False),
        encoding="utf-8",
    )
    service = NoticeSyncService(state_path=state_path)
    monkeypatch.setattr(admin_module, "resolve_auth_state_path", lambda: auth_path)
    captured: list[dict[str, Any]] = []

    async def fake_verify(cookies: list[dict[str, Any]]) -> None:
        captured.extend(cookies)

    monkeypatch.setattr(admin_module, "verify_zufe_cookies", fake_verify)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state, notice_sync_service=service) as client:
        response = await client.post(
            "/api/v1/admin/notices/auth-session",
            json={"cookie_header": "JSESSIONID=abc; path=/jwc"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["auth_expired"] is False
        assert body["auth_message"] == "教务处登录凭证已保存"
        assert body["message"] == "教务处登录凭证已保存"

        saved = json.loads(auth_path.read_text(encoding="utf-8"))
        assert saved["cookies"][0]["name"] == "JSESSIONID"
        assert saved["cookies"][0]["value"] == "abc"
        assert saved["cookies"][0]["path"] == "/jwc"

        storage_response = await client.post(
            "/api/v1/admin/notices/auth-session",
            json={
                "storage_state": {
                    "cookies": [{"name": "token", "value": "1"}],
                    "origins": [],
                }
            },
        )
        assert storage_response.status_code == 200, storage_response.text
        saved = json.loads(auth_path.read_text(encoding="utf-8"))
        assert saved["cookies"][0]["domain"] == "jwc.zufe.edu.cn"
        assert saved["cookies"][0]["path"] == "/"

    assert captured
    sync_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert sync_state["auth_expired"] is False
    assert sync_state["auth_message"] == "教务处登录凭证已保存"


@pytest.mark.asyncio
async def test_invalid_auth_session_does_not_overwrite_file(
    user_db: async_sessionmaker[AsyncSession],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = await _seed(user_db)
    auth_path = tmp_path / "zufe_state.json"
    original = '{"cookies": [{"name": "old", "value": "keep"}], "origins": []}'
    auth_path.write_text(original, encoding="utf-8")
    state_path = tmp_path / "notice_sync_state.json"
    state_path.write_text(
        json.dumps({"auth_expired": True, "auth_message": "已过期"}, ensure_ascii=False),
        encoding="utf-8",
    )
    service = NoticeSyncService(state_path=state_path)
    monkeypatch.setattr(admin_module, "resolve_auth_state_path", lambda: auth_path)

    async def failing_verify(cookies: list[dict[str, Any]]) -> None:
        raise ZufeAuthError("会话已失效")

    monkeypatch.setattr(admin_module, "verify_zufe_cookies", failing_verify)
    state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, state, notice_sync_service=service) as client:
        response = await client.post(
            "/api/v1/admin/notices/auth-session",
            json={"cookie_header": "JSESSIONID=new; path=/"},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_AUTH_SESSION"
    assert auth_path.read_text(encoding="utf-8") == original
    sync_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert sync_state["auth_expired"] is True
    assert sync_state["auth_message"] == "已过期"


@pytest.mark.asyncio
async def test_verify_zufe_cookies_normalizes_bare_parent_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeAsyncClient.instances = []
    _FakeAsyncClient.response_text = "<html><body><p>校内通知列表</p></body></html>"
    monkeypatch.setattr(zufe_auth_module.httpx, "AsyncClient", _FakeAsyncClient)

    await verify_zufe_cookies(
        [{"name": "CASTGC", "value": "tgt", "domain": "zufe.edu.cn", "path": "/"}]
    )

    client = _FakeAsyncClient.instances[0]
    assert client.cookies.items == [("CASTGC", "tgt", ".zufe.edu.cn", "/")]
    assert client.kwargs["headers"]["Referer"] == "https://jwc.zufe.edu.cn/"


@pytest.mark.asyncio
async def test_verify_zufe_cookies_rejects_cas_redirect_without_auth_cookie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_async_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "jwc.zufe.edu.cn":
            return httpx.Response(
                302,
                headers={"Location": "https://authserver.zufe.edu.cn/cas/login"},
            )
        raise AssertionError(f"不应在缺少认证 Cookie 时跳转至 {request.url}")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        zufe_auth_module.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    with pytest.raises(ZufeAuthError, match="统一身份认证"):
        await verify_zufe_cookies(
            [
                {
                    "name": "JSESSIONID",
                    "value": "old",
                    "domain": "jwc.zufe.edu.cn",
                    "path": "/",
                }
            ]
        )


@pytest.mark.asyncio
async def test_verify_zufe_cookies_follows_cas_silent_sso_and_returns_refreshed_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_async_client = httpx.AsyncClient
    visited: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        visited.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "jwc.zufe.edu.cn" and "ticket=ST-1" not in str(request.url):
            return httpx.Response(
                302,
                headers={"Location": "https://authserver.zufe.edu.cn/cas/login"},
            )
        if request.url.host == "authserver.zufe.edu.cn":
            assert "CASTGC=valid-tgt" in request.headers.get("cookie", "")
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        f"{zufe_auth_module.DEFAULT_LOGIN_PORTAL_URL}&ticket=ST-1"
                    )
                },
            )
        return httpx.Response(
            200,
            text="<html><title>校内通知</title><body>列表</body></html>",
            headers={"Set-Cookie": "JSESSIONID=fresh-sid; Path=/"},
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        zufe_auth_module.httpx,
        "AsyncClient",
        lambda **kwargs: real_async_client(transport=transport, **kwargs),
    )

    refreshed = await verify_zufe_cookies(
        [
            {
                "name": "CASTGC",
                "value": "valid-tgt",
                "domain": "authserver.zufe.edu.cn",
                "path": "/",
            }
        ]
    )

    assert visited == [
        "jwc.zufe.edu.cn/list.jsp",
        "authserver.zufe.edu.cn/cas/login",
        "jwc.zufe.edu.cn/list.jsp",
    ]
    assert refreshed is not None
    cookie_map = {item["name"]: item for item in refreshed}
    assert cookie_map["CASTGC"]["value"] == "valid-tgt"
    assert cookie_map["JSESSIONID"]["value"] == "fresh-sid"


@pytest.mark.asyncio
async def test_admin_update_custom_grade_and_qa_explicit_null_slots(
    user_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed(user_db)
    admin_state = {"user": _user(ids["admin"], "admin")}
    async with _client(user_db, admin_state) as client:
        updated = await client.patch(
            f"/api/v1/admin/users/{ids['student']}",
            json={"grade": "2019级"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["user"]["grade"] == "2019"

        cleared = await client.patch(
            f"/api/v1/admin/users/{ids['student']}",
            json={"grade": ""},
        )
        assert cleared.status_code == 200
        assert cleared.json()["user"]["grade"] is None

        invalid = await client.patch(
            f"/api/v1/admin/users/{ids['student']}",
            json={"grade": "1999"},
        )
        assert invalid.status_code == 422

    class _CapturingQaService(FakeQaService):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[dict[str, Any]] = []

        async def ask(self, db: AsyncSession, **kwargs: Any) -> SimpleNamespace:
            self.calls.append(kwargs)
            return await super().ask(db, **kwargs)

    capturing = _CapturingQaService()
    student_user = User(
        id=ids["student"],
        username="student",
        password_hash="not-used",
        role="student",
        grade="2023",
        student_type="本科生",
        is_active=True,
    )
    student_state = {"user": student_user}
    async with _client(user_db, student_state, qa_service=capturing) as client:
        # 省略字段时沿用用户资料默认值
        omitted = await client.post("/api/v1/qa/ask", json={"question": "奖学金条件"})
        assert omitted.status_code == 200
        # 显式传 null 时表示不限，不回退到用户资料
        explicit_null = await client.post(
            "/api/v1/qa/ask",
            json={"question": "奖学金条件", "grade": None, "student_type": None},
        )
        assert explicit_null.status_code == 200
        # 传入带“级”的自定义年份时规范化为 4 位年份
        custom_year = await client.post(
            "/api/v1/qa/ask",
            json={"question": "奖学金条件", "grade": "2018级"},
        )
        assert custom_year.status_code == 200

    assert capturing.calls[0]["grade"] == "2023"
    assert capturing.calls[0]["student_type"] == "本科生"
    assert capturing.calls[1]["grade"] is None
    assert capturing.calls[1]["student_type"] is None
    assert capturing.calls[2]["grade"] == "2018"


@pytest.mark.asyncio
async def test_qa_daily_rate_limit_blocks_student(
    user_db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(user_db)
    monkeypatch.setattr(settings, "qa_rate_limit_per_minute", 100)
    monkeypatch.setattr(settings, "qa_rate_limit_per_day", 2)
    service = FakeQaService()
    state = {"user": _user(2)}
    async with _client(user_db, state, qa_service=service) as client:
        first = await client.post("/api/v1/qa/ask", json={"question": "问题一"})
        second = await client.post("/api/v1/qa/ask", json={"question": "问题二"})
        third = await client.post("/api/v1/qa/ask", json={"question": "问题三"})

    assert first.status_code == 200
    assert second.status_code == 200
    assert third.status_code == 429
    assert third.json()["code"] == "QA_RATE_LIMITED"
    assert "每天" in third.json()["message"]
    assert service.ask_calls == 2
