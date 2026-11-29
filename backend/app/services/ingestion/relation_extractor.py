"""从附则中抽取废止、修订与替代关系。"""

from __future__ import annotations

import re

from app.services.ingestion.metadata_extractor import (
    DOC_NUMBER_RE,
    normalize_doc_number,
    normalize_title,
)
from app.services.ingestion.parser import normalize_text
from app.services.ingestion.types import RelationCandidate, RelationType

SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；\n])")
TITLE_RE = re.compile(r"《(?P<title>[^》]{2,200})》")
RELATION_KEYWORDS = ("废止", "修订", "修改", "替代", "取代", "停止执行", "不再执行")
REFERENCE_PREFIX_RE = re.compile(r"(根据|依据|按照|参照|印发|转发)\s*$")


def _relation_type(sentence: str) -> RelationType | None:
    if "废止" in sentence or "停止执行" in sentence or "不再执行" in sentence:
        return "repeals"
    if "修订" in sentence or "修改" in sentence:
        return "amends"
    if "替代" in sentence or "取代" in sentence:
        return "supersedes"
    return None


def _sentences(text: str) -> list[str]:
    normalized = normalize_text(text)
    # PDF/网页中的软换行可能把文号拆开，段落内的单换行先合并；空行仍保留为边界。
    normalized = re.sub(r"(?<!\n)\n(?!\n)", "", normalized)
    return [part.strip() for part in SENTENCE_SPLIT_RE.split(normalized) if part.strip()]


def _nearby_doc_number(sentence: str, start: int, end: int) -> str | None:
    window = sentence[end : min(len(sentence), end + 100)]
    match = DOC_NUMBER_RE.search(window)
    if not match:
        before_window = sentence[max(0, start - 80) : start]
        match = DOC_NUMBER_RE.search(before_window)
    if not match:
        return None
    return normalize_doc_number(match.group("number"))


def _is_reference_title(sentence: str, title_start: int) -> bool:
    prefix = sentence[max(0, title_start - 16) : title_start]
    return bool(REFERENCE_PREFIX_RE.search(prefix))


def extract_relations(text: str) -> list[RelationCandidate]:
    """识别显式版本关系；仅输出能追溯到明确废止/修订语句的候选。"""

    candidates: list[RelationCandidate] = []
    seen: set[tuple[str | None, str | None, str]] = set()

    for sentence in _sentences(text):
        if not any(keyword in sentence for keyword in RELATION_KEYWORDS):
            continue
        relation_type = _relation_type(sentence)
        if relation_type is None:
            continue

        emitted_for_sentence = False
        for title_match in TITLE_RE.finditer(sentence):
            title = title_match.group("title").strip()
            if _is_reference_title(sentence, title_match.start()):
                continue
            old_doc_number = _nearby_doc_number(sentence, title_match.start(), title_match.end())
            key = (
                normalize_title(title) if title else None,
                old_doc_number,
                relation_type,
            )
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                RelationCandidate(
                    old_title=title or None,
                    old_doc_number=old_doc_number,
                    relation_type=relation_type,
                    evidence_clause=sentence[:500],
                )
            )
            emitted_for_sentence = True

        # 兼容只写文号、不写书名的废止条款。仅接受明确“原……”或“废止”语境，
        # 避免把“根据《…》（…号）”的制定依据误识别为版本关系。
        if not emitted_for_sentence and relation_type == "repeals":
            for number_match in DOC_NUMBER_RE.finditer(sentence):
                prefix = sentence[max(0, number_match.start() - 30) : number_match.start()]
                suffix = sentence[number_match.end() : number_match.end() + 30]
                if REFERENCE_PREFIX_RE.search(prefix) or re.search(
                    r"(根据|依据|按照|参照|印发|转发|的通知)", prefix
                ):
                    continue
                if not re.search(r"(原|同时废止|停止执行|不再执行)", prefix + suffix):
                    continue
                old_doc_number = normalize_doc_number(number_match.group("number"))
                key = (None, old_doc_number, relation_type)
                if key in seen:
                    continue
                seen.add(key)
                candidates.append(
                    RelationCandidate(
                        old_title=None,
                        old_doc_number=old_doc_number,
                        relation_type=relation_type,
                        evidence_clause=sentence[:500],
                    )
                )

    return candidates
