"""高校规章“章—节—条”语义切分与长条款句级重叠切分。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from app.services.ingestion.parser import normalize_text
from app.services.ingestion.types import PolicyChunkData

MAX_CHUNK_CHARS = 800
OVERLAP_CHARS = 120
MAX_PREAMBLE_ATTACH_CHARS = 200
PREAMBLE_CLAUSE = "前言"
CN_NUMBER = r"[一二三四五六七八九十百零〇\d]+"
CHAPTER_RE = re.compile(rf"^\s*(?P<label>第\s*{CN_NUMBER}\s*章)\s*[、.．]?\s*(?P<title>.*)$")
SECTION_RE = re.compile(rf"^\s*(?P<label>第\s*{CN_NUMBER}\s*节)\s*[、.．]?\s*(?P<title>.*)$")
ARTICLE_RE = re.compile(rf"^\s*(?P<label>第\s*{CN_NUMBER}\s*条)\s*(?P<body>.*)$")
LEVEL_ONE_RE = re.compile(r"^\s*(?P<marker>[一二三四五六七八九十百]+)\s*[、.．]\s*(?P<title>.*)$")
LEVEL_TWO_RE = re.compile(r"^\s*[（(](?P<marker>[一二三四五六七八九十百]+)[）)]\s*(?P<title>.*)$")
LEVEL_THREE_RE = re.compile(
    r"^\s*(?P<marker>\d{1,2})\s*(?:[、.．)）]|[.．])\s*(?P<title>.*)$"
)
PAGE_BREAK_RE = re.compile(r"\f")
ATTACHMENT_RE = re.compile(r"^\s*附件\s*\d*[：:.．、]?\s*.*$")
NOTE_RE = re.compile(r"^\s*(?:注|备注)\s*[：:]")
TABLE_LINE_RE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
SENTENCE_BOUNDARY = set("。！？；!?;\n")


@dataclass(slots=True)
class _ArticleBlock:
    clause_number: str
    section_title: str | None
    body_lines: list[str]
    # 附件标题已写入正文时不再重复前置编号。
    prepend_label: bool = True


def estimate_token_count(text: str) -> int:
    """轻量估算 Token 数：中文按字、英文按词，不依赖外部 tokenizer。"""

    han_count = len(re.findall(r"[一-鿿]", text))
    word_count = len(re.findall(r"[A-Za-z0-9]+", text))
    punctuation_count = len(re.findall(r"[^一-鿿A-Za-z0-9\s]", text))
    return max(1, math.ceil(han_count + word_count * 1.4 + punctuation_count * 0.25))


def _normalize_label(label: str) -> str:
    return re.sub(r"\s+", "", label)


def _section_context(chapter: str | None, section: str | None) -> str | None:
    parts = [part for part in (chapter, section) if part]
    if not parts:
        return None
    return " / ".join(parts)[:255]


def _split_markdown_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", stripped)]


def _is_table_separator(line: str) -> bool:
    cells = _split_markdown_row(line)
    return bool(cells) and all(TABLE_SEPARATOR_CELL_RE.match(cell) for cell in cells)


def _iter_text_blocks(text: str) -> list[tuple[str, list[str]]]:
    """把文本拆为 Markdown 表格块与普通正文块，保持原始顺序。"""

    lines = text.splitlines()
    blocks: list[tuple[str, list[str]]] = []
    index = 0
    while index < len(lines):
        if TABLE_LINE_RE.match(lines[index]):
            end = index + 1
            while end < len(lines) and TABLE_LINE_RE.match(lines[end]):
                end += 1
            block = lines[index:end]
            if len(block) >= 2 and _is_table_separator(block[1]):
                blocks.append(("table", block))
            else:
                blocks.append(("text", block))
            index = end
            continue
        end = index + 1
        while end < len(lines) and not TABLE_LINE_RE.match(lines[end]):
            end += 1
        blocks.append(("text", lines[index:end]))
        index = end
    return blocks


def _split_prose_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """按句末标点寻找窗口边界，相邻窗口保留约 120 字重叠。"""

    normalized = text.strip()
    if len(normalized) <= max_chars:
        return [normalized] if normalized else []

    pieces: list[str] = []
    start = 0
    length = len(normalized)
    while start < length:
        hard_end = min(start + max_chars, length)
        end = hard_end
        if hard_end < length:
            search_from = start + max_chars // 2
            for cursor in range(hard_end - 1, search_from - 1, -1):
                if normalized[cursor] in SENTENCE_BOUNDARY:
                    end = cursor + 1
                    break

        piece = normalized[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= length:
            break

        next_start = max(start + 1, end - OVERLAP_CHARS)
        for cursor in range(next_start, end):
            if normalized[cursor - 1] in SENTENCE_BOUNDARY:
                next_start = cursor
                break
        start = next_start

    return pieces


def _split_table_block(
    lines: list[str],
    max_chars: int = MAX_CHUNK_CHARS,
    prefix: str = "",
) -> list[str]:
    """按完整数据行切分长表格，每个续片复写表头且不做半句重叠。"""

    header = "\n".join(lines[:2])
    first_header = f"{prefix}\n{header}" if prefix else header
    rows = lines[2:]
    # 标题与表头过长时单独成片，避免首个表格切片超过上限。
    if prefix and rows and len(first_header) + len(rows[0]) + 1 > max_chars:
        return [prefix, *_split_table_block(lines, max_chars)]

    pieces: list[str] = []
    current = [first_header]
    current_length = len(first_header)
    for row in rows:
        addition = len(row) + 1
        if len(current) > 1 and current_length + addition > max_chars:
            pieces.append("\n".join(current))
            current = [header]
            current_length = len(header)
        current.append(row)
        current_length += addition
    if len(current) > 1 or not pieces:
        pieces.append("\n".join(current))
    return pieces


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """正文按句重叠切分；表格按行切分并复写表头。"""

    normalized = text.strip()
    if len(normalized) <= max_chars:
        return [normalized] if normalized else []

    pieces: list[str] = []
    pending_prefix = ""
    for kind, block_lines in _iter_text_blocks(normalized):
        if kind == "table":
            table_pieces = _split_table_block(block_lines, max_chars, pending_prefix)
            pending_prefix = ""
            pieces.extend(table_pieces)
            continue

        prose = "\n".join(block_lines).strip()
        if not prose:
            continue
        prose_pieces = _split_prose_text(prose, max_chars)
        # 紧邻表格的短标题/引导句并入首个表格切片，避免产生孤立碎片。
        if len(prose_pieces) == 1 and len(prose_pieces[0]) <= 160:
            if pending_prefix:
                pieces.append(pending_prefix)
            pending_prefix = prose_pieces[0]
        else:
            if pending_prefix:
                pieces.append(pending_prefix)
                pending_prefix = ""
            pieces.extend(prose_pieces)
    if pending_prefix:
        pieces.append(pending_prefix)
    return [piece for piece in pieces if piece]


def _make_chunk(
    *,
    clause_number: str | None,
    section_title: str | None,
    content: str,
    metadata: dict[str, Any],
) -> PolicyChunkData | None:
    content = content.strip()
    if not content:
        return None
    return PolicyChunkData(
        clause_number=clause_number[:50] if clause_number else None,
        section_title=section_title[:255] if section_title else None,
        content=content,
        token_count=estimate_token_count(content),
        chunk_index=-1,
        metadata_json=dict(metadata),
    )


def _expand_long_clause(
    clause_number: str | None,
    section_title: str | None,
    content: str,
    metadata: dict[str, Any],
) -> list[PolicyChunkData]:
    chunks: list[PolicyChunkData] = []
    for piece in _split_long_text(content):
        chunk = _make_chunk(
            clause_number=clause_number,
            section_title=section_title,
            content=piece,
            metadata=metadata,
        )
        if chunk:
            chunks.append(chunk)
    return chunks


def _chunk_by_articles(lines: list[str], metadata: dict[str, Any]) -> list[PolicyChunkData]:
    chapters: list[str] = []
    sections: list[str] = []
    current: _ArticleBlock | None = None
    chunks: list[PolicyChunkData] = []
    preamble_lines: list[str] = []
    seen_article = False

    def flush_current() -> None:
        nonlocal current
        if current is None:
            return
        body = normalize_text("\n".join(current.body_lines))
        if current.prepend_label:
            separator = "\n" if body.startswith("|") else " "
            content = f"{current.clause_number}{separator}{body}".strip()
        else:
            content = body.strip()
        chunks.extend(
            _expand_long_clause(
                current.clause_number,
                current.section_title,
                content,
                metadata,
            )
        )
        current = None

    def take_preamble() -> list[str]:
        """首个条款前的前言：短文本附着首条，较长文本独立成“前言”切片。"""

        nonlocal preamble_lines
        text = normalize_text("\n".join(preamble_lines))
        preamble_lines = []
        if not text:
            return []
        if len(text) <= MAX_PREAMBLE_ATTACH_CHARS:
            return [text]
        chunks.extend(_expand_long_clause(PREAMBLE_CLAUSE, None, text, metadata))
        return []

    for line in lines:
        attachment_match = ATTACHMENT_RE.match(line)
        if attachment_match:
            flush_current()
            attachment_title = normalize_text(line)
            current = _ArticleBlock(
                clause_number=attachment_title,
                section_title=attachment_title[:255],
                body_lines=[attachment_title],
                prepend_label=False,
            )
            continue

        chapter_match = CHAPTER_RE.match(line)
        if chapter_match:
            flush_current()
            label = _normalize_label(chapter_match.group("label"))
            title = chapter_match.group("title").strip()
            chapters[:] = [f"{label} {title}".strip()]
            sections.clear()
            continue

        section_match = SECTION_RE.match(line)
        if section_match:
            flush_current()
            label = _normalize_label(section_match.group("label"))
            title = section_match.group("title").strip()
            sections[:] = [f"{label} {title}".strip()]
            continue

        article_match = ARTICLE_RE.match(line)
        if article_match:
            flush_current()
            clause_number = _normalize_label(article_match.group("label"))
            body_lines = [article_match.group("body").strip()]
            if not seen_article:
                seen_article = True
                body_lines = [*take_preamble(), *body_lines]
            current = _ArticleBlock(
                clause_number=clause_number,
                section_title=_section_context(
                    chapters[-1] if chapters else None,
                    sections[-1] if sections else None,
                ),
                body_lines=body_lines,
            )
            continue

        if current is not None:
            current.body_lines.append(line)
        elif not seen_article:
            preamble_lines.append(line)

    flush_current()
    return chunks


def _fallback_heading(line: str) -> tuple[int, str, str] | None:
    match = LEVEL_ONE_RE.match(line)
    if match:
        return 1, match.group("marker"), match.group("title").strip()
    match = LEVEL_TWO_RE.match(line)
    if match:
        return 2, f"（{match.group('marker')}）", match.group("title").strip()
    match = LEVEL_THREE_RE.match(line)
    if match:
        return 3, match.group("marker"), match.group("title").strip()
    return None


MAX_SECTION_TITLE_CHARS = 20
HEADING_SENTENCE_PUNCTUATION = frozenset("。；！？;!?.：:")
HEADING_TRAILING_PUNCTUATION = frozenset("，,")
# 常见条文句式：以连接词/主语开头，或包含情态动词与“适用于/包括”等谓语。
SENTENCE_LIKE_HEADING_RE = re.compile(
    r"^(?:为|本|凡|各|根据|依据|按照|符合)"
    r"|(?:应当|必须|适用于|包括|采用|不得|可以|可向|须)"
)


def _is_structural_heading(level: int, title: str) -> bool:
    """仅“一、”“（一）”的短标题算结构标题，避免长句正文污染 section_title。"""

    if level not in (1, 2):
        return False
    normalized = title.strip()
    if not normalized or len(normalized) > MAX_SECTION_TITLE_CHARS:
        return False
    if normalized[-1] in HEADING_TRAILING_PUNCTUATION:
        return False
    if any(char in HEADING_SENTENCE_PUNCTUATION for char in normalized):
        return False
    return not SENTENCE_LIKE_HEADING_RE.search(normalized)


def _has_structural_heading(lines: list[str]) -> bool:
    for line in lines:
        heading = _fallback_heading(line)
        if heading is not None and _is_structural_heading(heading[0], heading[2]):
            return True
    return False


def _expand_numbered_entry(
    entry: dict[str, Any],
    metadata: dict[str, Any],
) -> list[PolicyChunkData]:
    """结构条款下的“1./2./3.”合并成条；超长时优先在编号边界处拆片。"""

    lines: list[str] = entry["lines"]
    item_starts: list[int] = entry["item_starts"]
    content = normalize_text("\n".join(lines))
    if not item_starts or len(content) <= MAX_CHUNK_CHARS:
        return _expand_long_clause(entry["marker"], entry["section_title"], content, metadata)

    # 首段为标题与引导句，后续每段以一行“1./2./3.”开头。
    segments: list[list[str]] = [lines[: item_starts[0]]]
    for index, start in enumerate(item_starts):
        end = item_starts[index + 1] if index + 1 < len(item_starts) else len(lines)
        segments.append(lines[start:end])

    groups: list[list[str]] = []
    current_lines = list(segments[0])
    packed_items = 0
    for segment in segments[1:]:
        candidate = normalize_text("\n".join([*current_lines, *segment]))
        # 首个编号条款始终与标题/引导句同片；单个编号自身超长时交给句级重叠拆分。
        if packed_items and len(candidate) > MAX_CHUNK_CHARS:
            groups.append(current_lines)
            current_lines = list(segment)
        else:
            current_lines.extend(segment)
        packed_items += 1
    groups.append(current_lines)

    chunks: list[PolicyChunkData] = []
    for group in groups:
        chunks.extend(
            _expand_long_clause(
                entry["marker"],
                entry["section_title"],
                normalize_text("\n".join(group)),
                metadata,
            )
        )
    return chunks


def _chunk_by_numbering(lines: list[str], metadata: dict[str, Any]) -> list[PolicyChunkData]:
    # 文档存在“一、/（一）”时，“1./2./3.”并入当前条款；否则才按编号独立切分。
    has_structural_parent = _has_structural_heading(lines)
    entries: list[dict[str, Any]] = []
    parents: dict[int, str] = {}
    current: dict[str, Any] | None = None
    preamble_lines: list[str] = []

    def entry_has_body() -> bool:
        # 首行是标题本身，其后任一非空行都算实质正文。
        return current is not None and any(raw.strip() for raw in current["lines"][1:])

    def flush_current() -> None:
        nonlocal current
        if current is None:
            return
        # 纯标题（如“二、评选类别”）只作为后续条目的 section_title，不单独成片。
        if current["structural"] and not entry_has_body():
            current = None
            return
        entries.append(current)
        current = None

    def append_content(raw_line: str) -> None:
        if current is not None:
            current["lines"].append(raw_line)
        elif not saw_heading:
            preamble_lines.append(raw_line)

    saw_heading = False
    note_mode = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            append_content(line)
            continue

        if NOTE_RE.match(stripped):
            note_mode = True
            append_content(line)
            continue

        if ATTACHMENT_RE.match(stripped):
            flush_current()
            saw_heading = True
            note_mode = False
            parents.clear()
            title = normalize_text(stripped)
            current = {
                "structural": False,
                "marker": title,
                "title": title,
                "section_title": title,
                "lines": [stripped],
                "item_starts": [],
            }
            continue

        detected = _fallback_heading(line)
        if detected is not None and note_mode:
            if detected[0] >= 3:
                # 注记中的“1. / 2.”是脚注序号，不是新章节边界。
                detected = None
            else:
                note_mode = False

        if detected is None:
            append_content(line)
            continue

        level, marker, title = detected
        is_structural = _is_structural_heading(level, title)

        if level == 1 and not is_structural:
            # “一、<完整条文>”是条文序号而非小节标题：仅保留“一”作为 clause_number，
            # 不写入 section_title，也避免后续条文被并入上一条。
            flush_current()
            saw_heading = True
            parents.clear()
            current = {
                "structural": False,
                "clause_level": 1,
                "marker": marker,
                "title": title,
                "section_title": None,
                "lines": [line],
                "item_starts": [],
            }
            continue

        if not has_structural_parent:
            if level != 3:
                # 没有“一、/（一）”的文档里，长句化的上级编号按正文处理。
                append_content(line)
                continue
            if current is not None and current.get("clause_level") == 1:
                # “一、<条文>”内部的“1./2./3.”属于该条文正文，不作为独立条款。
                current["item_starts"].append(len(current["lines"]))
                current["lines"].append(line)
                continue
            # 纯“1./2./3.”文档：按编号切分，section_title 不重复正文。
            flush_current()
            saw_heading = True
            current = {
                "structural": False,
                "marker": marker,
                "title": title,
                "section_title": None,
                "lines": [line],
                "item_starts": [],
            }
            continue

        if level == 3 or not is_structural:
            # 存在“一、/（一）”时，1./2./3. 是当前条款的内容行，不进入 section_title。
            if current is not None:
                # 长句化的“（一）”与“1./2.”都可作为超长拆片边界，避免条目被拦腰截断。
                if level in (2, 3) and current["structural"]:
                    current["item_starts"].append(len(current["lines"]))
                current["lines"].append(line)
            elif not saw_heading:
                preamble_lines.append(line)
            else:
                # 结构标题之间多出的正文行，兜底为独立片段避免丢失。
                current = {
                    "structural": False,
                    "marker": "",
                    "title": "",
                    "section_title": None,
                    "lines": [line],
                    "item_starts": [],
                }
            continue

        flush_current()
        saw_heading = True
        # 同级标题必须出栈，否则“一、基本条件”会残留并拼进“二、评选类别”。
        for depth in [depth for depth in parents if depth >= level]:
            parents.pop(depth, None)
        parents[level] = title
        section_title = " / ".join(parents[depth] for depth in sorted(parents))
        current = {
            "structural": True,
            "marker": marker,
            "title": title,
            "section_title": section_title or None,
            "lines": [line],
            "item_starts": [],
        }

    flush_current()
    if not saw_heading:
        return []

    preamble = normalize_text("\n".join(preamble_lines))
    if preamble:
        if entries and len(preamble) <= MAX_PREAMBLE_ATTACH_CHARS:
            entry = entries[0]
            preamble_rows = preamble.splitlines()
            shift = len(preamble_rows)
            # 前插后同步平移编号边界，保证拆片仍落在“1./2./3.”行首。
            entry["item_starts"] = [start + shift for start in entry["item_starts"]]
            entry["lines"][0:0] = preamble_rows
        else:
            entries.insert(
                0,
                {
                    "structural": False,
                    "marker": PREAMBLE_CLAUSE,
                    "title": PREAMBLE_CLAUSE,
                    "section_title": None,
                    "lines": preamble.splitlines(),
                    "item_starts": [],
                },
            )

    chunks: list[PolicyChunkData] = []
    for entry in entries:
        chunks.extend(_expand_numbered_entry(entry, metadata))
    return chunks


def _is_table_dominant(lines: list[str]) -> bool:
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return False
    table_count = sum(1 for line in non_empty if TABLE_LINE_RE.match(line))
    return table_count >= 4 and table_count >= len(non_empty) * 0.4


def _looks_like_block_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 80:
        return False
    return bool(
        ATTACHMENT_RE.match(stripped)
        or CHAPTER_RE.match(stripped)
        or SECTION_RE.match(stripped)
        or ARTICLE_RE.match(stripped)
        or LEVEL_ONE_RE.match(stripped)
        or LEVEL_TWO_RE.match(stripped)
    )


def _chunk_by_blocks(lines: list[str], metadata: dict[str, Any]) -> list[PolicyChunkData]:
    """无条款且以表格为主时，按“标题 + 表格块”自然切分。"""

    chunks: list[PolicyChunkData] = []
    prose: list[str] = []
    current_section: str | None = None

    def flush_prose() -> None:
        nonlocal prose
        text = normalize_text("\n".join(prose))
        prose = []
        if text:
            chunks.extend(_expand_long_clause(current_section, current_section, text, metadata))

    index = 0
    while index < len(lines):
        line = lines[index]
        if TABLE_LINE_RE.match(line):
            end = index + 1
            while end < len(lines) and TABLE_LINE_RE.match(lines[end]):
                end += 1
            block = lines[index:end]
            if len(block) >= 2 and _is_table_separator(block[1]):
                heading: str | None = None
                if prose:
                    last = len(prose) - 1
                    while last >= 0 and not prose[last].strip():
                        last -= 1
                    if last >= 0 and _looks_like_block_heading(prose[last]):
                        heading = prose[last].strip()
                        prose = prose[:last] + prose[last + 1 :]
                flush_prose()
                if heading:
                    current_section = heading
                content_lines = ([heading] if heading else []) + block
                chunks.extend(
                    _expand_long_clause(
                        heading,
                        heading or current_section,
                        "\n".join(content_lines),
                        metadata,
                    )
                )
            else:
                prose.extend(block)
            index = end
            continue

        if not line.strip():
            if prose and prose[-1] != "":
                prose.append("")
            index += 1
            continue

        stripped = line.strip()
        if _looks_like_block_heading(stripped):
            if any(item.strip() for item in prose) and (
                ATTACHMENT_RE.match(stripped)
                or CHAPTER_RE.match(stripped)
                or LEVEL_ONE_RE.match(stripped)
            ):
                flush_prose()
            current_section = stripped
        prose.append(stripped)
        index += 1

    flush_prose()
    return chunks


def _chunk_by_paragraphs(text: str, metadata: dict[str, Any]) -> list[PolicyChunkData]:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    if not blocks:
        blocks = [text.strip()] if text.strip() else []

    chunks: list[PolicyChunkData] = []
    buffer = ""
    for block in blocks:
        candidate = f"{buffer}\n\n{block}".strip() if buffer else block
        if len(candidate) <= MAX_CHUNK_CHARS:
            buffer = candidate
            continue
        if buffer:
            chunks.extend(_expand_long_clause(None, None, buffer, metadata))
        buffer = block
    if buffer:
        chunks.extend(_expand_long_clause(None, None, buffer, metadata))
    return chunks


def chunk_document(
    text: str,
    *,
    doc_number: str | None = None,
    source_portal: str | None = None,
    status: str | None = None,
    applicable_grades: list[str] | None = None,
    source_url: str | None = None,
) -> list[PolicyChunkData]:
    """按章—节—条优先切分，缺省时回退到中文层级或自然段。"""

    normalized = normalize_text(PAGE_BREAK_RE.sub("\n", text))
    if not normalized:
        return []

    metadata: dict[str, Any] = {
        "doc_number": doc_number,
        "source_portal": source_portal,
        "status": status,
        "applicable_grades": list(applicable_grades or []),
        "source_url": source_url,
    }
    lines = normalized.splitlines()
    if any(ARTICLE_RE.match(line) for line in lines):
        chunks = _chunk_by_articles(lines, metadata)
    else:
        chunks: list[PolicyChunkData] = []
        if _is_table_dominant(lines):
            chunks = _chunk_by_blocks(lines, metadata)
        if not chunks:
            chunks = _chunk_by_numbering(lines, metadata)
        if not chunks:
            chunks = _chunk_by_blocks(lines, metadata)
        if not chunks:
            chunks = _chunk_by_paragraphs(normalized, metadata)

    for index, chunk in enumerate(chunks):
        chunk.chunk_index = index
    return chunks
