"""学生处/教务处通知、办事指南与 2026–2027 校历快照采集。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from _crawl_common import (
    PROJECT_ROOT,
    CrawlError,
    CrawlSkipped,
    ListingSeed,
    ManifestStore,
    PoliteFetcher,
    classify_kind,
    extract_links,
    extract_pagination_urls,
    is_allowed_url,
    parse_date_from_text,
    save_raw_file,
    setup_script_logging,
)
from app.core.config import settings
from app.services.ingestion.image_notices import (
    image_bytes_to_data_uri,
    is_dynamic_attachment_url,
    is_image_attachment,
)
from app.services.ingestion.ingestor import is_notice_expired
from app.services.ingestion.parser import _decode_text, parse_document
from app.services.llm.deepseek import DeepSeekClient

MANIFEST_PATH = PROJECT_ROOT / "data" / "manifests" / "notices_manifest.json"
RAW_ROOT = PROJECT_ROOT / "data" / "raw" / "notices"
LOG_PATH = PROJECT_ROOT / "data" / "logs" / "crawl_notices.log"

XSGL_NOTICE_HOME = "https://xsgl.zufe.edu.cn/Website/StuHelp/BZMore"
XSGL_AID_LIST = (
    "https://xsgl.zufe.edu.cn/Website/Home/NewsList?"
    "A05BB00490ECD62A4B59A82AB8EFF3673F4A347BDE1DD926D1C8B869704CD075.shtml"
)
XSGL_AWARD_LIST = (
    "https://xsgl.zufe.edu.cn/Website/Home/NewsList?"
    "A05BB00490ECD62A4B59A82AB8EFF3679BAAA01F3BF30A80FD3FBCE393E42FEE.shtml"
)
JWC_NOTICE_LIST = "https://jwc.zufe.edu.cn/tzgg/tzgg.htm"
JWC_GUIDE_LIST = "https://jwc.zufe.edu.cn/fwzq/xszq.htm"
JWC_CALENDAR_LIST = "https://jwc.zufe.edu.cn/jxap/xl.htm"

NOTICE_TITLE_KEYWORDS = (
    "通知",
    "公告",
    "公示",
    "名单",
    "结果",
    "评选",
    "申报",
    "评审",
    "招聘",
    "安排",
    "办理",
    "申请",
)
GUIDE_TITLE_KEYWORDS = ("指南", "办理", "注意事项", "途径", "流程", "须知", "说明", "证明", "问答")
FORM_TITLE_SUFFIXES = ("申请表", "登记表", "模板", "样表", "汇总表")
SMOKE_GUIDE_PRIORITY = ("缓考", "成绩证明", "休学", "复学", "学籍", "成绩")
FULL_SELECTION_LIMIT = 80
FULL_GUIDE_QUOTA = 30
ATTACHMENT_SUFFIXES = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".txt"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
DYNAMIC_ATTACHMENT_MARKERS = ("download.jsp", "downloadattachurl", "wbfileid")
NOTICE_TYPE_PRIORITY = {"calendar": 0, "guide": 1, "notice": 2}
STALE_NOTICE_MAX_AGE_DAYS = 730


@dataclass(slots=True)
class NoticeCandidate:
    url: str
    title: str
    portal: str
    notice_type: str
    category: str
    kind: str
    listing_date: str | None
    discovered_from: str


def _is_navigation_title(title: str) -> bool:
    return title in {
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
        "English",
        "EN",
        "通知公告",
        "校内通知",
        "校历",
        "办事指南",
        "学籍管理类",
        "其他通知",
    }


def _is_stale_notice_candidate(notice_type: str, listing_date: date | None) -> bool:
    """notice 类型列表日期超过 2 年时直接跳过，避免浪费抓取配额。"""

    if notice_type != "notice" or listing_date is None:
        return False
    return (date.today() - listing_date).days > STALE_NOTICE_MAX_AGE_DAYS


def _matches_notice_type(link_title: str, notice_type: str, title_filter: tuple[str, ...]) -> bool:
    if title_filter and not any(token in link_title for token in title_filter):
        return False
    if notice_type == "calendar":
        return "校历" in link_title or any(token in link_title for token in title_filter)
    if notice_type == "guide":
        if any(link_title.endswith(suffix) for suffix in FORM_TITLE_SUFFIXES):
            return False
        return any(keyword in link_title for keyword in GUIDE_TITLE_KEYWORDS)
    return any(keyword in link_title for keyword in NOTICE_TITLE_KEYWORDS)


def _collect_candidates(
    seed: ListingSeed,
    fetcher: PoliteFetcher,
    logger: logging.Logger,
) -> dict[str, NoticeCandidate]:
    candidates: dict[str, NoticeCandidate] = {}
    queue = [seed.url]
    seen_pages: set[str] = set()
    page_count = 0
    notice_type = seed.notice_type or "notice"
    stale_skipped = 0

    while queue and page_count < seed.max_pages:
        page_url = queue.pop(0)
        if page_url in seen_pages:
            continue
        seen_pages.add(page_url)
        page_count += 1
        try:
            result = fetcher.fetch(page_url)
        except CrawlSkipped as exc:
            logger.info("跳过列表页 %s：%s", page_url, exc.reason)
            continue
        except CrawlError as exc:
            logger.warning("通知列表请求失败 %s：%s", page_url, exc)
            continue
        if result.status_code != 200:
            logger.warning("通知列表 HTTP %s：%s", result.status_code, page_url)
            continue

        for link in extract_links(result.content, result.final_url):
            if _is_navigation_title(link.title) or link.kind == "unknown":
                continue
            if not _matches_notice_type(
                link.title,
                notice_type,
                seed.title_filter,
            ):
                continue
            if _is_stale_notice_candidate(notice_type, link.listing_date):
                stale_skipped += 1
                continue
            candidates.setdefault(
                link.url,
                NoticeCandidate(
                    url=link.url,
                    title=link.title,
                    portal=seed.portal,
                    notice_type=notice_type,
                    category=seed.category,
                    kind=link.kind,
                    listing_date=link.listing_date.isoformat() if link.listing_date else None,
                    discovered_from=page_url,
                ),
            )

        for pagination_url in extract_pagination_urls(result.content, result.final_url):
            if pagination_url not in seen_pages and pagination_url not in queue:
                queue.append(pagination_url)

    if stale_skipped:
        logger.info(
            "通知栏目「%s」跳过超过 2 年的陈旧通知 %s 条",
            seed.category,
            stale_skipped,
        )
    if not candidates:
        logger.info("通知栏目「%s」未发现服务端渲染条目，可能为 JavaScript 动态页，已跳过", seed.category)
    else:
        logger.info(
            "通知栏目「%s」发现候选 %s 条（列表页 %s）",
            seed.category,
            len(candidates),
            page_count,
        )
    return candidates


def _select_full_candidates(candidates: list[NoticeCandidate]) -> list[NoticeCandidate]:
    """校历优先、指南保底、通知补齐，确保三类材料都能进入全量清单。"""

    calendar = [item for item in candidates if item.notice_type == "calendar"][:1]
    guides = [item for item in candidates if item.notice_type == "guide"]
    notice_pools: dict[str, list[NoticeCandidate]] = {"xsgl": [], "jwc": []}
    for item in candidates:
        if item.notice_type == "notice":
            notice_pools.setdefault(item.portal, []).append(item)
    for pool in notice_pools.values():
        pool.sort(key=lambda item: item.listing_date or "", reverse=True)

    selected: list[NoticeCandidate] = []
    selected_urls: set[str] = set()

    def add(item: NoticeCandidate) -> None:
        if item.url not in selected_urls and len(selected) < FULL_SELECTION_LIMIT:
            selected.append(item)
            selected_urls.add(item.url)

    for item in calendar:
        add(item)
    for item in guides[:FULL_GUIDE_QUOTA]:
        add(item)
    while len(selected) < FULL_SELECTION_LIMIT and any(notice_pools.values()):
        for portal in ("xsgl", "jwc"):
            pool = notice_pools.get(portal) or []
            if pool and len(selected) < FULL_SELECTION_LIMIT:
                add(pool.pop(0))
    for item in guides:
        if len(selected) >= FULL_SELECTION_LIMIT:
            break
        add(item)
    return selected


def _select_candidates(candidates: list[NoticeCandidate], mode: str) -> list[NoticeCandidate]:
    if mode == "full":
        return _select_full_candidates(candidates)

    calendar = [item for item in candidates if item.notice_type == "calendar"][:1]
    guides = [item for item in candidates if item.notice_type == "guide"]
    guides.sort(
        key=lambda item: next(
            (index for index, keyword in enumerate(SMOKE_GUIDE_PRIORITY) if keyword in item.title),
            99,
        )
    )
    selected = calendar + guides[:4]
    notice_pools: dict[str, list[NoticeCandidate]] = {"xsgl": [], "jwc": []}
    for item in candidates:
        if item.notice_type == "notice":
            notice_pools.setdefault(item.portal, []).append(item)
    for pool in notice_pools.values():
        pool.sort(key=lambda item: item.listing_date or "", reverse=True)

    while len(selected) < 15 and any(notice_pools.values()):
        for portal in ("xsgl", "jwc"):
            pool = notice_pools.get(portal) or []
            if pool and len(selected) < 15:
                selected.append(pool.pop(0))
    return selected


def _extract_publish_date(html: bytes) -> str | None:
    text, _warning = _decode_text(html)
    match = re.search(
        r"(?:发布时间|发布日期|发布(?:时间)?)[：:\s]*(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?",
        text,
    )
    if match:
        parsed = parse_date_from_text("-".join(match.groups()))
        if parsed:
            return parsed.isoformat()

    soup = BeautifulSoup(text, "lxml")
    for meta in soup.find_all("meta"):
        name = str(meta.get("name", "")).lower()
        if name in {"pubdate", "publishdate", "article:published_time"}:
            parsed = parse_date_from_text(str(meta.get("content", "")))
            if parsed:
                return parsed.isoformat()
    return None


def _clean_attachment_name(value: Any) -> str:
    return " ".join(str(value or "").replace("　", " ").split()).strip()


def _fallback_attachment_name(url: str) -> str:
    """URL 无可见文本时，仅从有意义的静态文件名兜底。"""

    if is_dynamic_attachment_url(url):
        return ""
    name = unquote(Path(urlparse(url).path).name)
    if not name or name.lower().endswith((".jsp", ".do", ".action")):
        return ""
    return _clean_attachment_name(name)


def _extract_attachment_urls(
    html: bytes,
    base_url: str,
    *,
    notice_type: str = "notice",
    title: str = "",
) -> list[dict[str, str]]:
    """提取附件 URL，并优先使用可见文本或 title 作为真实文件名。"""

    soup = BeautifulSoup(html, "lxml")
    container = None
    for selector in ("#vsb_content", ".v_news_content", "article", ".article", "#content"):
        container = soup.select_one(selector)
        if container is not None:
            break
    scope = container or soup

    urls: list[dict[str, str]] = []
    seen: set[str] = set()
    image_index = 0

    def add(
        url: str,
        suffixes: set[str],
        *,
        allow_dynamic: bool = False,
        name: str = "",
        is_image: bool = False,
    ) -> None:
        nonlocal image_index
        absolute = urljoin(base_url, url.strip())
        if not is_allowed_url(absolute) or absolute in seen:
            return
        suffix = Path(absolute.split("?", 1)[0]).suffix.lower()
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
            resolved_name = _clean_attachment_name(name) or _fallback_attachment_name(
                absolute
            )
        urls.append({"name": resolved_name, "url": absolute})

    for anchor in scope.find_all("a", href=True):
        visible = _clean_attachment_name(anchor.get_text(" ", strip=True))
        attr_title = _clean_attachment_name(anchor.get("title"))
        add(
            str(anchor["href"]),
            ATTACHMENT_SUFFIXES,
            allow_dynamic=True,
            name=visible or attr_title,
        )
    for image in scope.find_all("img", src=True):
        alt_text = _clean_attachment_name(image.get("alt"))
        add(
            str(image["src"]),
            IMAGE_SUFFIXES,
            name=alt_text,
            is_image=True,
        )
    return urls


def _image_urls(attachment_links: list[dict[str, str]]) -> list[str]:
    return [
        str(link["url"])
        for link in attachment_links
        if is_image_attachment(link) and link.get("url")
    ]


async def _extract_image_text_async(title: str, data_uri: str) -> str:
    client = DeepSeekClient()
    try:
        return await client.extract_image_text(data_uri, title=title)
    finally:
        await client.aclose()


def _apply_image_transcription(
    candidate: NoticeCandidate,
    item: dict[str, Any],
    image_urls: list[str],
    fetcher: PoliteFetcher | None,
    logger: logging.Logger,
) -> None:
    """图片正文多模态转写；任何失败都降级为标题并记录复核原因。"""

    reasons = item["review_reasons"]
    if not settings.deepseek_api_key:
        reasons.append("未配置 DEEPSEEK_API_KEY，保留标题，需人工核对图片内容")
        return
    if fetcher is None or not image_urls:
        reasons.append("未找到可读取的图片附件，保留标题")
        return

    try:
        result = fetcher.fetch(image_urls[0])
        data_uri = image_bytes_to_data_uri(
            result.content,
            content_type=result.content_type,
            source_url=image_urls[0],
        )
        text = asyncio.run(_extract_image_text_async(candidate.title, data_uri))
    except Exception as exc:  # 单条图片解析失败不得阻塞整批抓取
        logger.warning("图片多模态解析失败 %s：%s", candidate.title, exc)
        reasons.append(f"图片多模态解析失败：{exc}")
        return

    if not text.strip():
        reasons.append("图片多模态解析返回空内容，保留标题")
        return
    item["content"] = text.strip()
    reasons.append("正文由图片多模态转写，请核对关键日期与安排")
    logger.info("图片多模态解析成功：%s", candidate.title)


def _build_notice_item(
    candidate: NoticeCandidate,
    result: Any,
    parsed: Any,
    raw_relative: Path | None,
    *,
    fetcher: PoliteFetcher | None = None,
    logger: logging.Logger | None = None,
) -> dict[str, Any]:
    content = parsed.text if parsed.ok else None
    publish_date = _extract_publish_date(result.content) or candidate.listing_date
    attachment_links = _extract_attachment_urls(
        result.content,
        result.final_url,
        notice_type=candidate.notice_type,
        title=candidate.title,
    )
    image_urls = _image_urls(attachment_links)
    reasons: list[str] = []
    if result.status_code != 200:
        reasons.append(f"HTTP 状态码异常：{result.status_code}")
    stripped_content = (content or "").strip()
    image_only = bool(image_urls) and (
        not stripped_content
        or "清洗后为空" in (parsed.parse_error or "")
        or (candidate.notice_type == "calendar" and len(stripped_content) < 200)
    )
    if image_only:
        # 正文完全为空时用标题兜底；校历短正文则保留原文作为转写失败的回退。
        content = stripped_content or candidate.title
        reasons.append("正文以图片形式发布，正在尝试多模态转写")
    elif parsed.parse_error:
        reasons.append(parsed.parse_error)
    if not content:
        reasons.append("未提取到通知正文")

    item: dict[str, Any] = {
        "id": hashlib.sha1(candidate.url.encode("utf-8")).hexdigest()[:16],
        "title": candidate.title,
        "source_portal": candidate.portal,
        "notice_type": candidate.notice_type,
        "category": candidate.category,
        "source_url": candidate.url,
        "publish_date": publish_date,
        "fetched_at": result.fetched_at.isoformat(timespec="seconds"),
        "content": content,
        "attachment_links": attachment_links,
        "is_expired": False,
        "discovered_from": candidate.discovered_from,
        "http_status": result.status_code,
        "content_type": result.content_type,
        "download_status": "downloaded" if raw_relative is not None else "failed",
        "file_path": str(raw_relative).replace("\\", "/") if raw_relative else None,
        "parse_error": parsed.parse_error,
        "review_required": bool(reasons),
        "review_reasons": reasons,
    }
    if image_only:
        _apply_image_transcription(
            candidate,
            item,
            image_urls,
            fetcher,
            logger or logging.getLogger(__name__),
        )

    item["is_expired"] = is_notice_expired(
        candidate.notice_type,
        title=candidate.title,
        content=item["content"],
        publish_date=publish_date,
    )
    item["review_required"] = bool(item["review_reasons"])
    return item


def _already_downloaded(existing: dict[str, Any] | None) -> bool:
    if not existing or existing.get("download_status") != "downloaded":
        return False
    file_path = existing.get("file_path")
    return bool(file_path) and (PROJECT_ROOT / str(file_path)).exists()


def run(mode: str) -> int:
    logger = setup_script_logging("crawl_notices", LOG_PATH)
    fetcher = PoliteFetcher()
    store = ManifestStore(MANIFEST_PATH)

    calendar_seed = ListingSeed(
        "jwc",
        "校历",
        JWC_CALENDAR_LIST,
        notice_type="calendar",
        max_pages=1,
        title_filter=("2026-2027", "2026—2027"),
    )
    smoke_seeds = [
        calendar_seed,
        ListingSeed("jwc", "学生专区", JWC_GUIDE_LIST, notice_type="guide", max_pages=1),
        ListingSeed("jwc", "通知公告", JWC_NOTICE_LIST, notice_type="notice", max_pages=1),
        ListingSeed("xsgl", "学生资助", XSGL_AID_LIST, notice_type="notice", max_pages=1),
        ListingSeed("xsgl", "评奖评优", XSGL_AWARD_LIST, notice_type="notice", max_pages=1),
        ListingSeed("xsgl", "公示公告", XSGL_NOTICE_HOME, notice_type="notice", max_pages=1),
    ]
    full_seeds = [
        calendar_seed,
        ListingSeed("jwc", "学生专区", JWC_GUIDE_LIST, notice_type="guide", max_pages=3),
        ListingSeed("jwc", "通知公告", JWC_NOTICE_LIST, notice_type="notice", max_pages=3),
        ListingSeed("xsgl", "学生资助", XSGL_AID_LIST, notice_type="notice", max_pages=2),
        ListingSeed("xsgl", "评奖评优", XSGL_AWARD_LIST, notice_type="notice", max_pages=2),
        ListingSeed("xsgl", "公示公告", XSGL_NOTICE_HOME, notice_type="notice", max_pages=1),
    ]
    seeds = smoke_seeds if mode == "smoke" else full_seeds

    candidates: dict[str, NoticeCandidate] = {}
    try:
        for seed in seeds:
            for url, candidate in _collect_candidates(seed, fetcher, logger).items():
                existing_candidate = candidates.get(url)
                if existing_candidate is None or NOTICE_TYPE_PRIORITY.get(
                    candidate.notice_type, 99
                ) < NOTICE_TYPE_PRIORITY.get(existing_candidate.notice_type, 99):
                    candidates[url] = candidate

        selected = _select_candidates(list(candidates.values()), mode)
        logger.info("通知模式 %s：候选 %s 条，选中 %s 条", mode, len(candidates), len(selected))

        for index, candidate in enumerate(selected, start=1):
            existing = store.get(candidate.url)
            if _already_downloaded(existing):
                logger.info("[%s/%s] 断点跳过：%s", index, len(selected), candidate.title)
                continue

            logger.info("[%s/%s] 采集通知：%s", index, len(selected), candidate.title)
            try:
                result = fetcher.fetch(candidate.url)
            except CrawlSkipped as exc:
                logger.info("跳过受限页面 %s：%s", candidate.url, exc.reason)
                continue
            except CrawlError as exc:
                logger.warning("通知采集失败 %s：%s", candidate.url, exc)
                continue

            if result.status_code != 200:
                parsed = parse_document(
                    b"",
                    filename=f"error-{result.status_code}",
                    content_type=result.content_type,
                    source_url=candidate.url,
                )
                item = _build_notice_item(
                    candidate,
                    result,
                    parsed,
                    None,
                    fetcher=fetcher,
                    logger=logger,
                )
                store.upsert(item)
                store.save(mode=mode)
                continue

            kind = classify_kind(candidate.url, result.content_type)
            absolute_path, relative_path = save_raw_file(
                RAW_ROOT,
                candidate.portal,
                candidate.url,
                result.content,
                kind,
            )
            parsed = parse_document(
                result.content,
                filename=absolute_path.name,
                content_type=result.content_type,
                source_url=candidate.url,
            )
            item = _build_notice_item(
                candidate,
                result,
                parsed,
                relative_path,
                fetcher=fetcher,
                logger=logger,
            )
            store.upsert(item)
            store.save(mode=mode)
    finally:
        fetcher.close()

    store.save(mode=mode)
    logger.info("通知采集完成：清单 %s 条；%s", len(store.items), MANIFEST_PATH)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="学生处/教务处通知、指南与校历采集")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--smoke", action="store_true", help="校历与近期核心通知")
    mode_group.add_argument("--full", action="store_true", help="扩展通知与指南采集")
    args = parser.parse_args()
    mode = "full" if args.full else "smoke"
    raise SystemExit(run(mode))


if __name__ == "__main__":
    main()
