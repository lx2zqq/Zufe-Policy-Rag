"""限域学校官网公开页面实时检索，仅在本地无依据时兜底。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

ALLOWED_OFFICIAL_DOMAINS: tuple[str, ...] = (
    "www.zufe.edu.cn",
    "jwc.zufe.edu.cn",
    "xsgl.zufe.edu.cn",
    "open.zufe.edu.cn",
)
DEFAULT_ENDPOINTS: dict[str, str] = {
    "tavily": "https://api.tavily.com/search",
    "bocha": "https://api.bochaai.com/v1/web-search",
    "serper": "https://google.serper.dev/search",
    "deepseek": "https://api.deepseek.com/v1/tools/search",
}
MAX_RESULT_CONTENT_CHARS = 1600
WebSearchStatus = Literal["ok", "empty", "error", "disabled"]

_WEB_HEADING_PREFIX_RE = re.compile(r"^\s{0,3}#{1,6}(?:\s+|$)\s*")
_WEB_HEADING_SUFFIX_RE = re.compile(r"\s+#+\s*$")
_WEB_MARKDOWN_RULE_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_WEB_MARKDOWN_IMAGE_RE = re.compile(
    r"!\[[^\]\n]*\](?:\((?:[^()\n]|\([^()\n]*\))*\)|\[[^\]\n]*\])?"
)
_WEB_MARKDOWN_LINK_RE = re.compile(
    r"\[([^\]\n]*)\]\((?:[^()\n]|\([^()\n]*\))*\)"
)
_WEB_BREADCRUMB_RE = re.compile(
    r"^(?:您现在的位置|当前位置|您的位置)\s*[：:]"
    r"|^(?:网站)?首页\s*(?:>>|»|>)"
)
_WEB_BREADCRUMB_SEPARATOR_RE = re.compile(r"^(?:>>|»|>)$")
_WEB_HORIZONTAL_SPACE_RE = re.compile(
    "[ \\t\\f\\v\\u00a0\\u1680\\u2000-\\u200a\\u202f\\u205f\\u3000]+"
)
_WEB_ZERO_WIDTH_RE = re.compile("[\\u200b-\\u200d\\ufeff]")
_WEB_NAV_LINE_TEXTS = frozenset(
    {
        "index",
        "home",
        "首页",
        "网站首页",
        "学校首页",
        "返回首页",
        "浙财要闻",
        "学校要闻",
        "综合新闻",
        "校园新闻",
        "新闻动态",
        "媒体浙财",
        "通知公告",
        "学术动态",
        "专题专栏",
        "栏目导航",
        "网站导航",
    }
)
_WEB_NAV_LINE_MAX_CHARS = 120


@dataclass(slots=True)
class OfficialWebResult:
    title: str
    url: str
    content: str
    score: float = 0.0
    publish_date: str | None = None


@dataclass(slots=True)
class OfficialWebSearchOutcome:
    status: WebSearchStatus
    provider: str = "tavily"
    results: list[OfficialWebResult] = field(default_factory=list)
    error: str | None = None


def is_allowed_official_url(url: str) -> bool:
    """仅放行四个指定学校官网及其子域名，拒绝伪造后缀、userinfo 与非 http(s)。"""

    if not isinstance(url, str):
        return False
    candidate = url.strip()
    if not candidate or any(ch.isspace() for ch in candidate) or "\\" in candidate:
        return False
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    return any(
        host == domain or host.endswith(f".{domain}")
        for domain in ALLOWED_OFFICIAL_DOMAINS
    )


def _normalized_provider() -> str:
    return (settings.official_web_search_provider or "tavily").strip().lower()


def _resolve_api_key(provider: str) -> str:
    configured = settings.official_web_search_api_key.strip()
    if configured:
        return configured
    if provider == "deepseek":
        return settings.deepseek_api_key.strip()
    return ""


def _resolve_endpoint(provider: str) -> str:
    override = settings.official_web_search_base_url.strip()
    if override:
        return override
    if provider == "deepseek":
        base = (settings.deepseek_base_url or "https://api.deepseek.com").strip().rstrip("/")
        if base.endswith("/tools/search"):
            return base
        if base.endswith("/v1"):
            return f"{base}/tools/search"
        return f"{base}/v1/tools/search"
    return DEFAULT_ENDPOINTS[provider]


def official_web_search_configured() -> bool:
    if not settings.official_web_search_enabled:
        return False
    provider = _normalized_provider()
    if provider not in DEFAULT_ENDPOINTS:
        return False
    return bool(_resolve_api_key(provider))


def official_web_search_available(context: Any | None = None) -> bool:
    """工具是否应暴露给 Planner：开关、Key 与请求上下文均需满足。"""

    if context is not None and bool(getattr(context, "disable_web_search", False)):
        return False
    return official_web_search_configured()


def _site_filtered_query(query: str) -> str:
    sites = " OR ".join(f"site:{domain}" for domain in ALLOWED_OFFICIAL_DOMAINS)
    return f"{query} {sites}"


def _max_results() -> int:
    return max(1, min(int(settings.official_web_search_max_results), 20))


def _build_request(
    provider: str,
    query: str,
    *,
    api_key: str,
    max_results: int,
) -> tuple[dict[str, str], dict[str, Any]]:
    if provider == "tavily":
        return (
            {"Content-Type": "application/json"},
            {
                "api_key": api_key,
                "query": query,
                "max_results": max_results,
                "include_domains": list(ALLOWED_OFFICIAL_DOMAINS),
                "search_depth": "basic",
            },
        )
    if provider == "bocha":
        return (
            {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            {
                "query": _site_filtered_query(query),
                "summary": True,
                "count": max_results,
            },
        )
    if provider == "deepseek":
        return (
            {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            {
                "query": _site_filtered_query(query),
                "count": max_results,
                "need_content": True,
            },
        )
    return (
        {
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
        },
        {
            "q": _site_filtered_query(query),
            "num": max_results,
        },
    )


def _string_value(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_web_nav_line(line: str) -> bool:
    """仅识别明显的网页导航/栏目标签短行，避免误删正文。"""

    lowered = line.lower()
    if lowered in _WEB_NAV_LINE_TEXTS:
        return True
    if _WEB_BREADCRUMB_SEPARATOR_RE.match(line):
        return True
    return len(line) <= _WEB_NAV_LINE_MAX_CHARS and bool(
        _WEB_BREADCRUMB_RE.match(line)
    )


def _clean_web_content(text: str, title: str) -> str:
    """轻量清洗官网搜索结果中的 Markdown 标记与网页导航噪声。"""

    fallback = (title or "").strip()
    if not isinstance(text, str) or not text.strip():
        return fallback
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _WEB_ZERO_WIDTH_RE.sub("", normalized)
    cleaned_lines: list[str] = []
    for raw_line in normalized.split("\n"):
        line = _WEB_HORIZONTAL_SPACE_RE.sub(" ", raw_line).strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        line = _WEB_HEADING_PREFIX_RE.sub("", line, count=1)
        line = _WEB_HEADING_SUFFIX_RE.sub("", line).strip()
        if not line or _WEB_MARKDOWN_RULE_RE.match(line):
            continue
        line = _WEB_MARKDOWN_IMAGE_RE.sub("", line)
        line = _WEB_MARKDOWN_LINK_RE.sub(r"\1", line)
        line = _WEB_HORIZONTAL_SPACE_RE.sub(" ", line).strip()
        if not line or _is_web_nav_line(line):
            continue
        cleaned_lines.append(line)
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned_lines).strip())
    return cleaned or fallback


def _result_from_mapping(item: dict[str, Any]) -> OfficialWebResult | None:
    url = _string_value(item.get("url")) or _string_value(item.get("link"))
    if not url:
        return None
    title = (
        _string_value(item.get("title"))
        or _string_value(item.get("name"))
        or url
    )
    content = (
        _string_value(item.get("content"))
        or _string_value(item.get("snippet"))
        or _string_value(item.get("summary"))
        or _string_value(item.get("description"))
        or title
    )
    cleaned_content = _clean_web_content(content, title)
    raw_score = item.get("score")
    if raw_score is None:
        raw_score = item.get("rerank_score")
    try:
        score = float(raw_score) if raw_score is not None else 0.0
    except (TypeError, ValueError):
        score = 0.0
    publish_date = (
        _string_value(item.get("published_date"))
        or _string_value(item.get("datePublished"))
        or _string_value(item.get("publishedDate"))
        or _string_value(item.get("date"))
        or None
    )
    return OfficialWebResult(
        title=title[:300],
        url=url[:2000],
        content=cleaned_content[:MAX_RESULT_CONTENT_CHARS],
        score=score,
        publish_date=publish_date[:40] if publish_date else None,
    )


def _parse_results(provider: str, payload: Any) -> list[OfficialWebResult]:
    if not isinstance(payload, dict):
        return []
    raw_items: Any = []
    if provider == "tavily":
        raw_items = payload.get("results")
    elif provider == "serper":
        raw_items = payload.get("organic")
    elif provider == "deepseek":
        raw_items = payload.get("results")
    elif provider == "bocha":
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        web_pages = data.get("webPages") if isinstance(data, dict) else None
        if isinstance(web_pages, dict):
            raw_items = web_pages.get("value")
        if raw_items is None and isinstance(payload.get("results"), list):
            raw_items = payload.get("results")
    if not isinstance(raw_items, list):
        return []
    results: list[OfficialWebResult] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        parsed = _result_from_mapping(item)
        if parsed is not None:
            results.append(parsed)
    return results


async def search_official_web(
    query: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> OfficialWebSearchOutcome:
    """调用搜索 API 并二次过滤为非白名单结果；所有失败均降级返回，不抛异常。"""

    provider = _normalized_provider()
    if provider not in DEFAULT_ENDPOINTS:
        return OfficialWebSearchOutcome(
            status="error",
            provider=provider,
            error=f"不支持的官网检索提供商：{provider}",
        )
    normalized_query = (query or "").strip()
    if not normalized_query:
        return OfficialWebSearchOutcome(status="empty", provider=provider)
    if not official_web_search_configured():
        return OfficialWebSearchOutcome(
            status="disabled",
            provider=provider,
            error="官网实时检索未启用或未配置 API Key",
        )
    endpoint = _resolve_endpoint(provider)
    max_results = _max_results()
    api_key = _resolve_api_key(provider)
    headers, payload = _build_request(
        provider,
        normalized_query,
        api_key=api_key,
        max_results=max_results,
    )
    timeout = float(settings.official_web_search_timeout_seconds)
    try:
        if client is not None:
            response = await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=timeout,
            )
        else:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as http_client:
                response = await http_client.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                )
        response.raise_for_status()
        body = response.json()
    except Exception as exc:  # 网络/超时/响应异常统一优雅降级
        logger.warning("官网实时检索失败（%s）：%s", provider, exc)
        return OfficialWebSearchOutcome(
            status="error",
            provider=provider,
            error=f"{type(exc).__name__}: {str(exc)[:200]}",
        )
    raw_results = _parse_results(provider, body)
    filtered = [
        item for item in raw_results if is_allowed_official_url(item.url)
    ]
    if not filtered:
        return OfficialWebSearchOutcome(status="empty", provider=provider)
    return OfficialWebSearchOutcome(
        status="ok",
        provider=provider,
        results=filtered[:max_results],
    )
