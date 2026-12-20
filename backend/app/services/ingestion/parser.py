"""统一解析 HTML、PDF、DOCX 与 TXT，并完成正文清洗和内容哈希。"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import re
from collections.abc import Iterable
from pathlib import Path

from bs4 import BeautifulSoup, Tag
from docx import Document as DocxDocument
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from app.services.ingestion.types import ParsedDocument

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
HTML_EXTENSIONS = {".htm", ".html", ".xhtml"}
TEXT_EXTENSIONS = {".txt", ".text"}
SUPPORTED_EXTENSIONS = HTML_EXTENSIONS | TEXT_EXTENSIONS | {".pdf", ".docx"}
ZERO_WIDTH_RE = re.compile(r"[​-‍﻿]")
SPACE_RE = re.compile(r"[ \t\f\v]+")
MULTI_BLANK_RE = re.compile(r"\n{3,}")
PAGE_NUMBER_RE = re.compile(r"^\s*(?:第\s*\d+\s*页(?:\s*/?\s*共\s*\d+\s*页)?|[-—\s]*\d+[-—\s]*)\s*$")
PDF_SENTENCE_END = "。！？；：”’》）】!?;:"
PDF_REFLOW_BOUNDARY_RE = re.compile(
    r"^\s*(?:"
    r"第\s*[一二三四五六七八九十百零〇\d]+\s*[章节条]|"
    r"[一二三四五六七八九十]+[、.．]|"
    r"[（(][一二三四五六七八九十\d]+[）)]|"
    r"\d{1,3}[、.．)）]|"
    r"附件\s*\d*|"
    r"(?:注|备注)\s*[：:]|"
    r"\|.*\|\s*$|"
    r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*$|"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*$|"
    r"[^\s，。；：、]{2,24}(?:大学|学院|处|办公室|委员会|中心)\s*$"
    r")"
)
TABLE_CELL_LIST_RE = re.compile(r"^(?:\d{1,3}[、.．)）]|[（(]\d{1,3}[）)])")
PDF_TABLE_TOP_RATIO = 0.2
PDF_CHAPTER_SECTION_RE = re.compile(
    r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*[章节]"
)
PDF_ARTICLE_ONLY_RE = re.compile(
    r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*条\s*$"
)
PDF_NUMBERED_HEADING_RE = re.compile(
    r"^\s*(?:"
    r"[一二三四五六七八九十]+[、.．]|"
    r"[（(][一二三四五六七八九十]+[）)]|"
    r"\d{1,3}[、.．)）]"
    r")\s*\S"
)
PDF_SIGNATURE_RE = re.compile(
    r"^\s*(?:"
    r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|"
    r"[^\s，。；：、]{2,24}(?:大学|学院|处|办公室|委员会|中心)"
    r")\s*$"
)
PDF_DOC_NUMBER_RE = re.compile(
    r"[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*\d+\s*号"
)
PDF_ADDRESSEE_RE = re.compile(r"^各.+[：:]$")
PDF_STANDALONE_MAX_CHARS = 40
META_LINE_RE = re.compile(
    r"^\s*(?:来源(?:\s*/\s*作者)?|作者|发布(?:时间|日期)|发布时间|浏览次数|点击次数|"
    r"编辑|审核|字体|打印|关闭|分享|字号)\s*[：:]"
)
SITE_LINE_RE = re.compile(
    r"^\s*(?:上一篇(?:文章)?|下一篇(?:文章)?|版权所有|Copyright\b|"
    r"(?:网站维护|技术维护|本站维护|系统维护|平台维护)\s*[：:]?|"
    r"(?:主办单位|承办单位)\s*[：:]?|"
    r"(?:维护|主办|承办)\s*[：:]|技术支持|联系我们)\s*[：:]?",
    re.IGNORECASE,
)
META_CHARSET_RE = re.compile(
    br"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
ERROR_TITLE_RE = re.compile(r"(?i)(404|页面不存在|页面未找到|not\s*found|error\s*page|访问出错)")
NOISE_ATTR_RE = re.compile(
    r"(^|[-_\s])(nav|navbar|menu|breadcrumb|location|footer|copyright|share|sidebar|toolbar|"
    r"pagination|search|login|banner|recommend|related)([-_\s]|$)",
    re.IGNORECASE,
)
JS_SHELL_MARKERS = (
    "enable javascript",
    "请开启javascript",
    "请启用javascript",
    "window.location.href",
    "id=\"app\"",
)
WEB_BOILERPLATE_SCAN_LINES = 40
BREADCRUMB_START_RE = re.compile(
    r"^\s*(?:您现在的位置|当前位置|您的位置)\s*[：:]"
    r"|^\s*(?:网站)?首页\s*(?:>>|»|>)"
)
BREADCRUMB_CONTINUATION_RE = re.compile(
    r"^\s*(?:>>|»|>)"
    r"|^\s*(?:网站)?首页(?:\s*(?:>>|»|>).*)?$"
)
BREADCRUMB_STANDALONE_SEP_RE = re.compile(r"^\s*(?:>>|»|>)\s*$")
BREADCRUMB_NOT_CRUMB_RE = re.compile(
    r"浙江财经大学|[【《。！？；]|"
    r"^\s*第\s*[一二三四五六七八九十百零〇\d]+\s*[章节条]|"
    r"(?:办法|规定|条例|细则|实施方案|实施意见|通知|公告|章程)\s*$"
)
BREADCRUMB_CONTINUATION_MAX_CHARS = 40
BREADCRUMB_LEAF_MAX_CHARS = 16
BULLET_MENU_RE = re.compile(r"^\s*[●•]\s*(.*)$")
BULLET_MENU_MAX_CHARS = 12
BULLET_MENU_MIN_LINES = 3


class DocumentParseError(ValueError):
    """文件为空、魔数不符、文件损坏或页面为错误页。"""


def normalize_text(text: str) -> str:
    """规范换行、全角/不换行空白和多余空行，保留自然段结构。"""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("　", " ").replace("\xa0", " ").replace(" ", " ")
    text = ZERO_WIDTH_RE.sub("", text)

    cleaned_lines: list[str] = []
    for raw_line in text.split("\n"):
        line = SPACE_RE.sub(" ", raw_line).strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue
        cleaned_lines.append(line)

    while cleaned_lines and cleaned_lines[0] == "":
        cleaned_lines.pop(0)
    while cleaned_lines and cleaned_lines[-1] == "":
        cleaned_lines.pop()
    return MULTI_BLANK_RE.sub("\n\n", "\n".join(cleaned_lines)).strip()


def _is_short_bullet_menu_line(line: str) -> bool:
    match = BULLET_MENU_RE.match(line.strip())
    if match is None:
        return False
    item = SPACE_RE.sub(" ", match.group(1)).strip()
    return bool(item) and len(item) <= BULLET_MENU_MAX_CHARS


def strip_web_boilerplate(text: str) -> str:
    """剥离页面顶部导航与面包屑，仅在文档开头扫描以避免误伤正文。"""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    non_empty = [index for index, line in enumerate(lines) if line.strip()]
    scan = non_empty[:WEB_BOILERPLATE_SCAN_LINES]
    if not scan:
        return text

    breadcrumb_pos = next(
        (
            pos
            for pos, index in enumerate(scan)
            if BREADCRUMB_START_RE.match(lines[index].strip())
        ),
        None,
    )
    if breadcrumb_pos is not None:
        last_pos = breadcrumb_pos
        expect_leaf = bool(
            BREADCRUMB_STANDALONE_SEP_RE.match(lines[scan[breadcrumb_pos]].strip())
        )
        for pos in range(breadcrumb_pos + 1, len(scan)):
            candidate = lines[scan[pos]].strip()
            if (
                BREADCRUMB_CONTINUATION_RE.match(candidate)
                and len(candidate) <= BREADCRUMB_CONTINUATION_MAX_CHARS
            ):
                last_pos = pos
                expect_leaf = bool(BREADCRUMB_STANDALONE_SEP_RE.match(candidate))
                continue
            if (
                expect_leaf
                and len(candidate) <= BREADCRUMB_LEAF_MAX_CHARS
                and not BREADCRUMB_NOT_CRUMB_RE.search(candidate)
            ):
                last_pos = pos
                expect_leaf = False
                continue
            break
        cleaned = "\n".join(lines[scan[last_pos] + 1 :]).strip()
        return cleaned or text

    # 无面包屑时，仅处理文档最开头的连续短菜单项及其上方的单行站点名。
    for start_pos in (0, 1):
        if start_pos >= len(scan):
            continue
        run_end = start_pos
        while run_end < len(scan) and _is_short_bullet_menu_line(lines[scan[run_end]]):
            run_end += 1
        if run_end - start_pos >= BULLET_MENU_MIN_LINES:
            cleaned = "\n".join(lines[scan[run_end - 1] + 1 :]).strip()
            return cleaned or text

    return text


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_file_type(
    filename: str | None = None,
    content_type: str | None = None,
    data: bytes = b"",
) -> str:
    """结合后缀、Content-Type 与魔数判断实际文件类型。"""

    suffix = Path(filename).suffix.lower() if filename else ""
    if suffix in HTML_EXTENSIONS:
        return "html"
    if suffix in TEXT_EXTENSIONS:
        return "txt"
    if suffix == ".pdf":
        return "pdf"
    if suffix == ".docx":
        return "docx"
    if suffix == ".doc":
        return "doc"

    content_type = (content_type or "").lower()
    if "pdf" in content_type:
        return "pdf"
    if "wordprocessingml" in content_type:
        return "docx"
    if "msword" in content_type:
        return "doc"
    if "html" in content_type:
        return "html"
    if content_type.startswith("text/plain"):
        return "txt"

    stripped = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(PDF_MAGIC):
        return "pdf"
    if stripped.startswith(ZIP_MAGIC):
        return "docx"
    head = stripped[:512].lower()
    if head.startswith(b"<!doctype html") or b"<html" in head or b"<body" in head:
        return "html"
    return "txt" if data else "unknown"


def validate_magic(data: bytes, file_type: str) -> None:
    """按文件类型校验魔数，避免把 404 错页当成附件正文。"""

    if not data:
        raise DocumentParseError("文件为空，未获取到任何内容")
    if file_type == "pdf" and not data.startswith(PDF_MAGIC):
        raise DocumentParseError("PDF 魔数校验失败，文件可能不是有效 PDF")
    if file_type == "docx" and not data.startswith(ZIP_MAGIC):
        raise DocumentParseError("DOCX 魔数校验失败，文件可能已损坏或并非 DOCX")
    if file_type == "doc":
        raise DocumentParseError("暂不支持旧版 .doc 二进制文件，请转换为 PDF 或 DOCX 后复核")
    if file_type == "html":
        head = data.lstrip(b"\xef\xbb\xbf \t\r\n")[:512].lower()
        if head.startswith(PDF_MAGIC) or head.startswith(ZIP_MAGIC):
            raise DocumentParseError("HTML 魔数校验失败，响应内容与网页类型不符")


def _decode_text(data: bytes) -> tuple[str, str | None]:
    for encoding in ("utf-8-sig", "gb18030", "big5"):
        try:
            return data.decode(encoding), None
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "文本编码无法准确识别，已使用替换字符解码"


def _decode_html_bytes(data: bytes) -> tuple[str, str | None]:
    """优先按 meta charset 解码，缺失或失败时复用通用编码回退。"""

    match = META_CHARSET_RE.search(data[:4096])
    if match:
        encoding = match.group(1).decode("ascii", errors="ignore").strip().lower()
        if encoding in {"gb2312", "gbk", "gb_2312-80"}:
            encoding = "gb18030"
        elif encoding in {"utf-8", "utf8"}:
            encoding = "utf-8-sig"
        try:
            return data.decode(encoding), None
        except (LookupError, UnicodeDecodeError):
            pass
    return _decode_text(data)


def _extract_html_title(soup: BeautifulSoup) -> str | None:
    for tag in soup.find_all("h1"):
        title = normalize_text(tag.get_text("", strip=True))
        if 4 <= len(title) <= 200:
            return title
    if soup.title:
        title = normalize_text(soup.title.get_text("", strip=True))
        title = re.sub(
            r"\s*[-_|]\s*(?:浙江财经大学|教务处|学生工作部|学生处).*$",
            "",
            title,
        )
        if len(title) >= 4:
            return title
    for tag in soup.find_all("h2"):
        title = normalize_text(tag.get_text("", strip=True))
        if 4 <= len(title) <= 200:
            return title
    return None


def _looks_like_error_page(soup: BeautifulSoup) -> bool:
    title = normalize_text(soup.title.get_text(" ", strip=True)) if soup.title else ""
    heading = ""
    for tag_name in ("h1", "h2"):
        tag = soup.find(tag_name)
        if tag:
            heading = normalize_text(tag.get_text(" ", strip=True))
            if heading:
                break
    body_text = normalize_text(soup.get_text(" ", strip=True))
    headline = f"{title} {heading}".strip()
    if ERROR_TITLE_RE.search(headline):
        return True
    if len(body_text) < 300 and ERROR_TITLE_RE.search(body_text):
        return True
    lowered = body_text.lower()
    return len(body_text) < 120 and any(marker in lowered for marker in JS_SHELL_MARKERS)


def _remove_html_noise(container: Tag) -> None:
    for tag in container.find_all(
        ["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "button", "iframe"]
    ):
        tag.decompose()
    for tag in list(container.find_all(True)):
        if tag.parent is None:
            continue
        attrs = " ".join(
            [
                " ".join(tag.get("class", [])),
                str(tag.get("id", "")),
                str(tag.get("role", "")),
            ]
        )
        if NOISE_ATTR_RE.search(attrs) or tag.get("role") in {
            "navigation",
            "banner",
            "contentinfo",
            "search",
        }:
            tag.decompose()


def _markdown_table_lines(raw_rows: list[list[str]]) -> list[str]:
    """把原始表格行序列化为标准 Markdown 表格，兼容无表头与不规则列数。"""

    rows: list[list[str]] = []
    width = 0
    for raw_row in raw_rows:
        values = [
            _clean_table_cell(normalize_text(raw_cell) if raw_cell else "")
            for raw_cell in raw_row
        ]
        while values and not values[-1]:
            values.pop()
        if not any(values):
            continue
        rows.append(values)
        width = max(width, len(values))
    if not rows:
        return []
    width = max(width, 1)
    for row in rows:
        row.extend([""] * (width - len(row)))
    header = rows[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return lines


def _serialize_html_tables(container: Tag) -> None:
    """按行把 HTML 表格序列化为标准 Markdown 表格，避免行列错位或单元格粘连。"""

    for table in list(container.find_all("table")):
        # 嵌套表随父单元格文本一起保留，避免重复序列化。
        if table.find_parent("table") is not None:
            continue
        raw_rows: list[list[str]] = []
        for row in table.find_all("tr"):
            if row.find_parent("table") is not table:
                continue
            cells = row.find_all(["td", "th"], recursive=False)
            values = [cell.get_text(" ", strip=True) for cell in cells]
            if any(value.strip() for value in values):
                raw_rows.append(values)
        lines = _markdown_table_lines(raw_rows)
        if lines:
            table.replace_with("\n" + "\n".join(lines) + "\n")
        else:
            table.replace_with("\n")


def _select_content_container(soup: BeautifulSoup) -> Tag:
    # 先按站点常用的正文容器优先级查找；图片型正文即使没有文字也应保留容器。
    strong_selectors = (
        "article",
        "main article",
        ".wp_articlecontent",
        ".v_news_content",
        "#vsb_content",
        ".article",
        ".article-content",
        ".news-content",
        ".detail-content",
        ".content-detail",
        "#xg-content-box",
        "#content",
    )
    for selector in strong_selectors:
        nodes = [node for node in soup.select(selector) if isinstance(node, Tag)]
        if nodes:
            return max(nodes, key=lambda node: len(node.get_text(" ", strip=True)))

    for selector in (".content", "main"):
        nodes = [
            node
            for node in soup.select(selector)
            if isinstance(node, Tag) and len(node.get_text(" ", strip=True)) >= 30
        ]
        if nodes:
            return max(nodes, key=lambda node: len(node.get_text(" ", strip=True)))
    return soup.body or soup


def _html_to_text(data: bytes) -> tuple[str, str | None]:
    decoded, warning = _decode_html_bytes(data)
    if warning:
        logger.warning(warning)
    soup = BeautifulSoup(decoded, "lxml")
    if _looks_like_error_page(soup):
        raise DocumentParseError("页面为 404/错误页或纯 JavaScript 空壳，未提取到正文")

    title = _extract_html_title(soup)
    container = _select_content_container(soup)
    _remove_html_noise(container)
    for br in container.find_all("br"):
        br.replace_with("\n")
    _serialize_html_tables(container)

    # 只在块级元素前后插入换行，避免嵌套 span 把“浙财大学〔2020〕6号”拆成多行。
    block_tags = {
        "p",
        "div",
        "li",
        "tr",
        "td",
        "th",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "blockquote",
        "ul",
        "ol",
        "table",
    }
    for block in list(container.find_all(block_tags)):
        block.insert_before("\n")
        block.insert_after("\n")

    raw_text = container.get_text("", strip=False)
    kept_lines = [
        line
        for line in raw_text.splitlines()
        if not META_LINE_RE.match(line.strip()) and not SITE_LINE_RE.match(line.strip())
    ]
    text = strip_web_boilerplate(normalize_text("\n".join(kept_lines)))
    if len(text) < 5:
        raise DocumentParseError("HTML 正文清洗后为空")
    return text, title


def _looks_like_pdf_heading(line: str) -> bool:
    """判断上一行是否为纯标题；带正文的条款行仍可与下一行合并。"""

    if len(line) > 40:
        return False
    if (
        PDF_CHAPTER_SECTION_RE.match(line)
        or PDF_ARTICLE_ONLY_RE.match(line)
        or re.match(r"^\s*附件\s*\d*", line)
        or re.match(r"^\s*(?:注|备注)\s*[：:]", line)
        or PDF_SIGNATURE_RE.match(line)
    ):
        return True
    return bool(PDF_NUMBERED_HEADING_RE.match(line))


def _is_standalone_pdf_line(line: str) -> bool:
    """文号行与主送机关称呼行必须独立成行，避免红头文件要素粘连。"""

    stripped = line.strip()
    if not stripped:
        return False
    if PDF_ADDRESSEE_RE.match(stripped):
        return True
    return (
        len(stripped) <= PDF_STANDALONE_MAX_CHARS
        and bool(PDF_DOC_NUMBER_RE.search(stripped))
    )


def _join_reflow_lines(previous: str, current: str) -> str:
    # 英文断词：行末连字符 + 小写字母开头时直接拼接。
    if previous.endswith(("-", "‐")) and current[:1].isascii() and current[:1].islower():
        return f"{previous[:-1]}{current}"
    if (
        previous[-1:].isascii()
        and previous[-1:].isalnum()
        and current[:1].isascii()
        and current[:1].isalnum()
    ):
        return f"{previous} {current}"
    return f"{previous}{current}"


def reflow_pdf_lines(lines: list[str]) -> str:
    """合并 PDF 版面硬换行，同时保留标题、条款、序号、表格与落款的独立性。"""

    merged: list[str] = []
    for raw_line in lines:
        line = raw_line.replace("　", " ").replace("\xa0", " ").replace(" ", " ")
        line = ZERO_WIDTH_RE.sub("", line)
        line = SPACE_RE.sub(" ", line).strip()
        if not line:
            if merged and merged[-1] != "":
                merged.append("")
            continue
        if PAGE_NUMBER_RE.match(line):
            continue
        if merged and merged[-1]:
            previous = merged[-1]
            if (
                not previous.endswith(tuple(PDF_SENTENCE_END))
                and not _looks_like_pdf_heading(previous)
                and not _is_standalone_pdf_line(previous)
                and not _is_standalone_pdf_line(line)
                and not PDF_REFLOW_BOUNDARY_RE.match(line)
            ):
                merged[-1] = _join_reflow_lines(previous, line)
                continue
        merged.append(line)

    while merged and merged[0] == "":
        merged.pop(0)
    while merged and merged[-1] == "":
        merged.pop()
    return MULTI_BLANK_RE.sub("\n\n", "\n".join(merged)).strip()


def reflow_plain_text(text: str) -> str:
    """供存量文本清洗复用的段落重排入口。"""

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    stripped = strip_web_boilerplate(normalized)
    return reflow_pdf_lines(stripped.split("\n"))


def _clean_pdf_page_lines(page_texts: Iterable[str]) -> list[list[str]]:
    pages = [
        [line.strip() for line in page_text.splitlines()]
        for page_text in page_texts
    ]
    non_empty_pages = [[line for line in page if line] for page in pages]
    if not any(non_empty_pages):
        return []

    edge_counts: dict[str, int] = {}
    for lines in non_empty_pages:
        for line in lines[:3] + lines[-3:]:
            # 跨页复写的表头/分隔行不是页眉页脚，不能按重复边线删除。
            if _is_markdown_table_row(line):
                continue
            if len(line) <= 80:
                edge_counts[line] = edge_counts.get(line, 0) + 1
    threshold = max(2, math.ceil(len(non_empty_pages) * 0.6))
    repeated_edges = {line for line, count in edge_counts.items() if count >= threshold}

    cleaned_pages: list[list[str]] = []
    for lines in pages:
        kept: list[str] = []
        for line in lines:
            if line in repeated_edges or PAGE_NUMBER_RE.match(line):
                continue
            if not line:
                if kept and kept[-1] != "":
                    kept.append("")
                continue
            kept.append(line)
        while kept and kept[-1] == "":
            kept.pop()
        if kept:
            cleaned_pages.append(kept)
    return cleaned_pages


def _is_markdown_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|")


def _clean_pdf_pages(page_texts: Iterable[str]) -> str:
    pages = _clean_pdf_page_lines(page_texts)
    lines: list[str] = []
    for page in pages:
        if not page:
            continue
        # 跨页表格不加空行，避免把一个表拆成两个 Markdown 块。
        if (
            lines
            and lines[-1]
            and page[0]
            and not (_is_markdown_table_row(lines[-1]) and _is_markdown_table_row(page[0]))
        ):
            lines.append("")
        lines.extend(page)
    return normalize_text(reflow_pdf_lines(lines))


def _ascii_word_boundary(left: str, right: str) -> bool:
    return left.isascii() and left.isalnum() and right.isascii() and right.isalnum()


def _clean_table_cell(value: object) -> str:
    """去掉单元格硬换行并合并空白，竖排单字也会被拼回完整词语。"""

    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    parts = [part.strip() for part in text.split("\n") if part.strip()]
    merged = ""
    for part in parts:
        if not merged:
            merged = part
        elif TABLE_CELL_LIST_RE.match(part) or _ascii_word_boundary(merged[-1], part[0]):
            merged = f"{merged} {part}"
        else:
            merged = f"{merged}{part}"
    return SPACE_RE.sub(" ", merged).strip().replace("|", "\\|")


def _clean_table_rows(raw_rows: list[list[object]]) -> tuple[list[list[str]], int]:
    rows: list[list[str]] = []
    width = 0
    for raw_row in raw_rows:
        if not raw_row:
            continue
        raw_width = len(raw_row)
        values = [_clean_table_cell(cell) for cell in raw_row]
        while values and not values[-1]:
            values.pop()
        if not any(values):
            continue
        rows.append(values)
        # 按原始网格列数保留尾部空列，跨页续表才能与上一页表头对齐。
        width = max(width, raw_width)
    if not rows:
        return [], 0
    for row in rows:
        row.extend([""] * (width - len(row)))
    return rows, width


def _row_non_empty_count(row: list[str]) -> int:
    return sum(1 for cell in row if cell)


TABLE_HEADER_HINTS = (
    "学院",
    "专业",
    "项目",
    "时间",
    "比例",
    "条件",
    "对象",
    "依据",
    "名额",
    "说明",
    "序号",
    "类别",
    "分值",
    "标准",
    "备注",
    "内容",
    "名称",
    "等级",
    "金额",
    "人数",
    "方向",
    "方式",
    "方法",
    "要求",
    "结果",
)


def _row_matches_header(row: list[str], header: list[str]) -> bool:
    pairs = [
        (left, right)
        for left, right in zip(row, header, strict=False)
        if left and right
    ]
    if not pairs:
        return False
    matches = sum(
        1
        for left, right in pairs
        if left == right or left.startswith(right) or right.startswith(left)
    )
    return matches >= 2


def _looks_like_header_labels(row: list[str]) -> bool:
    hinted = sum(
        1
        for cell in row
        if cell and len(cell) <= 8 and any(hint in cell for hint in TABLE_HEADER_HINTS)
    )
    return hinted >= 2


def _row_looks_like_continuation(
    row: list[str],
    previous_header: list[str] | None,
    top: float,
    page_height: float,
) -> bool:
    """判断页首表格是否只是上一页表格的续页（无表头）。"""

    if previous_header is None or len(row) != len(previous_header):
        return False
    if top > max(120.0, page_height * PDF_TABLE_TOP_RATIO):
        return False
    return not (
        _row_matches_header(row, previous_header) or _looks_like_header_labels(row)
    )


def _forward_fill_table(
    header: list[str],
    data_rows: list[list[str]],
    seed: list[str] | None = None,
) -> list[list[str]]:
    """对纵向合并单元格做前向填充；新分组首列变化时不沿用上一组数据。"""

    filled: list[list[str]] = []
    previous = list(seed) if seed is not None and len(seed) == len(header) else None
    for row in data_rows:
        current = list(row)
        if not any(current) or current == header:
            continue
        if previous is not None:
            new_group = (
                bool(current[0])
                and bool(previous[0])
                and current[0] != previous[0]
                and not re.fullmatch(r"\d{1,4}", current[0])
            )
            if not new_group:
                for index, value in enumerate(current):
                    if not value and previous[index]:
                        current[index] = previous[index]
        filled.append(current)
        previous = current
    return filled


def _looks_like_prose_table(rows: list[list[str]]) -> bool:
    """过滤 pdfplumber 把正文行误识别成网格产生的“伪表格”。"""

    header = rows[0]
    for cell in header:
        if not cell:
            continue
        if len(cell) > 30:
            return True
        if len(cell) > 6 and re.search(r"[，。；：]", cell):
            return True

    punctuation_only = sum(
        1
        for row in rows
        for cell in row
        if cell in {"、", "。", "，", "；", "：", "”", "）"}
    )
    return punctuation_only >= 2


def _is_meaningful_table(rows: list[list[str]]) -> bool:
    if len(rows) < 2:
        return False
    if len(rows[0]) < 2 or _row_non_empty_count(rows[0]) < 2:
        return False
    return any(any(row) for row in rows[1:])


def _table_to_markdown(header: list[str], data_rows: list[list[str]]) -> str:
    width = len(header)
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in data_rows)
    return "\n".join(lines)


def _safe_crop_text(page: object, top: float, bottom: float) -> str:
    try:
        if bottom - top < 1:
            return ""
        cropped = page.crop((0, top, float(page.width), bottom))
        return cropped.extract_text() or ""
    except Exception:
        return ""


def _page_text_with_tables(page: object, tables: list[dict[str, object]]) -> str:
    """按页面纵向坐标交错拼接正文与表格，排除表格 bbox 避免重复抽取。"""

    if not tables:
        try:
            return page.extract_text() or ""
        except Exception:
            return ""

    height = float(page.height)
    parts: list[str] = []
    cursor = 0.0
    for table in tables:
        top = max(0.0, min(float(table["top"]), height))
        bottom = max(top, min(float(table["bottom"]), height))
        if top > cursor + 1:
            text = _safe_crop_text(page, cursor, top)
            if text:
                parts.append(text)
        parts.append(str(table["markdown"]))
        cursor = max(cursor, bottom)
    if height - cursor >= 1:
        text = _safe_crop_text(page, cursor, height)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _extract_pdf_with_pdfplumber(data: bytes) -> str:
    try:
        import pdfplumber
    except ImportError as exc:
        raise RuntimeError("pdfplumber 未安装") from exc

    page_texts: list[str] = []
    previous_table_header: list[str] | None = None
    previous_last_row: list[str] | None = None

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            try:
                raw_tables = page.find_tables()
            except Exception:
                raw_tables = []

            records: list[dict[str, object]] = []
            for table in raw_tables:
                try:
                    rows, width = _clean_table_rows(table.extract())
                except Exception:
                    continue
                if not rows or width < 2:
                    continue
                records.append(
                    {
                        "top": float(table.bbox[1]),
                        "bottom": float(table.bbox[3]),
                        "rows": rows,
                    }
                )
            records.sort(key=lambda item: float(item["top"]))

            accepted: list[dict[str, object]] = []
            page_height = float(page.height)
            for index, record in enumerate(records):
                rows = record["rows"]
                inherited = False
                top = float(record["top"])
                # 页首仅 1 行数据的网格通常是跨页续表：列数一致时直接沿用上一页表头。
                single_row_continuation = (
                    index == 0
                    and len(rows) == 1
                    and previous_table_header is not None
                    and len(rows[0]) == len(previous_table_header)
                    and top <= max(120.0, page_height * PDF_TABLE_TOP_RATIO)
                    and not _row_matches_header(rows[0], previous_table_header)
                )
                if index == 0 and previous_table_header is not None and (
                    single_row_continuation
                    or _row_looks_like_continuation(
                        rows[0],
                        previous_table_header,
                        top,
                        page_height,
                    )
                ):
                    rows = [list(previous_table_header), *rows]
                    inherited = True
                if _looks_like_prose_table(rows) or not _is_meaningful_table(rows):
                    continue
                header = rows[0]
                filled = _forward_fill_table(
                    header,
                    rows[1:],
                    seed=previous_last_row if inherited else None,
                )
                if not filled:
                    continue
                accepted.append(
                    {
                        **record,
                        "header": header,
                        "last_row": filled[-1],
                        "markdown": _table_to_markdown(header, filled),
                    }
                )

            page_texts.append(_page_text_with_tables(page, accepted))
            if accepted:
                last = accepted[-1]
                previous_table_header = list(last["header"])
                previous_last_row = list(last["last_row"])

    return _clean_pdf_pages(page_texts)


def _extract_pdf_with_pypdf(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:  # 加密 PDF 无法在无口令场景下读取
                raise DocumentParseError("PDF 已加密，无法提取正文") from exc
        page_texts = [page.extract_text() or "" for page in reader.pages]
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("PDF 解析失败，文件可能已损坏") from exc
    return _clean_pdf_pages(page_texts)


def _parse_pdf(data: bytes) -> tuple[str, str | None]:
    text = ""
    try:
        text = _extract_pdf_with_pdfplumber(data)
    except Exception as exc:
        logger.warning("pdfplumber 解析 PDF 失败，降级到 pypdf：%s", exc)

    if not text.strip():
        text = _extract_pdf_with_pypdf(data)

    text = normalize_text(text)
    if not text:
        raise DocumentParseError("PDF 未提取到文字，可能为扫描件或损坏文件")
    return text, _guess_title(text)


def _parse_docx(data: bytes) -> tuple[str, str | None]:
    try:
        document = DocxDocument(io.BytesIO(data))
        blocks: list[str] = []
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                blocks.append(block.text)
            elif isinstance(block, Table):
                raw_rows = [
                    [cell.text for cell in row.cells] for row in block.rows
                ]
                blocks.extend(_markdown_table_lines(raw_rows))
    except Exception as exc:
        raise DocumentParseError("DOCX 解析失败，文件可能已损坏") from exc

    text = normalize_text("\n".join(blocks))
    if not text:
        raise DocumentParseError("DOCX 未提取到正文")
    return text, _guess_title(text)


def _parse_txt(data: bytes) -> tuple[str, str | None]:
    decoded, warning = _decode_text(data)
    text = normalize_text(decoded)
    if not text:
        raise DocumentParseError("TXT 文件为空")
    if warning:
        logger.warning(warning)
    return text, _guess_title(text)


def _guess_title(text: str) -> str | None:
    for line in text.splitlines()[:10]:
        candidate = line.strip()
        if not (4 <= len(candidate) <= 120):
            continue
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+[章节条]", candidate):
            continue
        if re.search(r"[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*\d+\s*号", candidate):
            continue
        if re.fullmatch(r"\d{4}年\d{1,2}月\d{1,2}日", candidate):
            continue
        return candidate
    return None


def parse_document(
    data: bytes,
    *,
    filename: str | None = None,
    content_type: str | None = None,
    source_url: str | None = None,
) -> ParsedDocument:
    """解析原始内容；所有可预期失败均转为 parse_error，交由入库层置为待核验。"""

    file_type = detect_file_type(filename, content_type, data)
    try:
        validate_magic(data, file_type)
        if file_type == "html":
            text, title = _html_to_text(data)
        elif file_type == "pdf":
            text, title = _parse_pdf(data)
        elif file_type == "docx":
            text, title = _parse_docx(data)
        elif file_type == "txt":
            text, title = _parse_txt(data)
        else:
            raise DocumentParseError(f"不支持的文件类型：{file_type}")
        return ParsedDocument(
            text=text,
            title=title,
            file_type=file_type,
            content_hash=sha256_text(text),
        )
    except DocumentParseError as exc:
        return ParsedDocument(
            file_type=file_type,
            content_hash=sha256_bytes(data),
            parse_error=str(exc),
        )
    except Exception as exc:
        logger.exception("解析 %s 时发生未预期异常", source_url or filename or "未知来源")
        return ParsedDocument(
            file_type=file_type,
            content_hash=sha256_bytes(data),
            parse_error=f"文件解析失败：{type(exc).__name__}",
        )


def parse_file(
    path: Path,
    *,
    content_type: str | None = None,
    source_url: str | None = None,
) -> ParsedDocument:
    """从本地原始文件解析正文；文件不存在时返回可入库的解析错误。"""

    try:
        data = path.read_bytes()
    except OSError as exc:
        return ParsedDocument(parse_error=f"原始文件读取失败：{exc.strerror or exc}")
    return parse_document(
        data,
        filename=path.name,
        content_type=content_type,
        source_url=source_url,
    )
