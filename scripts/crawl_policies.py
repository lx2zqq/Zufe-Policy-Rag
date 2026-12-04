"""白名单政策采集与核验清单导出。

用法：
    python scripts/crawl_policies.py --smoke
    python scripts/crawl_policies.py --full

仅访问 open/xsgl/jwc 三个公开站点，不绕过登录或动态加载限制。
"""

from __future__ import annotations

import argparse
import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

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
    is_auth_url,
    is_policy_title,
    save_raw_file,
    setup_script_logging,
)
from app.services.ingestion.manifest_io import write_manifest_csv
from app.services.ingestion.metadata_extractor import extract_metadata
from app.services.ingestion.parser import parse_document

MANIFEST_JSON = PROJECT_ROOT / "data" / "manifests" / "policies_manifest.json"
MANIFEST_CSV = PROJECT_ROOT / "data" / "manifests" / "policies_manifest.csv"
RAW_ROOT = PROJECT_ROOT / "data" / "raw"
LOG_PATH = PROJECT_ROOT / "data" / "logs" / "crawl_policies.log"

OPEN_UNDERGRAD = "https://open.zufe.edu.cn/info/2000/8411.htm"
OPEN_TEACHING = "https://open.zufe.edu.cn/info/2000/8404.htm"
OPEN_RULES = "https://open.zufe.edu.cn/wjgd1/xngd.htm"
OPEN_LAWS = "https://open.zufe.edu.cn/wjgd1/flfg.htm"
OPEN_INDEX = "https://open.zufe.edu.cn/gknr1/zdwjhb.htm"
XSGL_RULES = (
    "https://xsgl.zufe.edu.cn/Website/Home/NewsList?"
    "C3E2EC5EEB59745FC147FBAC12E2A61026C106C8B5F0C684DB31939680AD4968.shtml"
)
JWC_LIST = "https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid={tree_id}"

SMOKE_SEEDS = [
    ListingSeed("open", "本科生管理类", OPEN_UNDERGRAD, max_pages=1),
    ListingSeed("open", "教学类", OPEN_TEACHING, max_pages=1),
    ListingSeed("xsgl", "学校规章", XSGL_RULES, max_pages=1),
    ListingSeed("jwc", "教学管理", JWC_LIST.format(tree_id=1044), max_pages=1),
]

FULL_SEEDS = [
    ListingSeed("open", "制度文件汇编", OPEN_INDEX, discover_subcategories=True, max_pages=3),
    ListingSeed("open", "校内规定", OPEN_RULES, max_pages=3),
    ListingSeed("open", "法律法规", OPEN_LAWS, max_pages=3),
    ListingSeed("xsgl", "学校规章", XSGL_RULES, max_pages=5),
    ListingSeed("jwc", "教学管理", JWC_LIST.format(tree_id=1044), max_pages=4),
    ListingSeed("jwc", "教务管理", JWC_LIST.format(tree_id=1045), max_pages=4),
    ListingSeed("jwc", "教改和教学建设", JWC_LIST.format(tree_id=1046), max_pages=4),
    ListingSeed("jwc", "实践教学管理", JWC_LIST.format(tree_id=1047), max_pages=4),
    ListingSeed("jwc", "其他", JWC_LIST.format(tree_id=1048), max_pages=4),
]
FULL_SELECTION_LIMIT = 150

SMOKE_PRIORITY = (
    "勤工助学",
    "本科学生奖学金评审办法",
    "学籍管理规定",
    "学生违纪处分规定",
    "学生资助管理办法",
    "学生申诉管理办法",
    "综合测评",
    "荣誉称号",
)
SMOKE_KEYWORDS = (
    *SMOKE_PRIORITY,
    "奖学金",
    "资助",
    "学籍",
    "本科生",
    "教学管理",
    "考试",
    "公寓",
    "学分",
)


ATTACHMENT_KINDS = {"pdf", "docx"}
ATTACHMENT_TITLE_HINTS = ("附件", "全文", "下载", "正文")
ATTACHMENT_STUB_MAX_CHARS = 120


@dataclass(slots=True)
class Candidate:
    url: str
    title: str
    portal: str
    category: str
    kind: str
    listing_date: str | None
    discovered_from: str


def _main_attachment_url(html: bytes, base_url: str) -> str | None:
    """从 HTML 政策页中挑选最可能承载正文的 PDF/DOCX 主附件。"""

    soup = BeautifulSoup(html, "lxml")
    candidates: list[tuple[str, str, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href)
        if not is_allowed_url(absolute) or is_auth_url(absolute):
            continue
        kind = classify_kind(absolute)
        if kind not in ATTACHMENT_KINDS:
            continue
        title_attr = " ".join(str(anchor.get("title", "")).split())
        text = " ".join(anchor.get_text(" ", strip=True).split())
        candidates.append((title_attr or text, absolute, kind))
    if not candidates:
        return None

    def rank(candidate: tuple[str, str, str]) -> tuple[int, int, str]:
        title, url, kind = candidate
        hinted = any(token in title for token in ATTACHMENT_TITLE_HINTS)
        kind_rank = 0 if kind == "pdf" else 1
        return (0 if hinted else 1, kind_rank, url)

    return min(candidates, key=rank)[1]


def _needs_attachment(parsed: Any) -> bool:
    if not parsed.ok:
        # 正文清洗后为空时，附件往往才是真正的政策原文。
        return True
    text = (parsed.text or "").strip()
    if len(text) <= ATTACHMENT_STUB_MAX_CHARS:
        return True
    return len(text) <= 300 and any(
        token in text for token in ("详见附件", "见附件", "附件为准")
    )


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
        ">",
        ">>",
    }


def _collect_from_listing(
    seed: ListingSeed,
    fetcher: PoliteFetcher,
    logger: logging.Logger,
) -> dict[str, Candidate]:
    candidates: dict[str, Candidate] = {}
    queue = [seed.url]
    seen_pages: set[str] = set()
    page_count = 0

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
            logger.warning("列表页请求失败 %s：%s", page_url, exc)
            continue

        if result.status_code != 200:
            logger.warning("列表页 HTTP %s：%s", result.status_code, page_url)
            continue

        for link in extract_links(result.content, result.final_url):
            if _is_navigation_title(link.title) or link.kind == "unknown":
                continue
            if not is_policy_title(link.title):
                continue
            candidates.setdefault(
                link.url,
                Candidate(
                    url=link.url,
                    title=link.title,
                    portal=seed.portal,
                    category=seed.category,
                    kind=link.kind,
                    listing_date=link.listing_date.isoformat() if link.listing_date else None,
                    discovered_from=page_url,
                ),
            )

        for pagination_url in extract_pagination_urls(result.content, result.final_url):
            if pagination_url not in seen_pages and pagination_url not in queue:
                queue.append(pagination_url)

    logger.info("栏目「%s」发现候选政策 %s 份", seed.category, len(candidates))
    return candidates


def _discover_subcategory_seeds(
    seed: ListingSeed,
    fetcher: PoliteFetcher,
    logger: logging.Logger,
) -> list[ListingSeed]:
    if not seed.discover_subcategories:
        return []
    try:
        result = fetcher.fetch(seed.url)
    except (CrawlSkipped, CrawlError) as exc:
        logger.warning("无法读取制度文件汇编入口：%s", exc)
        return []
    if result.status_code != 200:
        return []

    seeds: list[ListingSeed] = []
    for link in extract_links(result.content, result.final_url):
        if not link.title.endswith("类"):
            continue
        if "/info/2000/" not in link.url:
            continue
        seeds.append(
            ListingSeed(
                portal=seed.portal,
                category=link.title,
                url=link.url,
                max_pages=3,
            )
        )
    logger.info("制度文件汇编发现 %s 个子栏目", len(seeds))
    return seeds


def _select_candidates(candidates: list[Candidate], mode: str) -> list[Candidate]:
    priority = [
        candidate
        for candidate in candidates
        if any(keyword in candidate.title for keyword in SMOKE_PRIORITY)
    ]
    if mode == "smoke":
        secondary = [
            candidate
            for candidate in candidates
            if candidate not in priority
            and any(keyword in candidate.title for keyword in SMOKE_KEYWORDS)
        ]
        return (priority + secondary)[:20]

    selected: list[Candidate] = []
    selected_urls: set[str] = set()

    def add(candidate: Candidate) -> None:
        if candidate.url not in selected_urls and len(selected) < FULL_SELECTION_LIMIT:
            selected.append(candidate)
            selected_urls.add(candidate.url)

    for candidate in priority:
        add(candidate)
    remaining = [candidate for candidate in candidates if candidate.url not in selected_urls]
    by_portal: dict[str, list[Candidate]] = {"open": [], "xsgl": [], "jwc": []}
    for candidate in remaining:
        by_portal.setdefault(candidate.portal, []).append(candidate)

    while len(selected) < FULL_SELECTION_LIMIT and any(by_portal.values()):
        for portal in ("open", "xsgl", "jwc"):
            queue = by_portal.get(portal) or []
            if queue:
                add(queue.pop(0))
    return selected


def _build_manifest_item(
    candidate: Candidate,
    result: Any,
    parsed: Any,
    raw_relative: Path | None,
) -> dict[str, Any]:
    metadata = (
        extract_metadata(parsed.text, title_hint=candidate.title) if parsed.ok else None
    )
    review_reasons: list[str] = []
    if result.status_code != 200:
        review_reasons.append(f"HTTP 状态码异常：{result.status_code}")
    if parsed.parse_error:
        review_reasons.append(parsed.parse_error)
    if metadata is not None:
        review_reasons.extend(metadata.review_reasons)
    if raw_relative is None:
        review_reasons.append("未保存原始文件")
    review_reasons = list(dict.fromkeys(reason for reason in review_reasons if reason))

    item: dict[str, Any] = {
        "id": hashlib.sha1(candidate.url.encode("utf-8")).hexdigest()[:16],
        "title": candidate.title,
        "source_portal": candidate.portal,
        "category": candidate.category,
        "source_url": candidate.url,
        # 非 HTML 候选本身就是附件，source_url 已指向文件，避免重复写入。
        # HTML 页面仅在解析出独立主附件时由调用方补写 attachment_url。
        "attachment_url": None,
        "discovered_from": candidate.discovered_from,
        "listing_date": candidate.listing_date,
        "fetched_at": result.fetched_at.isoformat(timespec="seconds"),
        "http_status": result.status_code,
        "content_type": result.content_type,
        "download_status": "downloaded" if raw_relative is not None else "failed",
        "file_path": str(raw_relative).replace("\\", "/") if raw_relative else None,
        "file_type": parsed.file_type,
        "content_hash": parsed.content_hash if parsed.ok else None,
        "doc_number": metadata.doc_number if metadata else None,
        "issue_date": metadata.issue_date.isoformat() if metadata and metadata.issue_date else None,
        "effective_date": (
            metadata.effective_date.isoformat() if metadata and metadata.effective_date else None
        ),
        "applicable_grades": metadata.applicable_grades if metadata else ["all"],
        "applicable_student_types": (
            metadata.applicable_student_types if metadata else ["本科生"]
        ),
        "parse_error": parsed.parse_error,
        "review_required": bool(review_reasons),
        "review_reasons": review_reasons,
        "notes": metadata.warnings if metadata else [],
        "attachment_checked": True,
    }
    return item


def _already_downloaded(existing: dict[str, Any] | None) -> bool:
    if not existing or existing.get("download_status") != "downloaded":
        return False
    file_path = existing.get("file_path")
    if not file_path or not (PROJECT_ROOT / str(file_path)).exists():
        return False
    # 旧清单中的 HTML 政策页未检查过内嵌附件，允许重抓一次。
    if existing.get("file_type") == "html" and not existing.get("attachment_checked"):
        return False
    return True


def run(mode: str) -> int:
    logger = setup_script_logging("crawl_policies", LOG_PATH)
    fetcher = PoliteFetcher()
    store = ManifestStore(MANIFEST_JSON)
    seeds = list(SMOKE_SEEDS if mode == "smoke" else FULL_SEEDS)

    candidates: dict[str, Candidate] = {}
    try:
        for seed in seeds:
            for sub_seed in _discover_subcategory_seeds(seed, fetcher, logger):
                candidates.update(_collect_from_listing(sub_seed, fetcher, logger))
            candidates.update(_collect_from_listing(seed, fetcher, logger))

        selected = _select_candidates(list(candidates.values()), mode)
        logger.info("模式 %s：候选 %s 份，选中 %s 份", mode, len(candidates), len(selected))
        if len(selected) < 10:
            logger.warning("首批候选少于 10 份，请检查站点结构或网络状态")
        if mode == "full" and len(selected) < 120:
            logger.warning("全量候选不足 120 份，可能受栏目改版、网络或分页限制影响")

        for index, candidate in enumerate(selected, start=1):
            existing = store.get(candidate.url)
            if _already_downloaded(existing):
                logger.info("[%s/%s] 断点跳过：%s", index, len(selected), candidate.title)
                continue

            logger.info("[%s/%s] 采集：%s", index, len(selected), candidate.title)
            try:
                result = fetcher.fetch(candidate.url)
            except CrawlSkipped as exc:
                logger.info("跳过受限或不适用页面 %s：%s", candidate.url, exc.reason)
                continue
            except CrawlError as exc:
                logger.warning("采集失败 %s：%s", candidate.url, exc)
                continue

            if result.status_code != 200:
                item = _build_manifest_item(
                    candidate,
                    result,
                    parse_document(
                        b"",
                        filename=f"error-{result.status_code}",
                        content_type=result.content_type,
                        source_url=candidate.url,
                    ),
                    None,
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
            item = _build_manifest_item(candidate, result, parsed, relative_path)

            if kind == "html":
                attachment_url = _main_attachment_url(result.content, result.final_url)
                if attachment_url and _needs_attachment(parsed):
                    try:
                        attachment_result = fetcher.fetch(attachment_url)
                    except (CrawlSkipped, CrawlError) as exc:
                        logger.warning("政策主附件下载失败 %s：%s", attachment_url, exc)
                    else:
                        attachment_kind = classify_kind(
                            attachment_url, attachment_result.content_type
                        )
                        if (
                            attachment_result.status_code == 200
                            and attachment_kind in ATTACHMENT_KINDS
                        ):
                            attachment_path, attachment_relative = save_raw_file(
                                RAW_ROOT,
                                candidate.portal,
                                attachment_url,
                                attachment_result.content,
                                attachment_kind,
                            )
                            attachment_parsed = parse_document(
                                attachment_result.content,
                                filename=attachment_path.name,
                                content_type=attachment_result.content_type,
                                source_url=candidate.url,
                            )
                            if attachment_parsed.ok:
                                item = _build_manifest_item(
                                    candidate,
                                    result,
                                    attachment_parsed,
                                    attachment_relative,
                                )
                                item["attachment_url"] = attachment_url
                                item["notes"] = [
                                    *item.get("notes", []),
                                    f"正文为附件引导页，已改用主附件：{attachment_url}",
                                ]

            if item.get("review_required"):
                logger.info(
                    "待核验：%s（%s）",
                    candidate.title,
                    "；".join(item.get("review_reasons", [])),
                )
            store.upsert(item)
            store.save(mode=mode)

    finally:
        fetcher.close()

    store.save(mode=mode)
    write_manifest_csv(MANIFEST_CSV, store.items)
    pending = sum(1 for item in store.items if item.get("review_required"))
    logger.info(
        "政策采集完成：清单 %s 条，待核验 %s 条；JSON=%s，CSV=%s",
        len(store.items),
        pending,
        MANIFEST_JSON,
        MANIFEST_CSV,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="浙江财经大学公开政策白名单采集")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--smoke", action="store_true", help="首批 10–20 份核心样本")
    mode_group.add_argument("--full", action="store_true", help="全量扩展至最多 150 份")
    args = parser.parse_args()
    mode = "full" if args.full else "smoke"
    raise SystemExit(run(mode))


if __name__ == "__main__":
    main()
