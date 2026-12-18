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
CLAUSE_RE = re.compile(r"[^，,；;。！？\n]+")
TITLE_RE = re.compile(r"《(?P<title>[^》]{2,200})》")
RELATION_KEYWORDS = ("废止", "修订", "修改", "替代", "取代", "停止执行", "不再执行")
REFERENCE_PREFIX_RE = re.compile(r"(根据|依据|按照|参照|印发|转发)\s*$")
PAREN_OPEN_RE = re.compile(r"^\s*[（(]\s*")
PAREN_CLOSE_RE = re.compile(r"^\s*[）)]")


def _relation_type(sentence: str) -> RelationType | None:
    # 先剥离书名号内的制度名称，避免“课程替代”等标题关键词被误当成版本关系动作。
    action_text = TITLE_RE.sub("", sentence)
    if "废止" in action_text or "停止执行" in action_text or "不再执行" in action_text:
        return "repeals"
    if "修订" in action_text or "修改" in action_text:
        return "amends"
    if "替代" in action_text or "取代" in action_text:
        return "supersedes"
    return None


def _sentences(text: str) -> list[str]:
    normalized = normalize_text(text)
    # PDF/网页中的软换行可能把文号拆开，段落内的单换行先合并；空行仍保留为边界。
    normalized = re.sub(r"(?<!\n)\n(?!\n)", "", normalized)
    return [part.strip() for part in SENTENCE_SPLIT_RE.split(normalized) if part.strip()]


def _nearby_doc_number(sentence: str, start: int, end: int) -> str | None:
    """仅匹配书名号后紧邻括号内的文号，避免同句多个书名号错绑。"""

    suffix = sentence[end:]
    opening = PAREN_OPEN_RE.match(suffix)
    if not opening:
        return None
    inner = suffix[opening.end() :]
    match = DOC_NUMBER_RE.match(inner)
    if not match:
        return None
    if not PAREN_CLOSE_RE.match(inner[match.end() :]):
        return None
    return normalize_doc_number(match.group("number"))


def _is_reference_title(sentence: str, title_start: int) -> bool:
    prefix = sentence[max(0, title_start - 16) : title_start]
    return bool(REFERENCE_PREFIX_RE.search(prefix))


def _title_in_repeal_context(clause: str, title_start: int, title_end: int) -> bool:
    """书名号必须紧邻“原/废止/停止执行/不再执行”，避免误伤制定依据。"""

    before = clause[max(0, title_start - 12) : title_start]
    after = clause[title_end:]
    after_without_doc = re.sub(r"^\s*[（(][^）)]{0,60}[）)]", "", after)
    return bool(
        re.search(r"(原|废止|停止执行|不再执行)\s*$", before)
        or re.match(
            r"^\s*(?:同时)?(?:自[^。；\n]{0,20}起)?(?:予以)?"
            r"(?:废止|停止执行|不再执行)",
            after_without_doc,
        )
    )


def _title_in_supersede_context(clause: str, title_start: int, title_end: int) -> bool:
    """替代/取代类书名号需处于动作词邻近上下文，避免把无关制度名当作被替代对象。"""

    before = clause[max(0, title_start - 16) : title_start]
    after = clause[title_end : title_end + 20]
    return bool(re.search(r"(替代|取代)", before + after))


def extract_relations(text: str) -> list[RelationCandidate]:
    """识别显式版本关系；仅输出能追溯到明确废止/修订语句的候选。"""

    candidates: list[RelationCandidate] = []
    seen: set[tuple[str | None, str | None, str]] = set()

    for sentence in _sentences(text):
        if not any(
            keyword in TITLE_RE.sub("", sentence) for keyword in RELATION_KEYWORDS
        ):
            continue

        for clause in CLAUSE_RE.findall(sentence):
            relation_type = _relation_type(clause)
            if relation_type is None:
                continue

            emitted_for_clause = False
            for title_match in TITLE_RE.finditer(clause):
                title = title_match.group("title").strip()
                if _is_reference_title(clause, title_match.start()):
                    continue
                if relation_type == "repeals" and not _title_in_repeal_context(
                    clause, title_match.start(), title_match.end()
                ):
                    continue
                if relation_type == "supersedes" and not _title_in_supersede_context(
                    clause, title_match.start(), title_match.end()
                ):
                    continue
                old_doc_number = _nearby_doc_number(
                    clause, title_match.start(), title_match.end()
                )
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
                emitted_for_clause = True

            # 兼容只写文号、不写书名的废止条款。仅接受明确“原……”或“废止”语境，
            # 避免把“根据《…》（…号）”的制定依据误识别为版本关系。
            if not emitted_for_clause and relation_type == "repeals":
                for number_match in DOC_NUMBER_RE.finditer(clause):
                    prefix = clause[max(0, number_match.start() - 30) : number_match.start()]
                    suffix = clause[number_match.end() : number_match.end() + 30]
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
