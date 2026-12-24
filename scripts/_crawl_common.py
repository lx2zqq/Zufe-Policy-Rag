"""采集脚本共用的白名单请求、链接提取、断点清单与原始文件保存工具。"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.ingestion.manifest_io import write_manifest_json  # noqa: E402

ALLOWED_HOSTS = {
    "open.zufe.edu.cn",
    "xsgl.zufe.edu.cn",
    "jwc.zufe.edu.cn",
    "www.zufe.edu.cn",
}
USER_AGENT = "ZUFE-Policy-RAG/0.2 (academic policy research; polite crawler)"
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
FILE_SUFFIXES = {".pdf", ".docx", ".doc", ".txt", ".htm", ".html", ".shtml"}
TRAILING_DATE_RE = re.compile(
    r"\s*[（(]?\s*(?P<year>20\d{2})[-/.年]\s*(?P<month>\d{1,2})[-/.月]\s*(?P<day>\d{1,2})日?\s*[）)]?\s*$"
)
DOC_NUMBER_TEXT_RE = re.compile(
    r"[一-龥A-Za-z]{2,16}\s*[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*\d{1,5}\s*号"
)
INNER_TITLE_RE = re.compile(r"关于[^。]{0,50}?《(?P<title>[^》]{4,180})》")
NAV_TITLES = {
    "首页",
    "上一页",
    "下一页",
    "下页",
    "尾页",
    "末页",
    "更多",
    "返回",
    "打印",
    "关闭",
    "分享",
    "邮箱",
    "English",
    "EN",
    ">",
    ">>",
}
PAGINATION_TITLES = {"下一页", "下页", ">"}
AUTH_MARKERS = ("/cas/", "/cas?", "authserver", "login", "/sso", "统一身份认证", "oauth")
NAV_CONTAINER_RE = re.compile(
    r"(?:^|[\s_-])(?:nav|menu|sidebar|subnav|breadcrumb|crumb|left-nav|top-nav)"
    r"(?:$|[\s_-])",
    re.IGNORECASE,
)
POLICY_TITLE_KEYWORDS = (
    "办法",
    "规定",
    "细则",
    "章程",
    "制度",
    "意见",
    "规范",
    "条例",
    "规则",
    "标准",
    "守则",
    "方案",
)


class CrawlSkipped(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CrawlAuthExpired(CrawlSkipped):
    """登录会话缺失或失效；调用方应跳过认证栏目但不影响公开栏目。"""


class CrawlError(RuntimeError):
    pass


@dataclass(slots=True)
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content_type: str
    content: bytes
    fetched_at: datetime


@dataclass(slots=True)
class LinkInfo:
    url: str
    title: str
    raw_title: str
    kind: str
    listing_date: date | None = None


@dataclass(slots=True)
class ListingSeed:
    portal: str
    category: str
    url: str
    notice_type: str | None = None
    discover_subcategories: bool = False
    max_pages: int = 1
    title_filter: tuple[str, ...] = field(default_factory=tuple)
    requires_auth: bool = False


def is_allowed_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and (parsed.hostname or "").lower() in ALLOWED_HOSTS


def is_auth_url(url: str) -> bool:
    lowered = unquote(url).lower()
    return any(marker in lowered for marker in AUTH_MARKERS)


def looks_like_js_shell(html: bytes) -> bool:
    try:
        text = html.decode("utf-8", errors="ignore")
    except Exception:
        return False
    lowered = text.lower()
    if "window.location" not in lowered and "enable javascript" not in lowered:
        return False
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(["script", "style"]):
        tag.decompose()
    visible = " ".join(soup.get_text(" ", strip=True).split())
    return len(visible) < 120


def parse_date_from_text(text: str) -> date | None:
    match = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?", text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def clean_title_and_date(raw_title: str) -> tuple[str, date | None]:
    """清洗列表标题中的日期、文号与“关于印发《…》的通知”包装。"""

    title = " ".join(raw_title.replace("　", " ").split()).strip(" ·•-—")
    listing_date: date | None = None
    date_match = TRAILING_DATE_RE.search(title)
    if date_match:
        listing_date = parse_date_from_text(date_match.group(0))
        title = title[: date_match.start()].strip()

    title = DOC_NUMBER_TEXT_RE.sub("", title).strip(" ·-—")
    inner = INNER_TITLE_RE.search(title)
    if inner:
        title = inner.group("title").strip()
    title = re.sub(r"[（(]\s*[）)]", "", title).strip(" ·-—")
    return title or raw_title.strip(), listing_date


def is_policy_title(title: str) -> bool:
    return any(keyword in title for keyword in POLICY_TITLE_KEYWORDS)


def classify_kind(url: str, content_type: str | None = None) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".docx":
        return "docx"
    if suffix == ".doc":
        return "doc"
    if suffix == ".txt":
        return "txt"
    if suffix in {".htm", ".html", ".shtml"}:
        return "html"
    content_type = (content_type or "").lower()
    if "pdf" in content_type:
        return "pdf"
    if "wordprocessingml" in content_type:
        return "docx"
    if "msword" in content_type:
        return "doc"
    if "html" in content_type or not content_type:
        return "html"
    return "unknown"


def raw_suffix(kind: str) -> str:
    return {
        "html": ".html",
        "pdf": ".pdf",
        "docx": ".docx",
        "doc": ".doc",
        "txt": ".txt",
    }.get(kind, ".bin")


def _drop_navigation_regions(soup: BeautifulSoup) -> None:
    """移除导航/页脚区域，避免栏目菜单链接混入正文列表。"""

    for tag in soup.find_all(["header", "footer", "nav"]):
        tag.decompose()
    for tag in soup.find_all(True):
        if getattr(tag, "decomposed", False):
            continue
        classes = " ".join(str(item) for item in (tag.get("class") or []))
        element_id = str(tag.get("id") or "")
        if NAV_CONTAINER_RE.search(classes) or NAV_CONTAINER_RE.search(element_id):
            tag.decompose()


def _date_from_listing_context(anchor: Any) -> date | None:
    """日期常在 ``<a>`` 之外：向上找 li/tr，或检查紧邻的 span/td。"""

    container = anchor.find_parent(["li", "tr"])
    if container is not None:
        parsed = parse_date_from_text(container.get_text(" ", strip=True))
        if parsed is not None:
            return parsed

    for node in (anchor, anchor.parent):
        if node is None:
            continue
        for sibling in [*node.next_siblings, *node.previous_siblings]:
            if getattr(sibling, "name", None) not in {"span", "td"}:
                continue
            parsed = parse_date_from_text(sibling.get_text(" ", strip=True))
            if parsed is not None:
                return parsed
    return None


def extract_links(html: bytes, base_url: str) -> list[LinkInfo]:
    soup = BeautifulSoup(html, "lxml")
    _drop_navigation_regions(soup)
    links: list[LinkInfo] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href)
        if not is_allowed_url(absolute) or is_auth_url(absolute):
            continue
        text = " ".join(anchor.get_text(" ", strip=True).split())
        attr_title = " ".join(str(anchor.get("title", "")).split())
        raw_title = attr_title or text
        if not raw_title:
            continue
        title, listing_date = clean_title_and_date(raw_title)
        if not listing_date and text:
            _clean_text_title, listing_date = clean_title_and_date(text)
        if not listing_date:
            listing_date = _date_from_listing_context(anchor)
        kind = classify_kind(absolute)
        key = f"{absolute}|{title}"
        if key in seen:
            continue
        seen.add(key)
        links.append(
            LinkInfo(
                url=absolute,
                title=title,
                raw_title=raw_title,
                kind=kind,
                listing_date=listing_date,
            )
        )
    return links


def extract_pagination_urls(html: bytes, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    urls: list[str] = []
    for anchor in soup.find_all("a", href=True):
        text = " ".join(anchor.get_text(" ", strip=True).split())
        title_attr = " ".join(str(anchor.get("title", "")).split())
        if text not in PAGINATION_TITLES and title_attr not in PAGINATION_TITLES:
            continue
        absolute = urljoin(base_url, str(anchor["href"]))
        if is_allowed_url(absolute) and not is_auth_url(absolute):
            urls.append(absolute)
    return list(dict.fromkeys(urls))


class PoliteFetcher:
    """仅访问白名单域名的同步 HTTP 客户端，遵守 0.5–1.0 秒请求间隔。"""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        auth_state_path: Path | None = None,
        breaker_threshold: int = 2,
    ) -> None:
        self.client = httpx.Client(
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
            },
            timeout=httpx.Timeout(timeout),
            follow_redirects=False,
        )
        self._last_request_monotonic: float | None = None
        self.request_count = 0
        self.auth_cookie_count = 0
        self.breaker_threshold = max(1, int(breaker_threshold))
        self._host_failures: dict[str, int] = {}
        self._tripped_hosts: set[str] = set()
        self._tripped_skip_logged: set[str] = set()
        if auth_state_path is not None:
            self._load_auth_cookies(auth_state_path)

    @property
    def has_auth_session(self) -> bool:
        return self.auth_cookie_count > 0

    @property
    def tripped_hosts(self) -> set[str]:
        return set(self._tripped_hosts)

    def _record_host_failure(self, host: str) -> None:
        failures = self._host_failures.get(host, 0) + 1
        self._host_failures[host] = failures
        if failures >= self.breaker_threshold and host not in self._tripped_hosts:
            self._tripped_hosts.add(host)
            logging.getLogger(__name__).warning(
                "域名 %s 连续 %s 次连接超时或不可达，本次抓取已熔断，后续该域名请求将直接跳过",
                host,
                failures,
            )

    @staticmethod
    def _host_key(url: str) -> str:
        return (urlparse(url).hostname or "").lower()

    def _load_auth_cookies(self, path: Path) -> None:
        """从 Playwright storage_state 读取 Cookie；文件不可用时仅记录日志。"""

        logger = logging.getLogger(__name__)
        if not path.exists():
            logger.info("未找到教务处登录会话：%s", path)
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("教务处登录会话无法读取：%s（%s）", path, exc)
            return

        cookies = payload.get("cookies", []) if isinstance(payload, dict) else []
        for cookie in cookies:
            if not isinstance(cookie, dict):
                continue
            name = str(cookie.get("name") or "").strip()
            value = str(cookie.get("value") or "")
            domain = str(cookie.get("domain") or "").strip()
            cookie_path = str(cookie.get("path") or "/")
            if not name or not domain:
                continue
            self.client.cookies.set(name, value, domain=domain, path=cookie_path)
            self.auth_cookie_count += 1
        if self.auth_cookie_count:
            logger.info("已加载教务处登录会话 Cookie %s 条", self.auth_cookie_count)
        else:
            logger.warning("教务处登录会话中没有可用 Cookie：%s", path)

    def close(self) -> None:
        self.client.close()

    def _pause(self) -> None:
        if self._last_request_monotonic is not None:
            target = random.uniform(0.5, 1.0)
            elapsed = time.monotonic() - self._last_request_monotonic
            if elapsed < target:
                time.sleep(target - elapsed)

    def _get_once(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        logger = logging.getLogger(__name__)
        host = self._host_key(url)
        last_error: httpx.HTTPError | None = None
        for attempt in range(2):
            self._pause()
            try:
                response = (
                    self.client.get(url, headers=headers)
                    if headers
                    else self.client.get(url)
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError)):
                    self._record_host_failure(host)
                    if host in self._tripped_hosts:
                        break
                if attempt == 0:
                    logger.info("请求超时或连接异常，1 秒后重试：%s（%s）", url, exc)
                    time.sleep(1.0)
                    continue
                break
            finally:
                self._last_request_monotonic = time.monotonic()
                self.request_count += 1

            self._host_failures[host] = 0
            if response.status_code in {429, 500, 502, 503, 504} and attempt == 0:
                logger.info("HTTP %s，1 秒后重试：%s", response.status_code, url)
                time.sleep(1.0)
                continue
            return response

        raise CrawlError(f"请求失败：{url}（{last_error or '服务端异常'}）")

    def fetch(self, url: str, *, referer: str | None = None) -> FetchResult:
        if not is_allowed_url(url):
            raise CrawlSkipped("非白名单域名")
        if is_auth_url(url):
            raise CrawlAuthExpired("统一身份认证页面")

        current = url
        for _redirect in range(6):
            host = self._host_key(current)
            if host in self._tripped_hosts:
                if host not in self._tripped_skip_logged:
                    self._tripped_skip_logged.add(host)
                    logging.getLogger(__name__).warning(
                        "域名 %s 已熔断，本次跳过后续请求：%s", host, current
                    )
                raise CrawlSkipped(f"域名 {host} 连续超时或不可达，本次抓取已熔断")
            request_headers: dict[str, str] | None = None
            if referer:
                request_headers = {"Referer": referer}
            else:
                lowered_current = unquote(current).lower()
                if any(
                    marker in lowered_current
                    for marker in ("download.jsp", "downloadattachurl", "wbfileid")
                ):
                    parsed_current = urlparse(current)
                    request_headers = {
                        "Referer": f"{parsed_current.scheme}://{parsed_current.netloc}/"
                    }
            response = self._get_once(current, headers=request_headers)
            if response.status_code in {401, 403}:
                raise CrawlAuthExpired(
                    f"HTTP {response.status_code}，登录会话可能已过期或无访问权限"
                )
            if response.is_redirect:
                target = response.headers.get("Location", "")
                next_url = urljoin(current, target)
                if not is_allowed_url(next_url):
                    raise CrawlSkipped("跳转至非白名单域名")
                if is_auth_url(next_url):
                    raise CrawlAuthExpired("跳转至统一身份认证，登录会话已失效")
                current = next_url
                continue

            content_type = response.headers.get("Content-Type", "")
            content = response.content
            if len(content) > MAX_DOWNLOAD_BYTES:
                raise CrawlError(f"文件超过 50MB 限制：{current}")
            if "html" in content_type.lower() and looks_like_js_shell(content):
                raise CrawlSkipped("纯 JavaScript 动态页，未发现服务端渲染正文")
            return FetchResult(
                url=url,
                final_url=str(response.url),
                status_code=response.status_code,
                content_type=content_type,
                content=content,
                fetched_at=datetime.now(UTC),
            )
        raise CrawlError(f"重定向次数过多：{url}")


class ManifestStore:
    """以 source_url 为键增量维护清单，保留人工修改并支持断点续抓。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.items: list[dict[str, Any]] = []
        self.by_url: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            import json

            payload = json.loads(self.path.read_text(encoding="utf-8-sig"))
            items = payload.get("items", []) if isinstance(payload, dict) else payload
            if isinstance(items, list):
                self.items = [item for item in items if isinstance(item, dict)]
                self.by_url = {
                    str(item["source_url"]): item
                    for item in self.items
                    if item.get("source_url")
                }
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("旧清单无法读取，将重新生成：%s", self.path)

    def get(self, source_url: str) -> dict[str, Any] | None:
        return self.by_url.get(source_url)

    def upsert(self, item: dict[str, Any]) -> None:
        source_url = str(item.get("source_url") or "")
        if not source_url:
            return
        existing = self.by_url.get(source_url)
        if existing is None:
            self.items.append(item)
            self.by_url[source_url] = item
            return

        merged = dict(existing)
        for key, value in item.items():
            if value not in (None, "", [], {}) or key not in merged:
                merged[key] = value
        for index, current in enumerate(self.items):
            if current.get("source_url") == source_url:
                self.items[index] = merged
                break
        self.by_url[source_url] = merged

    def save(self, *, mode: str) -> None:
        write_manifest_json(
            self.path,
            self.items,
            extra={
                "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "mode": mode,
            },
        )


def save_raw_file(
    raw_root: Path,
    portal: str,
    source_url: str,
    content: bytes,
    kind: str,
) -> tuple[Path, Path]:
    """保存原始响应，返回 (绝对路径, 相对仓库根目录路径)。"""

    portal_dir = raw_root / portal
    portal_dir.mkdir(parents=True, exist_ok=True)
    suffix = raw_suffix(kind)
    filename = f"{hashlib.sha1(source_url.encode('utf-8')).hexdigest()[:16]}{suffix}"
    absolute = portal_dir / filename
    temporary = absolute.with_name(f"{absolute.name}.tmp")
    temporary.write_bytes(content)
    temporary.replace(absolute)
    try:
        relative = absolute.relative_to(PROJECT_ROOT)
    except ValueError:
        relative = absolute
    return absolute, relative


def setup_script_logging(name: str, log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(stream)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger
