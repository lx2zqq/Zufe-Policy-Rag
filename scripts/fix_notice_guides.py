"""把长期办事说明收敛为长期保留通知，并归档陈旧模板指南（幂等，可重复执行）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import select  # noqa: E402

from app.core.database import AsyncSessionLocal  # noqa: E402
from app.models.notice import NoticeSnapshot  # noqa: E402
from app.services.ingestion import notice_blocklist  # noqa: E402
from app.services.ingestion.manifest_io import ManifestError, write_manifest_json  # noqa: E402

KEEP_AS_PINNED_NOTICE_URLS = (
    "https://jwc.zufe.edu.cn/info/1051/7136.htm",
    "https://jwc.zufe.edu.cn/info/1058/1383.htm",
    "https://jwc.zufe.edu.cn/info/1058/1386.htm",
)
EXPIRE_GUIDE_URLS = (
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=1373",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1339",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1340",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1056&wbnewsid=1345",
    "https://jwc.zufe.edu.cn/contentdt.jsp?urltype=news.NewsContentUrl&wbtreeid=1057&wbnewsid=1376",
)


@dataclass(slots=True)
class GuideCleanupReport:
    dry_run: bool
    db_pinned_changes: list[str] = field(default_factory=list)
    db_expired_changes: list[str] = field(default_factory=list)
    db_missing: list[str] = field(default_factory=list)
    manifest_changes: int = 0
    manifest_missing: list[str] = field(default_factory=list)
    unknown_guides: list[str] = field(default_factory=list)

    def render(self) -> str:
        prefix = "预览（未写库）" if self.dry_run else "已完成"
        lines = [
            f"指南数据收敛{prefix}",
            f"- 转为长期保留通知：{len(self.db_pinned_changes)} 条（数据库）",
            f"- 标记已过期：{len(self.db_expired_changes)} 条（数据库）",
            f"- 清单变更：{self.manifest_changes} 条",
        ]
        for title in self.db_pinned_changes:
            lines.append(f"  + 长期保留通知：{title}")
        for title in self.db_expired_changes:
            lines.append(f"  - 归档过期：{title}")
        if self.db_missing:
            lines.append(f"- 数据库缺失条目：{len(self.db_missing)} 条")
            lines.extend(f"  ! {url}" for url in self.db_missing)
        if self.manifest_missing:
            lines.append(f"- 清单缺失条目：{len(self.manifest_missing)} 条")
            lines.extend(f"  ! {url}" for url in self.manifest_missing)
        if self.unknown_guides:
            lines.append(f"- 未纳入清理的指南：{len(self.unknown_guides)} 条")
            lines.extend(f"  ? {item}" for item in self.unknown_guides)
        return "\n".join(lines)


def _read_manifest_payload(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not path.exists():
        raise ManifestError(f"通知清单不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ManifestError(f"读取通知清单失败：{path}（{exc}）") from exc
    if isinstance(payload, dict):
        items = payload.get("items")
        extra = {key: value for key, value in payload.items() if key != "items"}
    else:
        items = payload
        extra = {}
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ManifestError(f"通知清单结构不合法：{path}")
    return [dict(item) for item in items], extra


def apply_manifest_cleanup(
    items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, list[str], list[str]]:
    """返回修正后的清单条目、变更数、缺失 URL 与未识别的指南。"""

    seen_urls: set[str] = set()
    unknown_guides: list[str] = []
    changed_count = 0
    updated_items: list[dict[str, Any]] = []
    for item in items:
        url = str(item.get("source_url") or "").strip()
        if url in KEEP_AS_PINNED_NOTICE_URLS or url in EXPIRE_GUIDE_URLS:
            seen_urls.add(url)
        updated = dict(item)
        if url in KEEP_AS_PINNED_NOTICE_URLS:
            updated["notice_type"] = "notice"
            updated["is_pinned"] = False
            updated["keep_forever"] = True
            updated["is_expired"] = False
            updated.pop("is_expired_override", None)
        elif url in EXPIRE_GUIDE_URLS:
            updated["is_expired"] = True
            updated["is_expired_override"] = True
        elif item.get("notice_type") == "guide":
            unknown_guides.append(f"{item.get('title') or '未命名'}（{url or '无 URL'}）")
        if updated != item:
            changed_count += 1
        updated_items.append(updated)
    missing_urls = [
        url
        for url in (*KEEP_AS_PINNED_NOTICE_URLS, *EXPIRE_GUIDE_URLS)
        if url not in seen_urls
    ]
    return updated_items, changed_count, missing_urls, unknown_guides


async def apply_guide_cleanup(
    session: Any,
    manifest_path: Path,
    *,
    dry_run: bool = False,
) -> GuideCleanupReport:
    report = GuideCleanupReport(dry_run=dry_run)
    keep_desired = {
        "notice_type": "notice",
        "is_pinned": False,
        "keep_forever": True,
        "is_expired": False,
        "is_expired_override": None,
    }
    expire_desired = {
        "is_expired": True,
        "is_expired_override": True,
    }
    targets = [
        (url, keep_desired, report.db_pinned_changes)
        for url in KEEP_AS_PINNED_NOTICE_URLS
    ] + [
        (url, expire_desired, report.db_expired_changes)
        for url in EXPIRE_GUIDE_URLS
    ]
    for url, desired, changed_titles in targets:
        notice = await session.scalar(
            select(NoticeSnapshot).where(NoticeSnapshot.source_url == url).limit(1)
        )
        if notice is None:
            report.db_missing.append(url)
            continue
        differs = any(
            getattr(notice, field_name) != value
            for field_name, value in desired.items()
        )
        if not differs:
            continue
        if not dry_run:
            for field_name, value in desired.items():
                setattr(notice, field_name, value)
        changed_titles.append(notice.title)
    if not dry_run:
        await session.commit()

    items, extra = _read_manifest_payload(manifest_path)
    updated_items, changed_count, missing_urls, unknown_guides = apply_manifest_cleanup(
        items
    )
    report.manifest_changes = changed_count
    report.manifest_missing = missing_urls
    report.unknown_guides = unknown_guides
    if changed_count and not dry_run:
        write_manifest_json(manifest_path, updated_items, extra=extra or None)
    return report


async def _run(manifest_path: Path, dry_run: bool) -> int:
    async with AsyncSessionLocal() as session:
        try:
            report = await apply_guide_cleanup(
                session,
                manifest_path,
                dry_run=dry_run,
            )
        except ManifestError as exc:
            await session.rollback()
            print(f"执行失败：{exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await session.rollback()
            print(f"执行异常：{exc}", file=sys.stderr)
            return 1
    print(report.render())
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="收敛长期办事说明并归档陈旧模板指南")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="通知核验清单路径，默认取系统配置",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅预览，不写数据库与清单")
    args = parser.parse_args()
    manifest_path = args.manifest or notice_blocklist.resolve_notice_manifest_path()
    raise SystemExit(asyncio.run(_run(Path(manifest_path).expanduser(), args.dry_run)))


if __name__ == "__main__":
    main()
