"""纯图片通知/校历的多模态补解析。"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import logging
import mimetypes
import socket
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeSnapshot
from app.services.ingestion.notice_chunker import replace_notice_chunks
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.llm.deepseek import DeepSeekClient

logger = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
DYNAMIC_ATTACHMENT_MARKERS = ("download.jsp", "downloadattachurl", "wbfileid")
MAX_IMAGE_BYTES = 15 * 1024 * 1024
VISION_MAX_EDGE = 2048
VISION_RESIZE_THRESHOLD_BYTES = 2 * 1024 * 1024
VISION_JPEG_QUALITY = 85
PLACEHOLDER_CONTENTS = {"正文暂未采集", "正文以图片或附件形式发布"}
MAX_IMAGE_REDIRECTS = 5
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}


class ImageParseError(RuntimeError):
    """图片下载、格式识别或视觉转写失败。"""


@dataclass(slots=True)
class ImageNoticeStats:
    candidates: int = 0
    processed: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    updated_ids: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def render_report(self) -> str:
        lines = [
            "图片通知多模态解析完成",
            f"- 含图片的候选：{self.candidates}",
            f"- 实际处理：{self.processed}",
            f"- 成功补全正文：{self.updated}",
            f"- 跳过（已有正文）：{self.skipped}",
            f"- 失败：{self.failed}",
        ]
        if self.errors:
            lines.append("- 失败原因：")
            lines.extend(f"  - {message}" for message in self.errors[:10])
        return "\n".join(lines)


def attachment_url(link: Any) -> str | None:
    """兼容旧 ``list[str]`` 与新 ``[{name, url}]`` 附件结构。"""

    if isinstance(link, str):
        return link.strip() or None
    if isinstance(link, dict):
        url = link.get("url")
        if isinstance(url, str) and url.strip():
            return url.strip()
    return None


def is_image_attachment(link: Any) -> bool:
    url = attachment_url(link)
    if not url:
        return False
    if url.lower().startswith("data:image/"):
        return True
    path = unquote(urlparse(url).path).lower()
    return Path(path).suffix in IMAGE_SUFFIXES


def image_attachment_urls(links: Any) -> list[str]:
    if not isinstance(links, list):
        return []
    urls = [attachment_url(link) for link in links if is_image_attachment(link)]
    return [url for url in urls if url]


def image_bytes_to_data_uri(
    content: bytes,
    *,
    content_type: str | None = None,
    source_url: str | None = None,
) -> str:
    """把本地/远程图片字节转为 base64 data URI，避免校园网图片无法公网拉取。"""

    if not content:
        raise ImageParseError("图片内容为空")
    if len(content) > MAX_IMAGE_BYTES:
        raise ImageParseError("图片超过 15MB 限制")

    mime = _detect_mime(content, content_type, source_url)
    if not mime.startswith("image/"):
        raise ImageParseError(f"附件不是可识别图片：{mime or '未知类型'}")
    content, mime = _resize_for_vision(content, mime)
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _resize_for_vision(content: bytes, mime: str) -> tuple[bytes, str]:
    """校历大图先等比缩到长边 2048px 内并压缩为 JPEG，降低视觉输入体积。

    Pillow 缺失或图片无法解析时保留原图，不影响公开抓取与入库。
    """

    try:
        from PIL import Image
    except ImportError:
        logger.info("未安装 Pillow，图片保持原始大小发送")
        return content, mime

    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            width, height = image.size
            longest_edge = max(width, height)
            if longest_edge <= VISION_MAX_EDGE and len(content) <= VISION_RESIZE_THRESHOLD_BYTES:
                return content, mime
            if longest_edge > VISION_MAX_EDGE:
                ratio = VISION_MAX_EDGE / longest_edge
                image = image.resize(
                    (max(1, int(width * ratio)), max(1, int(height * ratio))),
                    Image.LANCZOS,
                )
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=VISION_JPEG_QUALITY, optimize=True)
            resized = buffer.getvalue()
    except Exception as exc:  # 压缩失败不得阻塞图片转写
        logger.warning("图片等比缩放失败，保留原图：%s", exc)
        return content, mime

    logger.info(
        "校历/通知图片已缩放压缩：%sx%s %.1fKB -> %.1fKB",
        width,
        height,
        len(content) / 1024,
        len(resized) / 1024,
    )
    return resized, "image/jpeg"


def _is_forbidden_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


async def _resolve_host_ips(host: str, port: int) -> list[str]:
    infos = await asyncio.to_thread(
        socket.getaddrinfo,
        host,
        port,
        type=socket.SOCK_STREAM,
    )
    return sorted({str(info[4][0]) for info in infos})


async def validate_remote_image_url(url: str) -> str:
    """校验 http(s) 图片地址协议与解析后的每个 IP，阻断 SSRF 目标。"""

    candidate = url.strip()
    if not candidate:
        raise ImageParseError("图片地址为空")
    if "\\" in candidate or any(ch.isspace() for ch in candidate):
        raise ImageParseError("图片地址格式不合法")
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ImageParseError("图片地址仅支持 http:// 或 https://")
    if parsed.username or parsed.password:
        raise ImageParseError("图片地址不允许携带认证信息")
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise ImageParseError("图片地址不允许指向本地主机")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ImageParseError("图片地址端口不合法") from exc
    try:
        addresses = await _resolve_host_ips(host, port)
    except OSError as exc:
        raise ImageParseError(f"图片域名解析失败：{host}") from exc
    if not addresses:
        raise ImageParseError(f"图片域名解析为空：{host}")
    for raw_address in addresses:
        try:
            ip = ipaddress.ip_address(raw_address.split("%", 1)[0])
        except ValueError as exc:
            raise ImageParseError(f"图片域名解析结果不合法：{host}") from exc
        if _is_forbidden_ip(ip):
            raise ImageParseError(f"图片地址指向受限网络：{host}")
    return candidate


def _resolve_local_image_path(
    value: str,
    *,
    base_dir: Path | None,
    allowed_dir: Path | None,
    allow_local: bool,
) -> Path:
    if not allow_local or allowed_dir is None:
        raise ImageParseError("不允许读取本地图片路径")
    root = Path(allowed_dir).expanduser().resolve()
    candidate = Path(value)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        base = Path(base_dir).expanduser().resolve() if base_dir is not None else root
        resolved = (base / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise ImageParseError("本地图片路径超出允许目录")
    return resolved


async def _download_remote_image(
    url: str,
    *,
    client: httpx.AsyncClient,
) -> tuple[bytes, str | None]:
    current = url
    for redirect_count in range(MAX_IMAGE_REDIRECTS + 1):
        current = await validate_remote_image_url(current)
        async with client.stream("GET", current, follow_redirects=False) as response:
            if response.status_code in REDIRECT_STATUS_CODES:
                location = response.headers.get("location")
                if not location:
                    raise ImageParseError(
                        f"图片重定向缺少目标地址：HTTP {response.status_code}"
                    )
                if redirect_count >= MAX_IMAGE_REDIRECTS:
                    raise ImageParseError("图片重定向次数过多")
                current = urljoin(current, location)
                continue
            if response.status_code >= 400:
                raise ImageParseError(f"图片下载失败：HTTP {response.status_code}")
            content_length = response.headers.get("content-length")
            if (
                content_length
                and content_length.isdigit()
                and int(content_length) > MAX_IMAGE_BYTES
            ):
                raise ImageParseError("图片超过 15MB 限制")
            # 流式读取并在超出上限时立即中止，避免异常大响应占满内存
            chunks = bytearray()
            async for chunk in response.aiter_bytes():
                if len(chunks) + len(chunk) > MAX_IMAGE_BYTES:
                    raise ImageParseError("图片超过 15MB 限制")
                chunks.extend(chunk)
            return bytes(chunks), response.headers.get("Content-Type")
    raise ImageParseError("图片重定向次数过多")


async def image_source_to_data_uri(
    source: str,
    *,
    base_dir: Path | None = None,
    allowed_dir: Path | None = None,
    allow_local: bool = True,
    client: httpx.AsyncClient | None = None,
) -> str:
    """支持 data URI、受控目录内本地文件与通过 SSRF 校验的 http(s) 地址。"""

    value = source.strip()
    if not value:
        raise ImageParseError("图片地址为空")
    if value.lower().startswith("data:image/"):
        return value

    if value.lower().startswith(("http://", "https://")):
        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0),
            follow_redirects=False,
            trust_env=False,
        )
        try:
            content, content_type = await _download_remote_image(
                value,
                client=http_client,
            )
        finally:
            if owns_client:
                await http_client.aclose()
        return image_bytes_to_data_uri(
            content,
            content_type=content_type,
            source_url=value,
        )

    scheme = urlparse(value).scheme.lower()
    is_windows_drive = len(scheme) == 1 and value[1:2] == ":"
    if scheme and not is_windows_drive:
        raise ImageParseError("图片地址仅支持 http://、https:// 或 data:image/")
    path = _resolve_local_image_path(
        value,
        base_dir=base_dir,
        allowed_dir=allowed_dir,
        allow_local=allow_local,
    )
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ImageParseError(f"本地图片读取失败：{path}") from exc
    return image_bytes_to_data_uri(content, source_url=str(path))


async def transcribe_image_links(
    title: str,
    attachment_links: Any,
    *,
    client: DeepSeekClient,
    base_dir: Path | None = None,
    allowed_dir: Path | None = None,
    allow_local: bool = True,
    max_images: int = 3,
) -> tuple[str, str]:
    """依次尝试附件图片，返回首个成功转写文本与来源 URL。"""

    urls = image_attachment_urls(attachment_links)
    if not urls:
        raise ImageParseError("通知未包含可识别的图片附件")

    errors: list[str] = []
    for url in urls[:max_images]:
        try:
            # 先由本地 HTTP 客户端下载并转 base64，避免把校园网外链交给模型服务端抓取。
            data_uri = await image_source_to_data_uri(
                url,
                base_dir=base_dir,
                allowed_dir=allowed_dir,
                allow_local=allow_local,
            )
            text = await client.extract_image_text(data_uri, title=title)
            if text.strip():
                return text.strip(), url
            errors.append(f"{url}：模型返回空结果")
        except Exception as exc:  # 单张图片失败继续尝试下一张
            errors.append(f"{url}：{exc}")
    raise ImageParseError("；".join(errors) or "图片转写失败")


async def transcribe_notice_images(
    notice: NoticeSnapshot,
    *,
    client: DeepSeekClient,
    base_dir: Path | None = None,
    allowed_dir: Path | None = None,
    allow_local: bool = True,
    max_images: int = 3,
) -> tuple[str, str]:
    return await transcribe_image_links(
        notice.title,
        notice.attachment_links or [],
        client=client,
        base_dir=base_dir,
        allowed_dir=allowed_dir,
        allow_local=allow_local,
        max_images=max_images,
    )


def needs_image_parse(notice: NoticeSnapshot, *, force: bool = False) -> bool:
    if not image_attachment_urls(notice.attachment_links or []):
        return False
    if force:
        return True
    content = (notice.content or "").strip()
    if not content:
        return True
    if content == (notice.title or "").strip():
        return True
    if content in PLACEHOLDER_CONTENTS:
        return True
    # 校历页面常只剩导航或标题，短正文不足以回答学期与考试安排。
    return notice.notice_type == "calendar" and len(content) < 120


async def parse_image_notices(
    session: AsyncSession,
    *,
    client: DeepSeekClient,
    limit: int | None = None,
    force: bool = False,
    base_dir: Path | None = None,
    allowed_dir: Path | None = None,
    allow_local: bool = True,
    notice_ids: Sequence[int] | None = None,
) -> ImageNoticeStats:
    """对数据库中纯图片通知/校历执行一次多模态补解析。"""

    stats = ImageNoticeStats()
    statement = select(NoticeSnapshot).order_by(NoticeSnapshot.id)
    if notice_ids is not None:
        if not notice_ids:
            return stats
        statement = statement.where(NoticeSnapshot.id.in_(list(notice_ids)))
    notices = list(await session.scalars(statement))
    for notice in notices:
        if not image_attachment_urls(notice.attachment_links or []):
            continue
        stats.candidates += 1
        if not needs_image_parse(notice, force=force):
            stats.skipped += 1
            continue
        if limit is not None and stats.processed >= limit:
            break

        stats.processed += 1
        try:
            text, _source = await transcribe_notice_images(
                notice,
                client=client,
                base_dir=base_dir,
                allowed_dir=allowed_dir,
                allow_local=allow_local,
            )
        except Exception as exc:
            stats.failed += 1
            if len(stats.errors) < 10:
                stats.errors.append(f"《{notice.title}》：{exc}")
            continue

        notice.content = text
        notice.content_hash = compute_notice_content_hash(
            notice.title,
            notice.content,
            notice.attachment_links,
        )
        notice.embedding = None
        await replace_notice_chunks(session, notice)
        stats.updated += 1
        stats.updated_ids.append(notice.id)

    return stats


def _detect_mime(
    content: bytes,
    content_type: str | None,
    source_url: str | None,
) -> str:
    header_mime = (content_type or "").split(";", 1)[0].strip().lower()
    if header_mime.startswith("image/"):
        return header_mime

    magic_mime = _mime_from_magic(content)
    if magic_mime:
        return magic_mime

    if source_url:
        guessed, _encoding = mimetypes.guess_type(source_url)
        if guessed:
            return guessed
    return header_mime


def _mime_from_magic(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content.startswith(b"BM"):
        return "image/bmp"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_dynamic_attachment_url(url: str) -> bool:
    lowered = unquote(url).lower()
    return any(marker in lowered for marker in DYNAMIC_ATTACHMENT_MARKERS)
