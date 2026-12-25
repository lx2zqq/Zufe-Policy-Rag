"""学生处/教务处通知、办事指南与 2026–2027 校历快照采集。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

from _crawl_common import (
    PROJECT_ROOT,
    CrawlAuthExpired,
    CrawlError,
    CrawlSkipped,
    ListingSeed,
    ManifestStore,
    PoliteFetcher,
    classify_kind,
    extract_links,
    extract_pagination_urls,
    is_allowed_url,
    is_auth_url,
    parse_date_from_text,
    save_raw_file,
    setup_script_logging,
)
from app.core.config import normalize_notice_portals, settings
from app.services.ingestion.image_notices import (
    PLACEHOLDER_CONTENTS,
    image_attachment_urls,
    image_bytes_to_data_uri,
    is_dynamic_attachment_url,
)
from app.services.ingestion.ingestor import is_notice_expired
from app.services.ingestion.notice_blocklist import read_blocked_notice_urls
from app.services.ingestion.parser import _decode_text, parse_document
from app.services.llm.deepseek import DeepSeekClient
from app.services.notice_academic_year import resolve_notice_academic_year

_DATA_ROOT = Path(os.environ.get("APP_DATA_DIR") or PROJECT_ROOT / "data").expanduser()
_CONFIGURED_MANIFEST_PATH = (getattr(settings, "notice_manifest_path", "") or "").strip()
_CONFIGURED_BLOCKLIST_PATH = (getattr(settings, "notice_blocklist_path", "") or "").strip()
MANIFEST_PATH = (
    Path(_CONFIGURED_MANIFEST_PATH).expanduser()
    if _CONFIGURED_MANIFEST_PATH
    else _DATA_ROOT / "manifests" / "notices_manifest.json"
)
RAW_ROOT = _DATA_ROOT / "raw" / "notices"
LOG_PATH = _DATA_ROOT / "logs" / "crawl_notices.log"
AUTH_STATUS_PATH = _DATA_ROOT / "logs" / "crawl_notices_status.json"
BLOCKLIST_PATH = (
    Path(_CONFIGURED_BLOCKLIST_PATH).expanduser()
    if _CONFIGURED_BLOCKLIST_PATH
    else _DATA_ROOT / "logs" / "ignored_notice_urls.json"
)

XSGL_HOME = "https://xsgl.zufe.edu.cn/"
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
# 「学科竞赛」为教务处实践教学下公开栏目，含大量学生竞赛报名与评审通知。
JWC_COMPETITION_LIST = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1061"
)
# 「毕业论文」与「实践教学其他」含毕业论文/实习、科研替代与双创学分转换等学生通知。
JWC_THESIS_LIST = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1063"
)
JWC_PRACTICE_OTHER_LIST = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1065"
)
# 「校内通知」位于统一身份认证之后，需先执行 python -m app.cli login-zufe。
JWC_INTERNAL_NOTICE_LIST = (
    "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026"
)

# 仅保留学生事务、通知公示、资助与评奖类栏目，剔除宣传新闻类噪音。
XSGL_NEWS_KEYWORDS = (
    "通知公告",
    "资助育人",
    "评奖评优",
    "学生资助",
    "公示公告",
    "事务办理",
    "勤工助学",
)

# 排除明显纯面向教师/学院行政立项与考核的通知，避免污染学生检索库。
NON_STUDENT_NOTICE_KEYWORDS = (
    "教学工作量",
    "工作量核算",
    "优秀教学秘书",
    "教师教学创新大赛",
    "教学指导委员会",
    "基层教学组织",
    "示范课堂评选",
    "引培计划",
    "一流本科课程",
    "校级双语课程",
    "重点教材建设",
    "教学改革项目",
    "课程思政教学案例",
    "教师教学工作业绩考核",
    "师享汇",
    "青教赛",
    "优秀教师全校遴选",
    "课题申报",
    "教材建设项目",
    "建设教材及重点建设教材",
    "微专业项目申报",
    "学期教学任务",
    "排课的通知",
    "实践教学专项建设",
    "产业导师补助",
    "现代产业学院",
    "科学教育协同创新",
)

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
    "一览表",
    "放假",
    "考试",
    "选课",
    "补考",
    "缓考",
    "毕业",
    "学位",
)
GUIDE_TITLE_KEYWORDS = (
    "指南",
    "办理",
    "注意事项",
    "途径",
    "流程",
    "须知",
    "说明",
    "证明",
    "问答",
    "手册",
    "计算方法",
)
FORM_TITLE_SUFFIXES = ("申请表", "登记表", "模板", "样表", "汇总表")
TRAILING_PARENS_RE = re.compile(r"\s*[（(][^（）()]*[）)]\s*$")
SMOKE_GUIDE_PRIORITY = ("缓考", "成绩证明", "休学", "复学", "学籍", "成绩")
ATTACHMENT_SUFFIXES = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".txt"}
DETAIL_DOCUMENT_SUFFIXES = {".pdf", ".doc", ".docx", ".xls", ".xlsx"}
LIST_PAGE_MARKERS = ("list.jsp", "treetempurl", "newslist", "bzmore")
VSB_DETAIL_MARKERS = ("newscontenturl", "content.jsp")
NOTICE_CONTENT_CONTAINERS = (
    "#vsb_content",
    ".v_news_content",
    "article",
    ".article",
    "#content",
)
# 无正文容器时，链接文字占比超过该阈值即视为栏目索引页。
COLUMN_PAGE_LINK_DENSITY = 0.5
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
IMAGE_SOURCE_ATTRIBUTES = ("orisrc", "data-original", "vurl", "src")
DYNAMIC_ATTACHMENT_MARKERS = ("download.jsp", "downloadattachurl", "wbfileid")
CALENDAR_MIN_CONTENT_LENGTH = 120
NOTICE_TYPE_PRIORITY = {"calendar": 0, "guide": 1, "notice": 2}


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
    requires_auth: bool = False


@dataclass(slots=True)
class CrawlAuthState:
    expired: bool = False
    message: str | None = None

    def mark_expired(self, message: str) -> None:
        self.expired = True
        self.message = message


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
        "考试管理类",
        "教学安排",
        "毕业论文",
        "教务管理类",
        "教学改革类",
        "专业建设类",
        "课程建设类",
        "教材建设类",
        "论文实习类",
        "实验课程类",
        "学科竞赛类",
        "综合管理类",
    }


def _is_detail_url(url: str, portal: str, notice_type: str | None = None) -> bool:
    """区分文章详情页与列表/栏目页，避免把栏目索引当成通知入库。"""

    lowered = unquote(url).lower()
    if any(marker in lowered for marker in LIST_PAGE_MARKERS):
        return False

    path = urlparse(url).path.lower()
    if Path(path).suffix in DETAIL_DOCUMENT_SUFFIXES:
        return True
    if portal != "jwc":
        return True

    # VSB CMS 的文章详情固定在 /info/，或通过 NewsContentUrl/content.jsp 输出。
    if "/info/" in path:
        return True
    return any(marker in lowered for marker in VSB_DETAIL_MARKERS)


def _is_before_cutoff(
    notice_type: str,
    listing_date: date | None,
    cutoff_date: date | None,
    *,
    include_guides: bool = False,
) -> bool:
    """默认仅 notice 受学期起始日期截断；增量模式下 guide 也参与截断。"""

    if listing_date is None or cutoff_date is None:
        return False
    if notice_type == "notice" or (include_guides and notice_type == "guide"):
        return listing_date < cutoff_date
    return False


def _strip_trailing_parens(title: str) -> str:
    cleaned = title.strip()
    while True:
        updated = TRAILING_PARENS_RE.sub("", cleaned).strip()
        if updated == cleaned:
            return cleaned
        cleaned = updated


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _matches_notice_type(link_title: str, notice_type: str, title_filter: tuple[str, ...]) -> bool:
    if title_filter and not any(token in link_title for token in title_filter):
        return False
    if notice_type == "calendar":
        return "校历" in link_title or any(token in link_title for token in title_filter)
    if notice_type == "guide":
        normalized = _strip_trailing_parens(link_title)
        if any(
            link_title.endswith(suffix) or normalized.endswith(suffix)
            for suffix in FORM_TITLE_SUFFIXES
        ):
            return False
        return any(keyword in link_title for keyword in GUIDE_TITLE_KEYWORDS)
    if any(keyword in link_title for keyword in NON_STUDENT_NOTICE_KEYWORDS):
        return False
    return any(keyword in link_title for keyword in NOTICE_TITLE_KEYWORDS)


def _collect_candidates(
    seed: ListingSeed,
    fetcher: PoliteFetcher,
    logger: logging.Logger,
    *,
    cutoff_date: date | None = None,
    auth_state: CrawlAuthState | None = None,
    blocked_urls: set[str] | None = None,
    include_guides_cutoff: bool = False,
) -> dict[str, NoticeCandidate]:
    candidates: dict[str, NoticeCandidate] = {}
    queue = [seed.url]
    seen_pages: set[str] = set()
    page_count = 0
    notice_type = seed.notice_type or "notice"
    stale_skipped = 0
    stopped_early = False

    while queue and page_count < seed.max_pages:
        page_url = queue.pop(0)
        if page_url in seen_pages:
            continue
        seen_pages.add(page_url)
        page_count += 1
        try:
            result = fetcher.fetch(page_url)
        except CrawlAuthExpired as exc:
            if seed.requires_auth:
                if auth_state is not None:
                    auth_state.mark_expired(str(exc.reason))
                logger.warning(
                    "认证栏目「%s」登录会话已失效（%s），已跳过；公开栏目继续同步",
                    seed.category,
                    exc.reason,
                )
            else:
                logger.info("跳过需登录列表页 %s：%s", page_url, exc.reason)
            continue
        except CrawlSkipped as exc:
            logger.info("跳过列表页 %s：%s", page_url, exc.reason)
            continue
        except CrawlError as exc:
            logger.warning("通知列表请求失败 %s：%s", page_url, exc)
            continue
        if result.status_code != 200:
            logger.warning("通知列表 HTTP %s：%s", result.status_code, page_url)
            continue

        page_dates: list[date] = []
        for link in extract_links(result.content, result.final_url):
            if _is_navigation_title(link.title) or link.kind == "unknown":
                continue
            if blocked_urls and link.url in blocked_urls:
                logger.info("跳过黑名单栏目链接：%s", link.url)
                continue
            if not _is_detail_url(link.url, seed.portal, notice_type):
                continue
            if not _matches_notice_type(
                link.title,
                notice_type,
                seed.title_filter,
            ):
                continue
            if link.listing_date is not None:
                page_dates.append(link.listing_date)
            if _is_before_cutoff(
                notice_type,
                link.listing_date,
                cutoff_date,
                include_guides=include_guides_cutoff,
            ):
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
                    requires_auth=seed.requires_auth,
                ),
            )

        if (
            cutoff_date is not None
            and (
                notice_type == "notice"
                or (include_guides_cutoff and notice_type == "guide")
            )
            and page_dates
            and all(item < cutoff_date for item in page_dates)
        ):
            # 当前页所有通知都早于学期起始日期，更旧页无需继续请求。
            stopped_early = True
            logger.info(
                "通知栏目「%s」本页条目均早于 %s，停止向更旧页翻页",
                seed.category,
                cutoff_date.isoformat(),
            )
            continue

        for pagination_url in extract_pagination_urls(result.content, result.final_url):
            if pagination_url not in seen_pages and pagination_url not in queue:
                queue.append(pagination_url)

    if stale_skipped:
        logger.info(
            "通知栏目「%s」跳过早于学期起始日期的通知 %s 条",
            seed.category,
            stale_skipped,
        )
    if not candidates:
        if not stopped_early:
            logger.info(
                "通知栏目「%s」未发现服务端渲染条目，可能为 JavaScript 动态页，已跳过",
                seed.category,
            )
    else:
        logger.info(
            "通知栏目「%s」发现候选 %s 条（列表页 %s）",
            seed.category,
            len(candidates),
            page_count,
        )
    return candidates


def _select_full_candidates(candidates: list[NoticeCandidate]) -> list[NoticeCandidate]:
    """本学期全量选取：校历优先、指南全量、通知全量，不再设置总量配额。"""

    calendar = [item for item in candidates if item.notice_type == "calendar"][:1]
    guides = [item for item in candidates if item.notice_type == "guide"]
    notices = [item for item in candidates if item.notice_type == "notice"]
    guides.sort(key=lambda item: item.listing_date or "", reverse=True)
    notices.sort(key=lambda item: item.listing_date or "", reverse=True)

    selected: list[NoticeCandidate] = []
    selected_urls: set[str] = set()
    for item in [*calendar, *guides, *notices]:
        if item.url in selected_urls:
            continue
        selected.append(item)
        selected_urls.add(item.url)
    return selected


def _select_recent_candidates(candidates: list[NoticeCandidate]) -> list[NoticeCandidate]:
    """增量模式处理最近 N 天的 notice 与学生专区最新流程（guide），按列表日期倒序排列。"""

    recent = [item for item in candidates if item.notice_type in {"notice", "guide"}]
    recent.sort(key=lambda item: item.listing_date or "", reverse=True)
    return recent


def _select_candidates(candidates: list[NoticeCandidate], mode: str) -> list[NoticeCandidate]:
    if mode in {"full", "semester"}:
        return _select_full_candidates(candidates)
    if mode == "since":
        return _select_recent_candidates(candidates)

    calendar = [item for item in candidates if item.notice_type == "calendar"][:1]
    guides = [item for item in candidates if item.notice_type == "guide"]
    guides.sort(
        key=lambda item: next(
            (index for index, keyword in enumerate(SMOKE_GUIDE_PRIORITY) if keyword in item.title),
            99,
        )
    )
    selected = calendar + guides[:4]
    notices = [item for item in candidates if item.notice_type == "notice"]
    notices.sort(key=lambda item: item.listing_date or "", reverse=True)
    selected.extend(notices[: max(0, 15 - len(selected))])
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


def _resolve_publish_date(candidate: NoticeCandidate, html: bytes) -> str | None:
    """详情页日期可能落后于重新发布后的列表日期，取两者中较晚者。"""

    detail_date = _extract_publish_date(html)
    detail_parsed = _iso_date(detail_date)
    listing_parsed = _iso_date(candidate.listing_date)
    if listing_parsed is not None and (detail_parsed is None or listing_parsed > detail_parsed):
        return candidate.listing_date
    return detail_date or candidate.listing_date


def _looks_like_column_page(html: bytes) -> bool:
    """HTML 无正文容器且链接文字占比过高时，判定为栏目索引页。"""

    soup = BeautifulSoup(html, "lxml")
    if any(
        soup.select_one(selector) is not None
        for selector in NOTICE_CONTENT_CONTAINERS
    ):
        return False
    text = " ".join(soup.get_text(" ", strip=True).split())
    if not text:
        return True
    link_text_length = sum(
        len(" ".join(anchor.get_text(" ", strip=True).split()))
        for anchor in soup.find_all("a")
    )
    return link_text_length / len(text) >= COLUMN_PAGE_LINK_DENSITY


def _has_publish_date(candidate: NoticeCandidate, html: bytes) -> bool:
    return bool(candidate.listing_date or _extract_publish_date(html))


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
    for image in scope.find_all("img"):
        alt_text = _clean_attachment_name(image.get("alt"))
        # 校历页常见懒加载/原图属性，src 可能只是占位图；逐个尝试并去重。
        for attribute in IMAGE_SOURCE_ATTRIBUTES:
            source = image.get(attribute)
            if not source:
                continue
            add(
                str(source).strip(),
                IMAGE_SUFFIXES,
                name=alt_text,
                is_image=True,
            )
    return urls


def _image_urls(attachment_links: list[Any]) -> list[str]:
    return image_attachment_urls(attachment_links)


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
        result = fetcher.fetch(image_urls[0], referer=candidate.url)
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
    publish_date = _resolve_publish_date(candidate, result.content)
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
        "listing_date": candidate.listing_date,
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

    academic_year = resolve_notice_academic_year(
        title=candidate.title,
        content=item["content"],
        publish_date=publish_date,
        notice_type=candidate.notice_type,
    )
    item["academic_year"] = academic_year
    item["is_expired"] = is_notice_expired(
        candidate.notice_type,
        title=candidate.title,
        content=item["content"],
        publish_date=publish_date,
        academic_year=academic_year,
    )
    item["review_required"] = bool(item["review_reasons"])
    return item


def _notice_needs_refetch(existing: dict[str, Any]) -> bool:
    """旧缓存正文异常或校历缺图时重抓，避免占位正文与图片线索丢失。"""

    content = str(existing.get("content") or "").strip()
    title = str(existing.get("title") or "").strip()
    if not content or content == title or content in PLACEHOLDER_CONTENTS:
        return True
    if existing.get("notice_type") != "calendar":
        return False
    if len(content) < CALENDAR_MIN_CONTENT_LENGTH:
        return True
    links = existing.get("attachment_links")
    return not image_attachment_urls(links if isinstance(links, list) else [])


def _should_refetch_incremental(existing: dict[str, Any], candidate: NoticeCandidate) -> bool:
    """增量模式下判断已入库通知是否因列表日期或标题变化而需要重抓。"""

    if _notice_needs_refetch(existing):
        return True

    listing_date = _iso_date(candidate.listing_date)
    if listing_date is not None:
        previous = _iso_date(
            str(existing.get("listing_date") or existing.get("publish_date") or "")
        )
        if previous is None or listing_date > previous:
            return True

    candidate_title = candidate.title.strip()
    return bool(candidate_title) and candidate_title != str(existing.get("title") or "").strip()


def _already_downloaded(existing: dict[str, Any] | None) -> bool:
    if not existing or existing.get("download_status") != "downloaded":
        return False
    file_path = existing.get("file_path")
    if not file_path or not (PROJECT_ROOT / str(file_path)).exists():
        return False
    return not _notice_needs_refetch(existing)


def _discover_public_seeds(
    fetcher: PoliteFetcher,
    logger: logging.Logger,
    *,
    max_pages: int = 6,
    portals: str | list[str] | None = None,
) -> list[ListingSeed]:
    """从已启用的学生处首页发现“资助育人”等公开新闻列表栏目。"""

    active_portals = normalize_notice_portals(
        portals if portals is not None else settings.notice_sync_enabled_portals
    )
    specs = ((XSGL_HOME, "xsgl", XSGL_NEWS_KEYWORDS),)
    discovered: list[ListingSeed] = []
    seen: set[tuple[str, str]] = set()
    for homepage, portal, keywords in specs:
        if portal not in active_portals:
            continue
        try:
            result = fetcher.fetch(homepage)
        except CrawlSkipped as exc:
            logger.info("跳过首页栏目发现 %s：%s", homepage, exc.reason)
            continue
        except CrawlError as exc:
            logger.warning("首页栏目发现失败 %s：%s", homepage, exc)
            continue
        if result.status_code != 200:
            logger.warning("首页栏目发现 HTTP %s：%s", result.status_code, homepage)
            continue

        soup = BeautifulSoup(result.content, "lxml")
        for anchor in soup.find_all("a", href=True):
            title = " ".join(anchor.get_text(" ", strip=True).split())
            if not title or not any(keyword in title for keyword in keywords):
                continue
            href = str(anchor.get("href", "")).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            absolute = urljoin(result.final_url, href)
            if not is_allowed_url(absolute) or is_auth_url(absolute):
                continue
            if absolute.rstrip("/") == homepage.rstrip("/"):
                continue
            if portal == "xsgl" and "newslist" not in absolute.lower():
                continue
            if (portal, absolute) in seen:
                continue
            seen.add((portal, absolute))
            discovered.append(
                ListingSeed(
                    portal,
                    title[:40],
                    absolute,
                    notice_type="notice",
                    max_pages=max_pages,
                )
            )
            logger.info("发现公开新闻栏目：%s -> %s", title, absolute)

    return discovered


def _merge_seeds(seeds: list[ListingSeed]) -> list[ListingSeed]:
    merged: list[ListingSeed] = []
    seen: set[tuple[str, str]] = set()
    for seed in seeds:
        key = (seed.url, seed.notice_type or "")
        if key in seen:
            continue
        seen.add(key)
        merged.append(seed)
    return merged


def _build_seeds(
    mode: str,
    fetcher: PoliteFetcher,
    logger: logging.Logger,
    *,
    portals: str | list[str] | None = None,
) -> list[ListingSeed]:
    smoke = mode == "smoke"
    active_portals = normalize_notice_portals(
        portals if portals is not None else settings.notice_sync_enabled_portals
    )
    if not active_portals:
        return []
    # 日期截断会负责停止翻页，这里给出足够页数覆盖整个学期，避免提前漏抓。
    notice_pages = 1 if smoke else 12
    xsgl_pages = 1 if smoke else 6
    guide_pages = 1 if smoke else (2 if mode == "since" else 6)
    jwc_enabled = "jwc" in active_portals
    calendar_seed = ListingSeed(
        "jwc",
        "校历",
        JWC_CALENDAR_LIST,
        notice_type="calendar",
        max_pages=1,
        title_filter=("2026-2027", "2026—2027"),
    )
    guide_seed = ListingSeed(
        "jwc",
        "学生专区",
        JWC_GUIDE_LIST,
        notice_type="guide",
        max_pages=guide_pages,
    )
    notice_seeds: list[ListingSeed] = []
    if jwc_enabled:
        notice_seeds.append(
            ListingSeed(
                "jwc",
                "通知公告",
                JWC_NOTICE_LIST,
                notice_type="notice",
                max_pages=notice_pages,
            )
        )
        notice_seeds.append(
            ListingSeed(
                "jwc",
                "学科竞赛",
                JWC_COMPETITION_LIST,
                notice_type="notice",
                max_pages=notice_pages,
            )
        )
        notice_seeds.append(
            ListingSeed(
                "jwc",
                "毕业论文",
                JWC_THESIS_LIST,
                notice_type="notice",
                max_pages=notice_pages,
            )
        )
        notice_seeds.append(
            ListingSeed(
                "jwc",
                "实践教学",
                JWC_PRACTICE_OTHER_LIST,
                notice_type="notice",
                max_pages=notice_pages,
            )
        )
    if "xsgl" in active_portals:
        notice_seeds.extend(
            [
                ListingSeed(
                    "xsgl",
                    "学生资助",
                    XSGL_AID_LIST,
                    notice_type="notice",
                    max_pages=xsgl_pages,
                ),
                ListingSeed(
                    "xsgl",
                    "评奖评优",
                    XSGL_AWARD_LIST,
                    notice_type="notice",
                    max_pages=xsgl_pages,
                ),
                ListingSeed(
                    "xsgl",
                    "公示公告",
                    XSGL_NOTICE_HOME,
                    notice_type="notice",
                    max_pages=1,
                ),
            ]
        )
    if jwc_enabled:
        notice_seeds.append(
            ListingSeed(
                "jwc",
                "校内通知",
                JWC_INTERNAL_NOTICE_LIST,
                notice_type="notice",
                max_pages=notice_pages,
                requires_auth=True,
            )
        )
    notice_seeds.extend(
        _discover_public_seeds(
            fetcher,
            logger,
            max_pages=1 if smoke else 6,
            portals=active_portals,
        )
    )
    leading_seeds = [calendar_seed, guide_seed] if jwc_enabled else []
    if mode == "since":
        selected = [guide_seed, *notice_seeds] if jwc_enabled else notice_seeds
    else:
        selected = [*leading_seeds, *notice_seeds]
    return _merge_seeds(selected)


def _published_before_cutoff(
    candidate: NoticeCandidate,
    result: Any,
    cutoff_date: date | None,
    *,
    include_guides: bool = False,
) -> bool:
    if cutoff_date is None:
        return False
    if candidate.notice_type != "notice" and not (
        include_guides and candidate.notice_type == "guide"
    ):
        return False
    published = _resolve_publish_date(candidate, result.content)
    published_date = _iso_date(published)
    return published_date is not None and published_date < cutoff_date


def _write_auth_status(
    mode: str,
    since_days: int | None,
    auth_state: CrawlAuthState,
    *,
    candidate_count: int,
    selected_count: int,
    changed_urls: list[str] | None = None,
    since_date: date | None = None,
) -> None:
    AUTH_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "mode": mode,
        "since_days": since_days,
        "since_date": since_date.isoformat() if since_date is not None else None,
        "auth_expired": auth_state.expired,
        "auth_message": auth_state.message,
        "candidate_count": candidate_count,
        "selected_count": selected_count,
        "changed_urls": sorted(set(changed_urls or [])),
    }
    temporary = AUTH_STATUS_PATH.with_name(f"{AUTH_STATUS_PATH.name}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(AUTH_STATUS_PATH)


def _coerce_since_date(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValueError("--since-date 必须为 YYYY-MM-DD") from exc


def run(
    mode: str,
    since_days: int | None = None,
    since_date: date | str | None = None,
    *,
    portals: str | list[str] | None = None,
) -> int:
    if since_days is not None and since_days < 1:
        raise ValueError("--since-days 必须大于 0")
    resolved_since_date = _coerce_since_date(since_date)
    incremental = since_days is not None or resolved_since_date is not None
    active_portals = normalize_notice_portals(
        portals if portals is not None else settings.notice_sync_enabled_portals
    )

    logger = setup_script_logging("crawl_notices", LOG_PATH)
    if not active_portals:
        logger.info("未启用任何通知同步来源，跳过本次通知采集")
        return 0
    logger.info("本次抓取启用的通知来源：%s", "、".join(active_portals))
    auth_state = CrawlAuthState()
    auth_path = Path(settings.zufe_auth_state_path).expanduser()
    if not auth_path.is_absolute():
        if auth_path.parts and auth_path.parts[0] == "data":
            auth_path = _DATA_ROOT.joinpath(*auth_path.parts[1:])
        else:
            auth_path = PROJECT_ROOT / auth_path
    fetcher = PoliteFetcher(auth_state_path=auth_path)
    store = ManifestStore(MANIFEST_PATH)
    blocked_urls = read_blocked_notice_urls(BLOCKLIST_PATH)
    if blocked_urls:
        logger.info("已加载通知 URL 黑名单 %s 条", len(blocked_urls))
    if resolved_since_date is not None:
        cutoff_date = resolved_since_date
        mode_label = f"since-{resolved_since_date.isoformat()}"
    elif since_days is not None:
        cutoff_date = date.today() - timedelta(days=since_days)
        mode_label = f"since-{since_days}"
    else:
        cutoff_date = settings.notice_semester_start_date
        mode_label = mode
    seed_mode = "since" if incremental else mode
    candidates: dict[str, NoticeCandidate] = {}
    selected: list[NoticeCandidate] = []
    changed_urls: set[str] = set()

    try:
        seeds = _build_seeds(seed_mode, fetcher, logger, portals=active_portals)
        for seed in seeds:
            if seed.requires_auth and not fetcher.has_auth_session:
                auth_state.mark_expired(
                    "未找到教务处登录会话，请运行 python -m app.cli login-zufe"
                )
                logger.warning(
                    "认证栏目「%s」缺少登录会话，已跳过；公开栏目继续同步",
                    seed.category,
                )
                continue
            for url, candidate in _collect_candidates(
                seed,
                fetcher,
                logger,
                cutoff_date=cutoff_date,
                auth_state=auth_state,
                blocked_urls=blocked_urls,
                include_guides_cutoff=incremental,
            ).items():
                existing_candidate = candidates.get(url)
                if existing_candidate is None or NOTICE_TYPE_PRIORITY.get(
                    candidate.notice_type, 99
                ) < NOTICE_TYPE_PRIORITY.get(existing_candidate.notice_type, 99):
                    candidates[url] = candidate

        selected = _select_candidates(list(candidates.values()), seed_mode)
        logger.info(
            "通知模式 %s：候选 %s 条，选中 %s 条，学期/增量截止 %s",
            mode_label,
            len(candidates),
            len(selected),
            cutoff_date.isoformat(),
        )

        for index, candidate in enumerate(selected, start=1):
            if candidate.url in blocked_urls:
                logger.info(
                    "[%s/%s] 跳过黑名单 URL：%s",
                    index,
                    len(selected),
                    candidate.url,
                )
                continue
            existing = store.get(candidate.url)
            incremental_refetch = False
            if incremental and existing is not None:
                if not _should_refetch_incremental(existing, candidate):
                    logger.info(
                        "[%s/%s] 增量跳过已入库：%s",
                        index,
                        len(selected),
                        candidate.title,
                    )
                    continue
                incremental_refetch = True
                logger.info(
                    "[%s/%s] 增量检测到更新，重新采集：%s",
                    index,
                    len(selected),
                    candidate.title,
                )
            if not incremental_refetch and _already_downloaded(existing):
                logger.info("[%s/%s] 断点跳过：%s", index, len(selected), candidate.title)
                continue

            logger.info("[%s/%s] 采集通知：%s", index, len(selected), candidate.title)
            try:
                result = fetcher.fetch(candidate.url)
            except CrawlAuthExpired as exc:
                is_jwc_contentdt = (
                    candidate.portal == "jwc"
                    and "contentdt.jsp" in candidate.url.lower()
                    and fetcher.has_auth_session
                )
                if candidate.requires_auth or is_jwc_contentdt:
                    auth_state.mark_expired(str(exc.reason))
                    logger.warning(
                        "认证通知登录会话失效（%s），已跳过：%s",
                        exc.reason,
                        candidate.title,
                    )
                else:
                    logger.info("跳过需登录页面 %s：%s", candidate.url, exc.reason)
                continue
            except CrawlSkipped as exc:
                logger.info("跳过受限页面 %s：%s", candidate.url, exc.reason)
                continue
            except CrawlError as exc:
                logger.warning("通知采集失败 %s：%s", candidate.url, exc)
                continue

            kind = classify_kind(candidate.url, result.content_type)
            if (
                kind == "html"
                and not _has_publish_date(candidate, result.content)
                and _looks_like_column_page(result.content)
            ):
                logger.info("疑似栏目索引页，跳过不入清单：%s", candidate.url)
                continue

            if _published_before_cutoff(
                candidate,
                result,
                cutoff_date,
                include_guides=incremental,
            ):
                logger.info(
                    "正文发布日期早于 %s，跳过：%s",
                    cutoff_date.isoformat(),
                    candidate.title,
                )
                continue

            if (
                incremental
                and candidate.notice_type in {"notice", "guide"}
                and not _has_publish_date(candidate, result.content)
            ):
                logger.info(
                    "增量模式未提取到发布日期，跳过：%s",
                    candidate.title,
                )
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
                changed_urls.add(candidate.url)
                store.save(mode=mode_label)
                continue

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
            changed_urls.add(candidate.url)
            store.save(mode=mode_label)
    finally:
        fetcher.close()
        store.save(mode=mode_label)
        _write_auth_status(
            mode_label,
            since_days,
            auth_state,
            candidate_count=len(candidates),
            selected_count=len(selected),
            changed_urls=sorted(changed_urls),
            since_date=resolved_since_date,
        )

    logger.info("通知采集完成：清单 %s 条；%s", len(store.items), MANIFEST_PATH)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="教务处通知、指南与校历采集（可选学生处）")
    parser.add_argument(
        "--portals",
        metavar="LIST",
        help="启用的通知来源，逗号分隔（默认读取 NOTICE_SYNC_ENABLED_PORTALS，如 jwc 或 jwc,xsgl）",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--smoke", action="store_true", help="校历与近期核心通知")
    mode_group.add_argument(
        "--full",
        "--semester",
        dest="full",
        action="store_true",
        help="按本学期全量采集通知、指南与校历",
    )
    mode_group.add_argument(
        "--since-days",
        type=int,
        metavar="N",
        help="增量模式：只抓最近 N 天内的通知，并跳过清单中已有 URL",
    )
    mode_group.add_argument(
        "--since-date",
        metavar="YYYY-MM-DD",
        help="增量模式：从指定日期起抓取，并跳过清单中已有 URL",
    )
    args = parser.parse_args()
    if args.since_days is not None and args.since_days < 1:
        parser.error("--since-days 必须大于 0")
    if args.portals is not None:
        try:
            normalize_notice_portals(args.portals)
        except ValueError as exc:
            parser.error(f"--portals 无效：{exc}")
    if args.since_date is not None:
        try:
            since_date = date.fromisoformat(args.since_date)
        except ValueError:
            parser.error("--since-date 必须为 YYYY-MM-DD")
        raise SystemExit(run("since", since_date=since_date, portals=args.portals))
    if args.since_days is not None:
        raise SystemExit(
            run("since", since_days=args.since_days, portals=args.portals)
        )
    mode = "full" if args.full else "smoke"
    raise SystemExit(run(mode, portals=args.portals))


if __name__ == "__main__":
    main()
