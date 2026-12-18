"""通知 URL 永久黑名单与核验清单移除工具。

黑名单与清单文件的读改写统一加进程内可重入锁；路径支持参数注入、
`APP_DATA_DIR` 与 `NOTICE_BLOCKLIST_PATH`/`NOTICE_MANIFEST_PATH` 配置覆盖。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import PROJECT_ROOT, settings
from app.services.ingestion.manifest_io import write_manifest_json

logger = logging.getLogger(__name__)

BLOCKLIST_FILENAME = "ignored_notice_urls.json"
NOTICE_MANIFEST_FILENAME = "notices_manifest.json"

# 所有黑名单/清单读改写共用同一把可重入锁，避免并发请求互相覆盖。
_FILE_LOCK = threading.RLock()


def _data_dir() -> Path:
    configured = os.environ.get("APP_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return PROJECT_ROOT / "data"


def _configured_path(value: str) -> Path | None:
    stripped = (value or "").strip()
    if not stripped:
        return None
    return Path(stripped).expanduser().resolve()


def resolve_notice_blocklist_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    configured = _configured_path(getattr(settings, "notice_blocklist_path", ""))
    if configured is not None:
        return configured
    return _data_dir() / "logs" / BLOCKLIST_FILENAME


def resolve_notice_manifest_path(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    configured = _configured_path(getattr(settings, "notice_manifest_path", ""))
    if configured is not None:
        return configured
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
    with _FILE_LOCK:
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
    with _FILE_LOCK:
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
    blocklist_path = resolve_notice_blocklist_path(path)
    with _FILE_LOCK:
        urls = read_blocked_notice_urls(blocklist_path)
        if normalized in urls:
            return False
        urls.add(normalized)
        write_blocked_notice_urls(urls, blocklist_path)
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
    manifest_path: str | Path | None,
    urls: Iterable[str],
) -> int:
    """从通知核验清单移除指定 URL，返回实际移除条数；清单不存在时跳过。"""

    if manifest_path is None:
        target = resolve_notice_manifest_path()
    else:
        target = Path(manifest_path).expanduser()
    wanted = _normalize_urls(urls)
    if not wanted:
        return 0
    with _FILE_LOCK:
        if not target.exists():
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


@dataclass(slots=True)
class GovernanceFileSnapshot:
    """黑名单/清单写入前快照，供数据库提交失败时回滚文件状态。"""

    blocklist_path: Path
    blocklist_existed: bool
    blocklist_content: bytes | None
    manifest_path: Path
    manifest_existed: bool
    manifest_content: bytes | None

    def restore(self) -> None:
        with _FILE_LOCK:
            _restore_file(
                self.blocklist_path,
                existed=self.blocklist_existed,
                content=self.blocklist_content,
            )
            _restore_file(
                self.manifest_path,
                existed=self.manifest_existed,
                content=self.manifest_content,
            )


def _snapshot_file(path: Path) -> tuple[bool, bytes | None]:
    if not path.exists():
        return False, None
    try:
        return True, path.read_bytes()
    except OSError as exc:
        raise OSError(f"读取治理文件失败：{path}") from exc


def _restore_file(path: Path, *, existed: bool, content: bytes | None) -> None:
    try:
        if existed and content is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.restore.tmp")
            temporary.write_bytes(content)
            temporary.replace(path)
        elif not existed:
            path.unlink(missing_ok=True)
    except OSError:
        logger.exception("恢复通知治理文件失败：%s", path)


def block_and_remove_notice_urls(
    urls: Iterable[str],
    *,
    blocklist_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
) -> GovernanceFileSnapshot:
    """写入黑名单并移除清单条目；任一步失败时恢复两个文件的原状态。"""

    normalized = sorted(_normalize_urls(urls))
    block_target = resolve_notice_blocklist_path(blocklist_path)
    manifest_target = resolve_notice_manifest_path(manifest_path)
    with _FILE_LOCK:
        blocklist_existed, blocklist_content = _snapshot_file(block_target)
        manifest_existed, manifest_content = _snapshot_file(manifest_target)
        snapshot = GovernanceFileSnapshot(
            blocklist_path=block_target,
            blocklist_existed=blocklist_existed,
            blocklist_content=blocklist_content,
            manifest_path=manifest_target,
            manifest_existed=manifest_existed,
            manifest_content=manifest_content,
        )
        if not normalized:
            return snapshot
        try:
            existing = read_blocked_notice_urls(block_target)
            existing.update(normalized)
            write_blocked_notice_urls(existing, block_target)
            remove_notice_urls_from_manifest(manifest_target, normalized)
        except Exception:
            snapshot.restore()
            raise
    return snapshot
