"""通知正文确定性哈希工具（仅覆盖标题、正文与附件链接，不包含抓取时间）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_notice_content_hash(
    title: str | None,
    content: str | None,
    attachment_links: list[Any] | None,
) -> str:
    """对通知标题、正文和附件链接生成与抓取时间无关的稳定哈希。"""

    payload = {
        "title": title or "",
        "content": content or "",
        "attachment_links": list(attachment_links or []),
    }
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
