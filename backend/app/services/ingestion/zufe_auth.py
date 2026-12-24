"""教务处「校内通知」人工登录与会话保存。

只负责打开有头浏览器、等待用户自行完成账号/密码/图片验证码登录，并把
Playwright storage_state 保存到本地；绝不保存明文密码，也不尝试识别验证码。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx

from app.core.config import PROJECT_ROOT, settings

logger = logging.getLogger(__name__)

DEFAULT_LOGIN_PORTAL_URL = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026"
)
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
CAS_LOGIN_TITLE_MARKER = "统一身份认证"
CAS_LOGIN_ACTION_MARKERS = ("/cas/login", "authserver")
_TITLE_PATTERN = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_FORM_TAG_PATTERN = re.compile(r"<form\b[^>]*>", re.IGNORECASE)
_FORM_ACTION_PATTERN = re.compile(
    r"""\baction\s*=\s*["']([^"']*)["']""",
    re.IGNORECASE,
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
AUTH_VERIFY_TIMEOUT_SECONDS = 15.0
MAX_VERIFY_REDIRECTS = 6
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
DEFAULT_COOKIE_DOMAIN = "jwc.zufe.edu.cn"
DEFAULT_COOKIE_PATH = "/"
BROWSER_REQUEST_HEADERS = {
    "User-Agent": BROWSER_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://jwc.zufe.edu.cn/",
}
COOKIE_ATTRIBUTE_NAMES = {
    "path",
    "domain",
    "expires",
    "max-age",
    "samesite",
    "secure",
    "httponly",
}
SAME_SITE_VALUES = {"lax": "Lax", "strict": "Strict", "none": "None"}
_CURL_HEADER_PATTERN = re.compile(
    r"(?:-H|--header)\s+(?P<quote>['\"])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_CURL_COOKIE_OPTION_PATTERN = re.compile(
    r"(?:-b|--cookie)\s+(?P<quote>['\"])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
_COOKIE_LINE_PATTERN = re.compile(
    r"(?im)(?:^|[;&\s])cookie\s*:\s*(?P<value>[^\r\n'\"]+)",
)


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


def _looks_like_cas_login_page(html: str) -> bool:
    """只匹配典型 CAS 登录页特征，避免正文里的普通 login 字样误判。"""

    for title in _TITLE_PATTERN.findall(html):
        if CAS_LOGIN_TITLE_MARKER in unquote(title):
            return True
    for form_tag in _FORM_TAG_PATTERN.findall(html):
        action = _FORM_ACTION_PATTERN.search(form_tag)
        if action is None:
            continue
        target = unquote(action.group(1)).lower()
        if any(marker in target for marker in CAS_LOGIN_ACTION_MARKERS):
            return True
    return False


def _extract_cookie_header_from_curl(raw: str) -> str | None:
    """从浏览器「复制为 cURL」命令中提取 Cookie 请求头。"""

    if "curl" not in raw.lower():
        return None
    # 兼容 bash 换行续行与 Windows cmd 的 ^" 转义引号。
    normalized = re.sub(r"\\\r?\n", " ", raw).replace('^"', '"').replace("^'", "'")
    for match in _CURL_HEADER_PATTERN.finditer(normalized):
        header = match.group("value").strip()
        if header.lower().startswith("cookie:"):
            value = header[7:].strip()
            if value:
                return value
    for match in _CURL_COOKIE_OPTION_PATTERN.finditer(normalized):
        value = match.group("value").strip()
        if value.lower().startswith("cookie:"):
            value = value[7:].strip()
        if value:
            return value
    line_match = _COOKIE_LINE_PATTERN.search(normalized)
    if line_match:
        return line_match.group("value").strip() or None
    return None


def parse_cookie_header(cookie_header: str) -> list[dict[str, Any]]:
    """把浏览器 Cookie 请求头解析为 Playwright cookies 列表。

    除标准 ``name=value`` 外，也兼容 ``path=/``、``domain=...``、
    ``Secure``、``HttpOnly`` 等附加属性，并支持直接粘贴「复制为 cURL」文本。
    """

    raw = (cookie_header or "").strip()
    extracted = _extract_cookie_header_from_curl(raw)
    if extracted:
        raw = extracted
    if raw.lower().startswith("cookie:"):
        raw = raw[7:].strip()
    if not raw:
        raise ZufeAuthError("登录凭证不能为空")

    cookies: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for segment in raw.split(";"):
        item = segment.strip()
        if not item:
            continue
        name, separator, value = item.partition("=")
        name = name.strip()
        lowered = name.lower()
        if not separator or not name:
            if current is not None and lowered in {"secure", "httponly"}:
                current["secure" if lowered == "secure" else "httpOnly"] = True
            continue
        value = value.strip().strip('"')
        if lowered in COOKIE_ATTRIBUTE_NAMES:
            if current is not None:
                _apply_cookie_attribute(current, lowered, value)
            continue
        current = {
            "name": name,
            "value": value,
            "domain": DEFAULT_COOKIE_DOMAIN,
            "path": DEFAULT_COOKIE_PATH,
        }
        cookies.append(current)

    if not cookies:
        raise ZufeAuthError("未从粘贴内容中识别出有效的登录凭证，请确认复制完整")
    return cookies


def _apply_cookie_attribute(
    cookie: dict[str, Any],
    name: str,
    value: str,
) -> None:
    if name == "path":
        cookie["path"] = value or DEFAULT_COOKIE_PATH
    elif name == "domain":
        cookie["domain"] = value or DEFAULT_COOKIE_DOMAIN
    elif name == "expires":
        try:
            cookie["expires"] = float(value)
        except ValueError:
            return
    elif name == "max-age":
        try:
            cookie["expires"] = time.time() + int(value)
        except ValueError:
            return
    elif name == "samesite":
        normalized = SAME_SITE_VALUES.get(value.lower())
        if normalized:
            cookie["sameSite"] = normalized
    elif name in {"secure", "httponly"}:
        key = "secure" if name == "secure" else "httpOnly"
        cookie[key] = value.lower() not in {"false", "0"}


def cookie_header_to_storage_state(cookie_header: str) -> dict[str, Any]:
    """把纯 Cookie 请求头转换为标准 Playwright storage_state。"""

    return {"cookies": parse_cookie_header(cookie_header), "origins": []}


def normalize_storage_state(
    storage_state: str | dict[str, Any],
) -> dict[str, Any]:
    """校验并补全已上传的 storage_state，允许传 JSON 字符串或对象。"""

    payload: Any = storage_state
    if isinstance(storage_state, str):
        text = storage_state.strip()
        if not text:
            raise ZufeAuthError("storage_state 不能为空")
        if not text.startswith("{"):
            return cookie_header_to_storage_state(text)
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ZufeAuthError("storage_state 不是合法 JSON") from exc

    if not isinstance(payload, dict):
        raise ZufeAuthError("storage_state 必须是 JSON 对象")
    raw_cookies = payload.get("cookies")
    if not isinstance(raw_cookies, list) or not raw_cookies:
        raise ZufeAuthError("storage_state 中缺少有效 cookies")

    cookies = [
        _normalize_cookie_entry(item, index)
        for index, item in enumerate(raw_cookies)
    ]
    origins = payload.get("origins", [])
    if not isinstance(origins, list):
        origins = []
    return {"cookies": cookies, "origins": origins}


def _normalize_cookie_entry(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ZufeAuthError(f"storage_state.cookies[{index}] 必须是对象")
    name = str(raw.get("name") or "").strip()
    value = raw.get("value")
    if not name or value is None:
        raise ZufeAuthError(f"storage_state.cookies[{index}] 缺少 name 或 value")

    cookie: dict[str, Any] = {
        "name": name,
        "value": str(value),
        "domain": str(raw.get("domain") or DEFAULT_COOKIE_DOMAIN).strip()
        or DEFAULT_COOKIE_DOMAIN,
        "path": str(raw.get("path") or DEFAULT_COOKIE_PATH).strip()
        or DEFAULT_COOKIE_PATH,
    }
    expires = raw.get("expires")
    if expires is not None:
        try:
            cookie["expires"] = float(expires)
        except (TypeError, ValueError):
            pass
    for key in ("httpOnly", "secure"):
        if key in raw:
            cookie[key] = bool(raw[key])
    same_site = raw.get("sameSite")
    if isinstance(same_site, str) and same_site.lower() in SAME_SITE_VALUES:
        cookie["sameSite"] = SAME_SITE_VALUES[same_site.lower()]
    return cookie


def parse_auth_session_input(
    *,
    cookie_header: str | None = None,
    storage_state: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """统一处理管理端上传的 Cookie 请求头或 storage_state。"""

    if (cookie_header is None) == (storage_state is None):
        raise ZufeAuthError("必须且只能提供 cookie_header 或 storage_state")
    if cookie_header is not None:
        return cookie_header_to_storage_state(cookie_header)
    assert storage_state is not None
    return normalize_storage_state(storage_state)


def load_saved_zufe_cookies(
    state_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取本地已保存的教务处会话 Cookie，文件不存在或异常时返回空列表。"""

    path = resolve_auth_state_path(state_path)
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        normalized = normalize_storage_state(payload)
    except (OSError, ValueError, ZufeAuthError) as exc:
        logger.warning("读取教务处已保存会话失败 path=%s err=%s", path, exc)
        return []
    return list(normalized.get("cookies") or [])


def _is_zufe_host(host: str) -> bool:
    cleaned = host.lower().rstrip(".")
    return cleaned == "zufe.edu.cn" or cleaned.endswith(".zufe.edu.cn")


def _normalize_verify_domain(domain: str | None) -> str:
    cleaned = str(domain or DEFAULT_COOKIE_DOMAIN).strip() or DEFAULT_COOKIE_DOMAIN
    if cleaned.lower() == "zufe.edu.cn":
        # Python cookiejar 中裸父域不会匹配子域，校验时统一补前导点。
        return ".zufe.edu.cn"
    return cleaned


def _cookie_matches_host(cookie_domain: str, target_host: str) -> bool:
    domain = cookie_domain.lower().rstrip(".")
    host = target_host.lower().rstrip(".")
    if not domain or not host:
        return False
    if domain.startswith("."):
        suffix = domain[1:]
        return host == suffix or host.endswith(f".{suffix}")
    return host == domain


def _merge_jar_cookies(
    jar: Any,
    base_cookies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """将重定向/探活过程中刷新的 *.zufe.edu.cn Cookie 与原始列表合并去重。"""

    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for cookie in base_cookies:
        name = str(cookie.get("name") or "").strip()
        if not name:
            continue
        domain = _normalize_verify_domain(cookie.get("domain"))
        path = str(cookie.get("path") or DEFAULT_COOKIE_PATH).strip() or DEFAULT_COOKIE_PATH
        entry = dict(cookie)
        entry["domain"] = domain
        entry["path"] = path
        merged[(domain.lower(), path, name)] = entry

    for item in jar:
        name = str(getattr(item, "name", "") or "").strip()
        value = getattr(item, "value", None)
        domain = str(getattr(item, "domain", "") or "").strip()
        path = str(getattr(item, "path", "") or DEFAULT_COOKIE_PATH).strip() or DEFAULT_COOKIE_PATH
        if not name or value is None or not domain:
            continue
        if not _is_zufe_host(domain.lstrip(".")):
            continue
        normalized_domain = _normalize_verify_domain(domain)
        entry = {
            "name": name,
            "value": str(value),
            "domain": normalized_domain,
            "path": path,
        }
        expires = getattr(item, "expires", None)
        if expires is not None:
            try:
                entry["expires"] = float(expires)
            except (TypeError, ValueError):
                pass
        if getattr(item, "secure", None) is not None:
            entry["secure"] = bool(item.secure)
        merged[(normalized_domain.lower(), path, name)] = entry

    return list(merged.values())


async def verify_zufe_cookies(
    cookies: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """请求教务处登录页验证会话；无效时抛出带明确原因的 ZufeAuthError。

    若底层客户端暴露 cookie jar，则返回合并刷新后的 Cookie 列表供持久化复用。
    """

    usable_cookies = [
        cookie for cookie in cookies if str(cookie.get("name") or "").strip()
    ]
    if not usable_cookies:
        raise ZufeAuthError("没有可用于验证的登录凭证")

    normalized_domains = [
        _normalize_verify_domain(cookie.get("domain")) for cookie in usable_cookies
    ]
    current_url = DEFAULT_LOGIN_PORTAL_URL
    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=AUTH_VERIFY_TIMEOUT_SECONDS,
            headers=dict(BROWSER_REQUEST_HEADERS),
        ) as client:
            # 按各自 domain/path 装载，避免多子域名同名 Cookie 互相覆盖。
            for cookie, domain in zip(usable_cookies, normalized_domains, strict=True):
                client.cookies.set(
                    str(cookie["name"]),
                    str(cookie.get("value", "")),
                    domain=domain,
                    path=str(cookie.get("path") or DEFAULT_COOKIE_PATH),
                )
            response: httpx.Response | None = None
            for hop in range(MAX_VERIFY_REDIRECTS + 1):
                response = await client.get(current_url)
                if response.status_code not in REDIRECT_STATUS_CODES:
                    break
                location = response.headers.get("location", "")
                if not location:
                    raise ZufeAuthError(
                        f"登录凭证已失效：登录页返回 HTTP {response.status_code}"
                    )
                next_url = urljoin(current_url, location)
                parsed_next = urlparse(next_url)
                next_host = (parsed_next.hostname or "").lower().rstrip(".")
                if parsed_next.scheme not in {"http", "https"} or not _is_zufe_host(
                    next_host
                ):
                    raise ZufeAuthError("登录凭证已失效：页面跳转到了非校内地址")
                if _is_auth_url(next_url) and not any(
                    _cookie_matches_host(domain, next_host)
                    for domain in normalized_domains
                ):
                    raise ZufeAuthError("登录凭证已失效：页面跳转到了统一身份认证")
                if hop >= MAX_VERIFY_REDIRECTS:
                    raise ZufeAuthError("登录凭证校验未通过：页面重定向次数过多")
                current_url = next_url
            assert response is not None
            jar = getattr(client.cookies, "jar", None)
            refreshed = (
                _merge_jar_cookies(jar, usable_cookies) if jar is not None else None
            )
    except ZufeAuthError:
        raise
    except httpx.HTTPError as exc:
        raise ZufeAuthError(f"登录页探活请求失败：{exc}") from exc

    location = response.headers.get("location", "")
    if _is_auth_url(location) or _is_auth_url(str(response.url)):
        raise ZufeAuthError("登录凭证已失效：页面跳转到了统一身份认证")
    if response.status_code != 200:
        raise ZufeAuthError(f"登录凭证已失效：登录页返回 HTTP {response.status_code}")
    if _looks_like_cas_login_page(response.text):
        raise ZufeAuthError("登录凭证已失效：登录页内容仍包含统一身份认证入口")
    return refreshed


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
