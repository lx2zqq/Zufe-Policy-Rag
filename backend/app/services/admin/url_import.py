"""管理员网址/文件预览解析服务（含 SSRF 域名与 IP 白名单防护）。"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from app.core.errors import AppError
from app.services.admin.policy_admin import MAX_UPLOAD_BYTES
from app.services.ingestion.image_notices import (
    _is_forbidden_ip,
    _resolve_host_ips,
    is_dynamic_attachment_url,
)
from app.services.ingestion.metadata_extractor import extract_metadata
from app.services.ingestion.parser import _decode_html_bytes, parse_document
from app.services.ingestion.zufe_auth import (
    BROWSER_REQUEST_HEADERS,
    DEFAULT_COOKIE_DOMAIN,
    DEFAULT_COOKIE_PATH,
    _cookie_matches_host,
    _is_auth_url,
    _is_zufe_host,
    _looks_like_cas_login_page,
    _normalize_verify_domain,
    load_saved_zufe_cookies,
)

ImportTarget = Literal["policy", "notice"]
logger = logging.getLogger(__name__)

IMPORT_TIMEOUT_SECONDS = 25.0
MAX_IMPORT_REDIRECTS = 5
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
ATTACHMENT_STUB_MAX_CHARS = 120
ATTACHMENT_SUFFIXES = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".txt"}
POLICY_MAIN_ATTACHMENT_SUFFIXES = {".pdf", ".docx"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
IMAGE_SOURCE_ATTRIBUTES = ("orisrc", "data-original", "vurl", "src")
DYNAMIC_ATTACHMENT_MARKERS = ("download.jsp", "downloadattachurl", "wbfileid")
CONTENT_CONTAINER_SELECTORS = (
    "#vsb_content",
    ".v_news_content",
    "article",
    ".article",
    "#content",
)
TITLE_SELECTORS = (
    "h1",
    ".v_news_title",
    ".article-title",
    ".news-title",
    ".content-title",
    "#title",
)
SITE_TITLE_SUFFIX_RE = re.compile(
    r"\s*[-_–—|]\s*(?:浙江财经大学|教务处|学生处|学生工作处|信息公开网|本科生院|研究生院).*$"
)
DATE_LABEL_RE = re.compile(
    r"(?:发布时间|发布日期|发文日期|发布)[：:\s]*(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?"
)
PLAIN_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?")
ATTACHMENT_TITLE_HINTS = ("附件", "全文", "下载", "正文")


@dataclass(slots=True)
class ImportPreviewResult:
    target: ImportTarget
    title: str | None = None
    doc_number: str | None = None
    notice_type: Literal["notice", "calendar"] | None = None
    source_portal: Literal["open", "zufe", "xsgl", "jwc"] = "jwc"
    source_url: str | None = None
    attachment_url: str | None = None
    publish_date: date | None = None
    issue_date: date | None = None
    effective_date: date | None = None
    status: Literal["effective", "repealed", "pending_review"] | None = None
    applicable_grades: list[str] = field(default_factory=list)
    applicable_student_types: list[str] = field(default_factory=list)
    content: str = ""
    attachment_links: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
        return True
    except ValueError:
        return False


async def validate_import_url(url: str) -> str:
    """校验 http(s) 官方域名白名单及 DNS 解析后的全部 IP，阻断 SSRF 目标。"""

    candidate = (url or "").strip()
    if not candidate:
        raise AppError(422, "INVALID_IMPORT_URL", "请输入要识别的网页链接")
    if "\\" in candidate or any(ch.isspace() for ch in candidate):
        raise AppError(422, "INVALID_IMPORT_URL", "网页链接格式不正确")

    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(422, "INVALID_IMPORT_URL", "仅支持 http:// 或 https:// 开头的网页链接")
    if parsed.username or parsed.password:
        raise AppError(422, "INVALID_IMPORT_URL", "网页链接不允许携带账号认证信息")

    host = parsed.hostname.lower().rstrip(".")
    if _is_ip_literal(host) or not _is_zufe_host(host):
        raise AppError(
            422,
            "INVALID_IMPORT_URL",
            "仅支持导入浙江财经大学官方域名（*.zufe.edu.cn）下的网页或文档",
        )

    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise AppError(422, "INVALID_IMPORT_URL", "网页链接端口不合法") from exc

    try:
        addresses = await _resolve_host_ips(host, port)
    except OSError as exc:
        raise AppError(422, "INVALID_IMPORT_URL", f"无法解析该网址域名：{host}") from exc
    if not addresses:
        raise AppError(422, "INVALID_IMPORT_URL", f"网址域名解析结果为空：{host}")

    for raw_address in addresses:
        try:
            ip = ipaddress.ip_address(raw_address.split("%", 1)[0])
        except ValueError as exc:
            raise AppError(422, "INVALID_IMPORT_URL", "网址域名解析结果不合法") from exc
        if _is_forbidden_ip(ip):
            raise AppError(422, "INVALID_IMPORT_URL", "禁止访问内网、本地或受限地址")
    return candidate


def _infer_source_portal(url: str | None, target: ImportTarget) -> Literal["open", "zufe", "xsgl", "jwc"]:
    host = (urlparse(url or "").hostname or "").lower()
    if "xsgl." in host:
        return "xsgl"
    if target == "notice":
        return "jwc"
    if "open." in host:
        return "open"
    if "jwc." in host:
        return "jwc"
    if "www." in host:
        return "zufe"
    return "open"


def _infer_notice_type(title: str | None) -> Literal["notice", "calendar"]:
    return "calendar" if title and "校历" in title else "notice"


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").replace("　", " ").split()).strip()


def _parse_iso_date(text: str) -> date | None:
    match = PLAIN_DATE_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _clean_page_title(raw: str) -> str:
    cleaned = _clean_text(raw)
    cleaned = SITE_TITLE_SUFFIX_RE.sub("", cleaned).strip(" -_–—|")
    return cleaned


def _extract_html_title(html: bytes, fallback: str | None = None) -> str | None:
    decoded, _warning = _decode_html_bytes(html)
    soup = BeautifulSoup(decoded, "lxml")
    for selector in TITLE_SELECTORS:
        node = soup.select_one(selector)
        if node is None:
            continue
        text = _clean_page_title(node.get_text(" ", strip=True))
        if 2 <= len(text) <= 200:
            return text
    if soup.title and soup.title.string:
        title_text = _clean_page_title(soup.title.string)
        if title_text:
            return title_text
    if fallback:
        return _clean_page_title(fallback) or fallback.strip()
    return None


def _extract_html_publish_date(html: bytes) -> date | None:
    decoded, _warning = _decode_html_bytes(html)
    match = DATE_LABEL_RE.search(decoded)
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            pass
    soup = BeautifulSoup(decoded, "lxml")
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or meta.get("property") or "").lower()
        if name in {"pubdate", "publishdate", "article:published_time", "og:release_date"}:
            parsed = _parse_iso_date(str(meta.get("content") or ""))
            if parsed is not None:
                return parsed
    return None


def _fallback_attachment_name(url: str) -> str:
    if is_dynamic_attachment_url(url):
        return ""
    name = unquote(Path(urlparse(url).path).name)
    if not name or name.lower().endswith((".jsp", ".do", ".action")):
        return ""
    return _clean_text(name)


def _extract_html_attachments(
    html: bytes,
    base_url: str,
    *,
    notice_type: str = "notice",
) -> list[dict[str, str]]:
    decoded, _warning = _decode_html_bytes(html)
    soup = BeautifulSoup(decoded, "lxml")
    container = None
    for selector in CONTENT_CONTAINER_SELECTORS:
        container = soup.select_one(selector)
        if container is not None:
            break
    scope = container or soup

    urls: list[dict[str, str]] = []
    seen: set[str] = set()
    image_index = 0

    def add(
        raw_url: str,
        suffixes: set[str],
        *,
        allow_dynamic: bool = False,
        name: str = "",
        is_image: bool = False,
    ) -> None:
        nonlocal image_index
        trimmed = raw_url.strip()
        if not trimmed or trimmed.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            return
        absolute = urljoin(base_url, trimmed)
        parsed = urlparse(absolute)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or "\\" in absolute
            or any(ch.isspace() for ch in absolute)
            or not _is_zufe_host(host)
            or _is_ip_literal(host)
            or absolute in seen
        ):
            return
        suffix = Path(parsed.path).suffix.lower()
        lowered = unquote(absolute).lower()
        is_dynamic = allow_dynamic and any(
            marker in lowered for marker in DYNAMIC_ATTACHMENT_MARKERS
        )
        if suffix not in suffixes and not is_dynamic:
            return
        seen.add(absolute)
        if is_image:
            image_index += 1
            base_name = "校历原图" if notice_type == "calendar" else "通知原图"
            resolved_name = base_name if image_index == 1 else f"{base_name} {image_index}"
        else:
            resolved_name = _clean_text(name) or _fallback_attachment_name(absolute)
        urls.append({"name": resolved_name, "url": absolute})

    for anchor in scope.find_all("a", href=True):
        visible = _clean_text(anchor.get_text(" ", strip=True))
        attr_title = _clean_text(anchor.get("title"))
        add(
            str(anchor["href"]),
            ATTACHMENT_SUFFIXES,
            allow_dynamic=True,
            name=visible or attr_title,
        )
    for image in scope.find_all("img"):
        alt_text = _clean_text(image.get("alt"))
        for attribute in IMAGE_SOURCE_ATTRIBUTES:
            source = image.get(attribute)
            if not source:
                continue
            add(
                str(source),
                IMAGE_SUFFIXES,
                name=alt_text,
                is_image=True,
            )
    return urls


def _pick_main_policy_attachment(attachments: list[dict[str, str]]) -> str | None:
    candidates: list[tuple[int, int, str]] = []
    for item in attachments:
        url = item.get("url") or ""
        name = item.get("name") or ""
        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix not in POLICY_MAIN_ATTACHMENT_SUFFIXES:
            continue
        hinted = any(token in name for token in ATTACHMENT_TITLE_HINTS)
        kind_rank = 0 if suffix == ".pdf" else 1
        candidates.append((0 if hinted else 1, kind_rank, url))
    if not candidates:
        return None
    return min(candidates)[2]


def _needs_policy_attachment(text: str, parse_error: str | None) -> bool:
    if parse_error:
        return True
    stripped = (text or "").strip()
    if len(stripped) <= ATTACHMENT_STUB_MAX_CHARS:
        return True
    return len(stripped) <= 300 and any(
        token in stripped for token in ("详见附件", "见附件", "附件为准")
    )


def _is_html_response(url: str, content_type: str | None) -> bool:
    lowered = (content_type or "").lower()
    if "html" in lowered or "xhtml" in lowered:
        return True
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix in {".htm", ".html", ".shtml", ".jsp", ".xhtml"}


def _auth_required_error() -> AppError:
    return AppError(
        422,
        "ZUFE_AUTH_REQUIRED",
        "该页面需要教务处校内登录凭证，请先在管理中心更新教务处登录后重试",
    )


async def _fetch_validated_bytes(
    url: str,
    *,
    client: httpx.AsyncClient,
    cookie_domains: list[str],
) -> tuple[bytes, str, str]:
    current = await validate_import_url(url)
    for hop in range(MAX_IMPORT_REDIRECTS + 1):
        if _is_auth_url(current):
            parsed_auth = urlparse(current)
            auth_host = (parsed_auth.hostname or "").lower().rstrip(".")
            if not any(_cookie_matches_host(d, auth_host) for d in cookie_domains):
                raise _auth_required_error()
        async with client.stream("GET", current, follow_redirects=False) as response:
            if response.status_code in REDIRECT_STATUS_CODES:
                location = response.headers.get("location", "").strip()
                if not location:
                    raise AppError(
                        422,
                        "IMPORT_FETCH_FAILED",
                        f"页面跳转地址缺失（HTTP {response.status_code}）",
                    )
                # 先校验重定向目标域名与解析 IP，避免外域或内网 /login 误报为校内登录过期。
                next_url = await validate_import_url(urljoin(current, location))
                if hop >= MAX_IMPORT_REDIRECTS:
                    raise AppError(422, "IMPORT_FETCH_FAILED", "页面跳转次数过多，无法识别")
                if _is_auth_url(next_url):
                    next_host = (urlparse(next_url).hostname or "").lower().rstrip(".")
                    if not any(_cookie_matches_host(d, next_host) for d in cookie_domains):
                        raise _auth_required_error()
                current = next_url
                continue

            if _is_auth_url(str(response.url)):
                raise _auth_required_error()
            if response.status_code in {401, 403}:
                raise _auth_required_error()
            if response.status_code >= 400:
                raise AppError(
                    422,
                    "IMPORT_FETCH_FAILED",
                    f"网页访问失败（HTTP {response.status_code}），请确认链接可正常打开",
                )

            content_length = response.headers.get("content-length")
            if (
                content_length
                and content_length.isdigit()
                and int(content_length) > MAX_UPLOAD_BYTES
            ):
                raise AppError(413, "FILE_TOO_LARGE", "目标网页或文档超过 20MB 限制")

            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                if len(chunks) + len(chunk) > MAX_UPLOAD_BYTES:
                    raise AppError(413, "FILE_TOO_LARGE", "目标网页或文档超过 20MB 限制")
                chunks.extend(chunk)
            content_type = response.headers.get("Content-Type", "")
            return bytes(chunks), content_type, str(response.url)

    raise AppError(422, "IMPORT_FETCH_FAILED", "页面跳转次数过多，无法识别")


async def _fetch_with_saved_cookies(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    auth_state_path: str | Path | None = None,
) -> tuple[bytes, str, str, list[str], httpx.AsyncClient, bool]:
    saved_cookies = load_saved_zufe_cookies(auth_state_path)
    cookie_domains = [
        _normalize_verify_domain(cookie.get("domain")) for cookie in saved_cookies
    ]
    owns_client = client is None
    active_client = client or httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=IMPORT_TIMEOUT_SECONDS,
        headers=dict(BROWSER_REQUEST_HEADERS),
    )
    for cookie, domain in zip(saved_cookies, cookie_domains, strict=True):
        name = str(cookie.get("name") or "").strip()
        if not name:
            continue
        active_client.cookies.set(
            name,
            str(cookie.get("value", "")),
            domain=domain or DEFAULT_COOKIE_DOMAIN,
            path=str(cookie.get("path") or DEFAULT_COOKIE_PATH),
        )
    return (
        *await _fetch_validated_bytes(
            url,
            client=active_client,
            cookie_domains=cookie_domains,
        ),
        cookie_domains,
        active_client,
        owns_client,
    )


async def preview_url_import(
    url: str,
    *,
    target: ImportTarget,
    client: httpx.AsyncClient | None = None,
    auth_state_path: str | Path | None = None,
) -> ImportPreviewResult:
    """抓取并解析官方网页或文档，返回结构化预填结果，不写入数据库。"""

    validated = await validate_import_url(url)
    owns_client = False
    active_client: httpx.AsyncClient | None = client
    try:
        data, content_type, final_url, cookie_domains, active_client, owns_client = (
            await _fetch_with_saved_cookies(
                validated,
                client=client,
                auth_state_path=auth_state_path,
            )
        )
        is_html = _is_html_response(final_url, content_type)
        if is_html:
            decoded, _ = _decode_html_bytes(data)
            if _looks_like_cas_login_page(decoded):
                raise _auth_required_error()

        filename = Path(urlparse(final_url).path).name or (
            "page.html" if is_html else "document"
        )
        parsed = parse_document(
            data,
            filename=filename,
            content_type=content_type,
            source_url=final_url,
        )
        html_title = _extract_html_title(data, parsed.title) if is_html else parsed.title
        publish_date = _extract_html_publish_date(data) if is_html else None
        attachments = (
            _extract_html_attachments(
                data,
                final_url,
                notice_type=_infer_notice_type(html_title) if target == "notice" else "notice",
            )
            if is_html
            else []
        )
        warnings: list[str] = []
        content = parsed.text if parsed.ok else ""
        attachment_url: str | None = None

        if target == "policy" and is_html and _needs_policy_attachment(content, parsed.parse_error):
            main_attachment = _pick_main_policy_attachment(attachments)
            if main_attachment:
                try:
                    att_data, att_type, att_final_url = await _fetch_validated_bytes(
                        main_attachment,
                        client=active_client,
                        cookie_domains=cookie_domains,
                    )
                    if _is_html_response(att_final_url, att_type):
                        att_decoded, _ = _decode_html_bytes(att_data)
                        if _looks_like_cas_login_page(att_decoded):
                            raise _auth_required_error()
                    att_name = Path(urlparse(att_final_url).path).name or "attachment.pdf"
                    att_parsed = parse_document(
                        att_data,
                        filename=att_name,
                        content_type=att_type,
                        source_url=att_final_url,
                    )
                    if att_parsed.ok and att_parsed.text.strip():
                        content = att_parsed.text
                        attachment_url = att_final_url
                        if not html_title and att_parsed.title:
                            html_title = att_parsed.title
                        warnings.append("网页正文较短，已自动解析所附正文文档，请核对内容。")
                except AppError as exc:
                    warnings.append(f"主附件自动解析未成功：{exc.message}")

        source_portal = _infer_source_portal(final_url, target)
        if target == "notice":
            notice_type = _infer_notice_type(html_title)
            has_image = any(
                Path(urlparse(item["url"]).path).suffix.lower() in IMAGE_SUFFIXES
                for item in attachments
            )
            if not content.strip() and has_image:
                warnings.append("该页面正文主要为图片，保存后可按需核对或补充正文。")
            elif parsed.parse_error and not content.strip():
                warnings.append(f"未能自动提取正文：{parsed.parse_error}")
            return ImportPreviewResult(
                target="notice",
                title=(html_title or "")[:500] or None,
                notice_type=notice_type,
                source_portal=source_portal,
                source_url=final_url,
                publish_date=publish_date,
                content=content,
                attachment_links=attachments,
                warnings=warnings,
            )

        extracted = extract_metadata(content, title_hint=html_title) if content else None
        warnings.extend(extracted.warnings if extracted else [])
        if parsed.parse_error and not content.strip():
            warnings.append(f"未能自动提取正文：{parsed.parse_error}")
        return ImportPreviewResult(
            target="policy",
            title=(html_title or (extracted.title if extracted else None) or "")[:500] or None,
            doc_number=extracted.doc_number if extracted else None,
            source_portal=source_portal,
            source_url=final_url,
            attachment_url=attachment_url,
            issue_date=(extracted.issue_date if extracted else None) or publish_date,
            effective_date=extracted.effective_date if extracted else None,
            status=extracted.status if extracted else "pending_review",
            applicable_grades=list(extracted.applicable_grades) if extracted else [],
            applicable_student_types=list(extracted.applicable_student_types) if extracted else [],
            content=content,
            attachment_links=attachments,
            warnings=list(dict.fromkeys(w for w in warnings if w)),
        )
    except AppError:
        raise
    except httpx.HTTPError as exc:
        logger.warning("网址导入抓取失败 url=%s err=%s", validated, exc)
        raise AppError(422, "IMPORT_FETCH_FAILED", "网页访问失败，请确认链接可正常打开后重试") from exc
    finally:
        if owns_client and active_client is not None:
            await active_client.aclose()


def preview_file_import(
    data: bytes,
    *,
    filename: str,
    content_type: str | None,
    target: ImportTarget,
) -> ImportPreviewResult:
    """解析管理员本地上传的文件，返回预填字段，不写入数据库。"""

    if not data:
        raise AppError(422, "EMPTY_FILE", "上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppError(413, "FILE_TOO_LARGE", "上传文件不得超过 20MB")

    parsed = parse_document(data, filename=filename, content_type=content_type)
    if not parsed.ok:
        raise AppError(
            422,
            "IMPORT_PARSE_FAILED",
            f"文件解析失败：{parsed.parse_error or '不支持该文件格式'}",
        )

    is_html = parsed.file_type == "html"
    title = (
        _extract_html_title(data, parsed.title)
        if is_html
        else (parsed.title or Path(filename).stem or None)
    )
    publish_date = _extract_html_publish_date(data) if is_html else None

    if target == "notice":
        return ImportPreviewResult(
            target="notice",
            title=(title or "")[:500] or None,
            notice_type=_infer_notice_type(title),
            source_portal="jwc",
            publish_date=publish_date,
            content=parsed.text,
        )

    extracted = extract_metadata(parsed.text, title_hint=title)
    return ImportPreviewResult(
        target="policy",
        title=(title or extracted.title or Path(filename).stem or "")[:500] or None,
        doc_number=extracted.doc_number,
        source_portal="open",
        issue_date=extracted.issue_date or publish_date,
        effective_date=extracted.effective_date,
        status=extracted.status,
        applicable_grades=list(extracted.applicable_grades),
        applicable_student_types=list(extracted.applicable_student_types),
        content=parsed.text,
        warnings=list(extracted.warnings),
    )
