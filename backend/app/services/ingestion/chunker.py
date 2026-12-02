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
SENTENCE_BOUNDARY = set("。！？；!?;\n")


@dataclass(slots=True)
class _ArticleBlock:
    clause_number: str
    section_title: str | None
    body_lines: list[str]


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


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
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
        content = f"{current.clause_number} {body}".strip()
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


def _chunk_by_numbering(lines: list[str], metadata: dict[str, Any]) -> list[PolicyChunkData]:
    entries: list[dict[str, Any]] = []
    parents: dict[int, str] = {}
    current: dict[str, Any] | None = None
    preamble_lines: list[str] = []

    def flush_current() -> None:
        nonlocal current
        if current is not None:
            entries.append(current)
            current = None

    saw_heading = False
    for line in lines:
        detected = _fallback_heading(line)
        if detected is None:
            if current is not None:
                current["lines"].append(line)
            elif not saw_heading:
                preamble_lines.append(line)
            continue

        flush_current()
        saw_heading = True
        level, marker, title = detected
        for deeper in [depth for depth in parents if depth > level]:
            parents.pop(deeper, None)
        parent_path = [parents[depth] for depth in sorted(parents)]
        section_title = " / ".join([*parent_path, title]).strip(" /")
        parents[level] = title
        current = {
            "level": level,
            "marker": marker,
            "title": title,
            "section_title": section_title or None,
            "lines": [line],
        }

    flush_current()
    if not saw_heading:
        return []

    preamble = normalize_text("\n".join(preamble_lines))
    if preamble:
        if len(preamble) <= MAX_PREAMBLE_ATTACH_CHARS:
            entries[0]["lines"][0:0] = preamble.splitlines()
        else:
            entries.insert(
                0,
                {
                    "level": 0,
                    "marker": PREAMBLE_CLAUSE,
                    "title": PREAMBLE_CLAUSE,
                    "section_title": None,
                    "lines": preamble.splitlines(),
                },
            )

    chunks: list[PolicyChunkData] = []
    for entry in entries:
        content = normalize_text("\n".join(entry["lines"]))
        chunks.extend(
            _expand_long_clause(
                entry["marker"],
                entry["section_title"],
                content,
                metadata,
            )
        )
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
        chunks = _chunk_by_numbering(lines, metadata)
        if not chunks:
            chunks = _chunk_by_paragraphs(normalized, metadata)

    for index, chunk in enumerate(chunks):
        chunk.chunk_index = index
    return chunks
