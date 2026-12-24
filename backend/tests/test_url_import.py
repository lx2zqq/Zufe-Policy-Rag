"""管理员网址/文件预览解析与 SSRF 防护单元测试。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_current_user
from app.core.errors import AppError
from app.main import create_app
from app.models.user import User
from app.services.admin import url_import as url_import_module
from app.services.admin.url_import import (
    preview_file_import,
    preview_url_import,
    validate_import_url,
)


def _user(role: str = "admin") -> User:
    return User(
        id=1,
        username="importer",
        password_hash="not-used",
        role=role,
        grade=None,
        student_type="本科生",
        is_active=True,
        token_version=1,
    )


@asynccontextmanager
async def _api_client(user: User | None) -> AsyncIterator[AsyncClient]:
    app = create_app()
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://jwc.zufe.edu.cn/a.pdf",
        "file:///etc/passwd",
        "https://example.com/notice.htm",
        "https://jwc.zufe.edu.cn.evil.com/notice.htm",
        "https://user:pass@jwc.zufe.edu.cn/notice.htm",
        "http://127.0.0.1/admin",
        "http://localhost/admin",
        "https://10.0.0.1/internal",
    ],
)
async def test_validate_import_url_rejects_disallowed_targets(bad_url: str) -> None:
    with pytest.raises(AppError) as exc_info:
        await validate_import_url(bad_url)
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "INVALID_IMPORT_URL"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "private_ip",
    ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1"],
)
async def test_validate_import_url_rejects_private_dns_resolution(
    monkeypatch: pytest.MonkeyPatch,
    private_ip: str,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return [private_ip]

    monkeypatch.setattr(url_import_module, "_resolve_host_ips", fake_resolve)
    with pytest.raises(AppError) as exc_info:
        await validate_import_url("https://jwc.zufe.edu.cn/info/1001.htm")
    assert exc_info.value.status_code == 422
    assert "内网" in exc_info.value.message or "受限" in exc_info.value.message


@pytest.mark.asyncio
async def test_preview_url_import_blocks_redirect_to_external_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return ["202.101.172.35"]

    monkeypatch.setattr(url_import_module, "_resolve_host_ips", fake_resolve)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.com/payload"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc_info:
            await preview_url_import(
                "https://jwc.zufe.edu.cn/info/1001.htm",
                target="notice",
                client=client,
            )
    assert exc_info.value.code == "INVALID_IMPORT_URL"


@pytest.mark.asyncio
async def test_preview_url_import_notice_reuses_cookies_and_extracts_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return ["202.101.172.35"]

    monkeypatch.setattr(url_import_module, "_resolve_host_ips", fake_resolve)
    auth_file = tmp_path / "zufe_state.json"
    auth_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "JSESSIONID",
                        "value": "saved-sid",
                        "domain": "jwc.zufe.edu.cn",
                        "path": "/",
                    }
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    html = """
    <html>
      <head><title>关于做好2026年缓考工作的通知-浙江财经大学教务处</title></head>
      <body>
        <h1 class="v_news_title">关于做好2026年缓考工作的通知</h1>
        <p>发布时间：2026-12-10</p>
        <div id="vsb_content">
          <p>请各位同学按时提交缓考申请材料至学院教学秘书处。</p>
          <p><a href="/files/apply.pdf">缓考申请表.pdf</a></p>
          <p><img orisrc="/images/notice.png" alt="流程示意图" /></p>
        </div>
      </body>
    </html>
    """
    seen_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie", ""))
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text=html,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await preview_url_import(
            "https://jwc.zufe.edu.cn/info/1026/9999.htm",
            target="notice",
            client=client,
            auth_state_path=auth_file,
        )

    assert any("JSESSIONID=saved-sid" in cookie for cookie in seen_cookies)
    assert result.title == "关于做好2026年缓考工作的通知"
    assert result.source_portal == "jwc"
    assert result.notice_type == "notice"
    assert str(result.publish_date) == "2026-12-10"
    assert "缓考申请材料" in result.content
    assert result.attachment_links == [
        {
            "name": "缓考申请表.pdf",
            "url": "https://jwc.zufe.edu.cn/files/apply.pdf",
        },
        {
            "name": "通知原图",
            "url": "https://jwc.zufe.edu.cn/images/notice.png",
        },
    ]


@pytest.mark.asyncio
async def test_preview_url_import_returns_auth_required_on_cas_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return ["202.101.172.35"]

    monkeypatch.setattr(url_import_module, "_resolve_host_ips", fake_resolve)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text="<html><head><title>统一身份认证平台</title></head><body>登录</body></html>",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc_info:
            await preview_url_import(
                "https://jwc.zufe.edu.cn/list.jsp?wbtreeid=1026",
                target="notice",
                client=client,
                auth_state_path=Path("/nonexistent/zufe_state.json"),
            )
    assert exc_info.value.code == "ZUFE_AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_preview_url_import_policy_html_and_main_attachment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> list[str]:
        return ["202.101.172.35"]

    monkeypatch.setattr(url_import_module, "_resolve_host_ips", fake_resolve)
    direct_html = """
    <html>
      <head><title>浙江财经大学本科生缓考管理办法-信息公开网</title></head>
      <body>
        <h1>浙江财经大学本科生缓考管理办法</h1>
        <div id="vsb_content">
          <p>浙财大〔2025〕18号</p>
          <p>第一条 为规范缓考管理，本办法适用于2024级及以后本科生。</p>
          <p>第二条 本办法自发布之日起施行。</p>
          <p>2025年6月1日</p>
        </div>
      </body>
    </html>
    """
    stub_html = """
    <html>
      <head><title>浙江财经大学奖学金评审细则</title></head>
      <body>
        <h1>浙江财经大学奖学金评审细则</h1>
        <div id="vsb_content">
          <p>详见附件。</p>
          <p><a href="/files/policy.docx">附件：政策正文.docx</a></p>
        </div>
      </body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/direct.htm"):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=direct_html,
            )
        if request.url.path.endswith("/stub.htm"):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=stub_html,
            )
        if request.url.path.endswith("/policy.docx"):
            import io

            from docx import Document

            buf = io.BytesIO()
            doc = Document()
            doc.add_paragraph("浙江财经大学奖学金评审细则")
            doc.add_paragraph("浙财大〔2025〕66号")
            doc.add_paragraph("第一条 本细则适用于全体本科生。")
            doc.add_paragraph("2025年9月1日")
            doc.save(buf)
            return httpx.Response(
                200,
                headers={
                    "Content-Type": (
                        "application/vnd.openxmlformats-officedocument."
                        "wordprocessingml.document"
                    )
                },
                content=buf.getvalue(),
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        direct = await preview_url_import(
            "https://open.zufe.edu.cn/info/direct.htm",
            target="policy",
            client=client,
        )
        attached = await preview_url_import(
            "https://open.zufe.edu.cn/info/stub.htm",
            target="policy",
            client=client,
        )

    assert direct.title == "浙江财经大学本科生缓考管理办法"
    assert direct.doc_number == "浙财大〔2025〕18号"
    assert direct.source_portal == "open"
    assert str(direct.issue_date) == "2025-06-01"
    assert str(direct.effective_date) == "2025-06-01"
    assert "2024+" in direct.applicable_grades

    assert attached.attachment_url == "https://open.zufe.edu.cn/files/policy.docx"
    assert attached.doc_number == "浙财大〔2025〕66号"
    assert "全体本科生" in attached.content


def test_preview_file_import_extracts_policy_and_notice() -> None:
    policy_bytes = (
        "浙江财经大学课程替代管理规定\n"
        "浙财大〔2025〕9号\n"
        "第一条 为规范课程替代申请，制定本规定。\n"
        "2025年3月1日\n"
    ).encode()
    policy = preview_file_import(
        policy_bytes,
        filename="course_replace.txt",
        content_type="text/plain",
        target="policy",
    )
    assert policy.title == "浙江财经大学课程替代管理规定"
    assert policy.doc_number == "浙财大〔2025〕9号"
    assert str(policy.issue_date) == "2025-03-01"

    notice_html = (
        "<html><head><title>2026-2027学年校历-教务处</title></head>"
        "<body><h1>2026-2027学年校历</h1><p>发布时间：2026-08-20</p>"
        "<div id='vsb_content'><p>第一学期九月开学。</p></div></body></html>"
    ).encode()
    notice = preview_file_import(
        notice_html,
        filename="calendar.html",
        content_type="text/html",
        target="notice",
    )
    assert notice.title == "2026-2027学年校历"
    assert notice.notice_type == "calendar"
    assert str(notice.publish_date) == "2026-08-20"
    assert "九月开学" in notice.content


@pytest.mark.asyncio
async def test_import_preview_endpoints_enforce_admin_auth() -> None:
    async with _api_client(None) as anon_client:
        assert (
            await anon_client.post(
                "/api/v1/admin/import/preview-url",
                json={"url": "https://jwc.zufe.edu.cn/info/1.htm", "target": "notice"},
            )
        ).status_code == 401
        assert (
            await anon_client.post(
                "/api/v1/admin/import/preview-file",
                files={"file": ("a.txt", b"hello", "text/plain")},
                data={"target": "notice"},
            )
        ).status_code == 401

    async with _api_client(_user("student")) as student_client:
        assert (
            await student_client.post(
                "/api/v1/admin/import/preview-url",
                json={"url": "https://jwc.zufe.edu.cn/info/1.htm", "target": "notice"},
            )
        ).status_code == 403
        assert (
            await student_client.post(
                "/api/v1/admin/import/preview-file",
                files={"file": ("a.txt", b"hello", "text/plain")},
                data={"target": "notice"},
            )
        ).status_code == 403

    async with _api_client(_user("admin")) as admin_client:
        response = await admin_client.post(
            "/api/v1/admin/import/preview-file",
            files={"file": ("notice.txt", "测试通知标题\n正文内容。".encode(), "text/plain")},
            data={"target": "notice"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["title"] == "测试通知标题"
