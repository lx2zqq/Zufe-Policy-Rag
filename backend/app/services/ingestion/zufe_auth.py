"""教务处「校内通知」人工登录与会话保存。

只负责打开有头浏览器、等待用户自行完成账号/密码/图片验证码登录，并把
Playwright storage_state 保存到本地；绝不保存明文密码，也不尝试识别验证码。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

from app.core.config import PROJECT_ROOT, settings

logger = logging.getLogger(__name__)

DEFAULT_LOGIN_PORTAL_URL = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026"
)
AUTH_URL_MARKERS = (
    "/cas/",
    "/cas?",
    "authserver",
    "login",
    "/sso",
    "统一身份认证",
    "oauth",
)
LOGIN_POLL_SECONDS = 2.0
DEFAULT_LOGIN_TIMEOUT_SECONDS = 600


class ZufeAuthError(RuntimeError):
    """Playwright 未安装、浏览器启动失败或人工登录超时。"""


def resolve_auth_state_path(value: str | Path | None = None) -> Path:
    """把配置中的相对路径统一解析到仓库根目录。"""

    raw = Path(value or settings.zufe_auth_state_path).expanduser()
    if raw.is_absolute():
        return raw
    data_dir = os.environ.get("APP_DATA_DIR", "").strip()
    if data_dir and raw.parts and raw.parts[0] == "data":
        # 容器内 APP_DATA_DIR=/app/data，避免按源码布局解析到根目录。
        return Path(data_dir).expanduser().resolve().joinpath(*raw.parts[1:])
    return PROJECT_ROOT / raw


def resolve_login_portal_url(value: str | None) -> str:
    """空值回退到默认登录页，并校验传给 Playwright 的 URL 非空合法。"""

    candidate = (value or "").strip() or DEFAULT_LOGIN_PORTAL_URL
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ZufeAuthError(f"登录目标 URL 不合法：{candidate!r}")
    return candidate


def _is_auth_url(url: str) -> bool:
    lowered = unquote(url).lower()
    return any(marker in lowered for marker in AUTH_URL_MARKERS)


def _login_completed(current_url: str, portal_url: str) -> bool:
    """已回到教务处/学校域名且不再停留在统一身份认证页面。"""

    if not current_url or not portal_url or _is_auth_url(current_url):
        return False
    current_host = (urlparse(current_url).hostname or "").lower()
    portal_host = (urlparse(portal_url).hostname or "").lower()
    if not current_host or not portal_host:
        return False
    return current_host == portal_host or current_host.endswith(".zufe.edu.cn")


async def login_interactive(
    *,
    state_path: str | Path | None = None,
    portal_url: str | None = None,
    timeout_seconds: int = DEFAULT_LOGIN_TIMEOUT_SECONDS,
    headless: bool = False,
) -> Path:
    """打开有头浏览器等待人工登录，成功后保存会话并返回文件路径。"""

    login_url = resolve_login_portal_url(portal_url)

    try:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright
    except ImportError as exc:  # Playwright 是可选依赖，缺失时不影响公开抓取
        raise ZufeAuthError(
            "未安装 Playwright。请先执行：\n"
            '  python -m pip install -e "./backend[dev,crawler]"\n'
            "  python -m playwright install chromium"
        ) from exc

    if timeout_seconds < 1:
        raise ZufeAuthError("登录等待时间必须大于 0 秒")

    target = resolve_auth_state_path(state_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    print("即将打开浏览器，请手动输入账号、密码与图片验证码完成统一身份认证。")
    print(f"登录目标：{login_url}")
    print("检测到登录成功后将自动保存会话，请不要关闭浏览器窗口。")

    try:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=headless)
            try:
                context = await browser.new_context()
                page = await context.new_page()
                await page.goto(login_url, wait_until="domcontentloaded")
                deadline = time.monotonic() + timeout_seconds
                while time.monotonic() < deadline:
                    if page.is_closed():
                        raise ZufeAuthError("浏览器窗口已被关闭，未保存登录会话")
                    if _login_completed(page.url, login_url):
                        await context.storage_state(path=str(target))
                        print(f"登录会话已保存：{target}")
                        return target
                    await asyncio.sleep(LOGIN_POLL_SECONDS)
            finally:
                await browser.close()
    except ZufeAuthError:
        raise
    except PlaywrightError as exc:
        raise ZufeAuthError(f"浏览器启动或导航失败：{exc}") from exc
    except Exception as exc:
        raise ZufeAuthError(f"登录过程异常：{exc}") from exc

    raise ZufeAuthError(
        f"等待登录超时（{timeout_seconds} 秒），请重新执行 login-zufe 并完成登录"
    )
