"""通知 URL 永久黑名单：删除通知后阻止爬虫与入库流程重新收录。"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.core.config import PROJECT_ROOT
from app.services.ingestion.manifest_io import write_manifest_json

logger = logging.getLogger(__name__)

BLOCKLIST_FILENAME = "ignored_notice_urls.json"
NOTICE_MANIFEST_FILENAME = "notices_manifest.json"


def _data_dir() -> Path:
    configured = os.environ.get("APP_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return PROJECT_ROOT / "data"


def resolve_notice_blocklist_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    return _data_dir() / "logs" / BLOCKLIST_FILENAME


def resolve_notice_manifest_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    return _data_dir() / "manifests" / NOTICE_MANIFEST_FILENAME


def _normalize_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    url = value.strip()
    return url or None


def _normalize_urls(values: Iterable[Any]) -> set[str]:
    urls: set[str] = set()
    for value in values:
        url = _normalize_url(value)
        if url:
            urls.add(url)
    return urls


def read_blocked_notice_urls(path: str | Path | None = None) -> set[str]:
    """读取黑名单；兼容裸数组与 ``{"urls": [...]}`` 两种结构。"""

    blocklist_path = resolve_notice_blocklist_path(path)
    if not blocklist_path.exists():
        return set()
    try:
        payload = json.loads(blocklist_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        logger.warning("通知 URL 黑名单无法读取，本次按空名单处理：%s", blocklist_path)
        return set()
    if isinstance(payload, dict):
        payload = payload.get("urls", [])
    if not isinstance(payload, list):
        logger.warning("通知 URL 黑名单结构不合法，本次按空名单处理：%s", blocklist_path)
        return set()
    return _normalize_urls(payload)


def write_blocked_notice_urls(
    urls: Iterable[str],
    path: str | Path | None = None,
) -> list[str]:
    """去重排序后原子写入黑名单，返回最终 URL 列表。"""

    blocklist_path = resolve_notice_blocklist_path(path)
    normalized = sorted(_normalize_urls(urls))
    blocklist_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = blocklist_path.with_name(f"{blocklist_path.name}.tmp")
    temporary.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(blocklist_path)
    return normalized


def add_blocked_notice_url(url: str, path: str | Path | None = None) -> bool:
    """追加单个 URL；已存在时返回 False，避免无意义的文件重写。"""

    normalized = _normalize_url(url)
    if not normalized:
        return False
    urls = read_blocked_notice_urls(path)
    if normalized in urls:
        return False
    urls.add(normalized)
    write_blocked_notice_urls(urls, path)
    return True


def is_notice_url_blocked(
    url: str,
    *,
    blocked_urls: set[str] | None = None,
    path: str | Path | None = None,
) -> bool:
    normalized = _normalize_url(url)
    if not normalized:
        return False
    candidates = (
        blocked_urls if blocked_urls is not None else read_blocked_notice_urls(path)
    )
    return normalized in candidates


def remove_notice_urls_from_manifest(
    manifest_path: str | Path,
    urls: Iterable[str],
) -> int:
    """从通知核验清单移除指定 URL，返回实际移除条数；清单不存在时跳过。"""

    target = Path(manifest_path).expanduser()
    if not target.exists():
        return 0
    wanted = _normalize_urls(urls)
    if not wanted:
        return 0
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        logger.warning("通知核验清单无法读取，跳过 URL 移除：%s", target)
        return 0

    if isinstance(payload, dict):
        items = payload.get("items")
        extra = {key: value for key, value in payload.items() if key != "items"}
    else:
        items = payload
        extra = {}
    if not isinstance(items, list):
        logger.warning("通知核验清单结构不合法，跳过 URL 移除：%s", target)
        return 0

    kept = [
        item
        for item in items
        if not (
            isinstance(item, dict)
            and _normalize_url(item.get("source_url")) in wanted
        )
    ]
    removed = len(items) - len(kept)
    if removed == 0:
        return 0
    write_manifest_json(target, kept, extra=extra or None)
    return removed
