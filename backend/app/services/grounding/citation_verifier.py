"""后置引用校验：越界拦截、缺失引用识别与结构化引用输出。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.retrieval.types import Evidence

_CITATION_ITEM = r"\d{1,3}(?:\s*[-–—~]\s*\d{1,3})?"
_CITATION_CONTENT = rf"{_CITATION_ITEM}(?:\s*[,、，]\s*{_CITATION_ITEM})*"
CITATION_RE = re.compile(
    rf"\[({_CITATION_CONTENT})\]|【({_CITATION_CONTENT})】|［({_CITATION_CONTENT})］"
)
ADJACENT_DUPLICATE_CITATION_RE = re.compile(
    rf"(\[{_CITATION_CONTENT}\])\s*\1"
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?])|\n+")
FACT_HINT_RE = re.compile(
    r"规定|应当|可以|须|不得|申请|材料|时间|地点|标准|条件|期限|流程|办理|"
    r"要求|比例|金额|学分|成绩|资格|年级|学期|截止|有效|废止|办法|条款|第.{0,4}条"
)
NUMERIC_FACT_RE = re.compile(
    r"(?<!\d)(?:19|20)\d{2}\s*年|"
    r"(?<!\d)\d{1,2}\s*月(?:份)?|"
    r"(?<!\d)\d{1,2}\s*[日号]|"
    r"\d+(?:\.\d+)?\s*(?:万元|元|%|％|学分|分|人|名|小时|天|周)"
)
SKIP_SENTENCE_RE = re.compile(
    r"仅供参考|请以|如有疑问|建议咨询|以上信息|"
    r"本次证据池|证据池|未包含|无法依据现有证据|"
    r"需查阅|身份冲突|以学校|最终以|具体以|"
    r"未检索到|没有找到|无法确认|无法判断|"
    r"综上|总体而言|总的来说|具体安排|教务系统|学院通知|"
    r"以学校最新|详见|另行通知|及时关注|后续通知|以官方"
)
MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s")
BOLD_SUBHEADING_RE = re.compile(r"^\s*\*\*[^*\n]{1,40}(?:[：:]\*\*|\*\*[：:]?)\s*$")
TABLE_LINE_RE = re.compile(r"^\s*\|")
LIST_INTRO_RE = re.compile(
    r"(?:[：:]|(?:如下|以下|包括|主要有|具体如下|安排如下|要求如下|条件如下|材料如下)[。：:]?)\s*$"
)
LIST_ITEM_RE = re.compile(
    r"^\s*(?:[-*•·]|\d{1,2}[.、)）]|[（(]\d{1,2}[）)]|[①-⑳])\s*"
)
PURE_TITLE_RE = re.compile(
    r"^《[^》]{1,80}》(?:\s*[（(【\[][^（）()【】\[\]]{0,50}[）)】\]])?[。；;，,]?$"
)
MAX_CITATION_RANGE = 50
MISSING_CITATION_MIN_COUNT = 2
MISSING_CITATION_MIN_RATIO = 0.35


@dataclass(slots=True)
class CitationCheckResult:
    answer: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    invalid_indices: list[int] = field(default_factory=list)
    missing_citation_sentences: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    has_valid_citation: bool = False

    def to_trace(self) -> dict[str, Any]:
        return {
            "invalid_indices": self.invalid_indices,
            "missing_citation_sentences": self.missing_citation_sentences,
            "has_valid_citation": self.has_valid_citation,
            "warnings": self.warnings,
        }


def verify_citations(
    answer: str,
    evidence: list[Evidence],
    *,
    require_citations: bool = True,
) -> CitationCheckResult:
    """校验编号是否存在，并仅返回模型实际引用的结构化证据。"""

    evidence_by_index = {item.index: item for item in evidence}
    referenced: list[int] = []
    invalid: list[int] = []

    def sanitize_match(match: re.Match[str]) -> str:
        indices = _citation_indices(match)
        valid_indices: list[int] = []
        for index in indices:
            if index not in evidence_by_index:
                if index not in invalid:
                    invalid.append(index)
                continue
            if index not in referenced:
                referenced.append(index)
            if index not in valid_indices:
                valid_indices.append(index)
        if not valid_indices:
            return ""
        if len(valid_indices) == len(indices):
            return match.group(0)
        return _format_citation(valid_indices, match.group(0))

    sanitized = CITATION_RE.sub(sanitize_match, answer)
    # 有效引用按首次出现顺序重编号为 1..N，正文与 citations 列表同步改写。
    renumber_map = {old: new for new, old in enumerate(referenced, start=1)}
    sanitized = _renumber_citation_markers(sanitized, renumber_map)
    sanitized = _normalize_citation_markers(sanitized)

    warnings: list[str] = []
    if invalid:
        warnings.append(
            "回答中出现无效引用编号 "
            + "、".join(f"[{index}]" for index in invalid)
            + "，已移除。"
        )

    missing, total_factual = (
        _analyze_missing_citations(sanitized) if require_citations else ([], 0)
    )
    has_valid_citation = bool(referenced)
    if missing:
        if not has_valid_citation:
            warnings.append("部分结论缺少原文引用，请以引用原文为准。")
        else:
            ratio = len(missing) / max(total_factual, len(missing))
            if (
                len(missing) >= MISSING_CITATION_MIN_COUNT
                and ratio >= MISSING_CITATION_MIN_RATIO
            ):
                warnings.append("部分结论缺少原文引用，请以引用原文为准。")
    if require_citations and evidence and not referenced:
        warnings.append("回答未引用任何有效证据。")

    citations: list[dict[str, Any]] = []
    for old_index in referenced:
        citation = evidence_by_index[old_index].to_citation()
        citation["index"] = renumber_map[old_index]
        # 保留原编号，供离线评测按 evidence_by_index 回查完整证据元数据。
        citation["original_index"] = old_index
        citations.append(citation)
    return CitationCheckResult(
        answer=sanitized.strip(),
        citations=citations,
        invalid_indices=invalid,
        missing_citation_sentences=missing,
        warnings=warnings,
        has_valid_citation=bool(referenced),
    )


def build_all_citations(evidence: list[Evidence]) -> list[dict[str, Any]]:
    """降级原文模式下直接列出全部证据。"""

    return [item.to_citation() for item in evidence]


def build_unverified_citations(
    answer: str,
    evidence: list[Evidence],
) -> list[dict[str, Any]]:
    """A3 消融：只收集有效编号对应引用，不改写回答、不生成校验警告。"""

    evidence_by_index = {item.index: item for item in evidence}
    referenced: list[int] = []
    for match in CITATION_RE.finditer(answer):
        for index in _citation_indices(match):
            if index in evidence_by_index and index not in referenced:
                referenced.append(index)
    return [evidence_by_index[index].to_citation() for index in referenced]


def _citation_indices(match: re.Match[str]) -> list[int]:
    content = next((group for group in match.groups() if group), "")
    indices: list[int] = []
    for part in re.split(r"[,、，]", content):
        item = part.strip()
        range_match = re.fullmatch(
            r"(\d{1,3})\s*[-–—~]\s*(\d{1,3})",
            item,
        )
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            if start <= end and end - start <= MAX_CITATION_RANGE:
                indices.extend(range(start, end + 1))
            continue
        if item.isdigit():
            indices.append(int(item))
    return indices


def _format_citation(indices: list[int], original: str) -> str:
    content = "、".join(str(index) for index in indices)
    if original.startswith("【"):
        return f"【{content}】"
    return f"[{content}]"


def _renumber_citation_markers(answer: str, mapping: dict[int, int]) -> str:
    """按映射改写正文引用；编号未变化时保留模型原始写法。"""

    if not mapping or all(old == new for old, new in mapping.items()):
        return answer

    def replace(match: re.Match[str]) -> str:
        mapped = [
            mapping[index]
            for index in _citation_indices(match)
            if index in mapping
        ]
        if not mapped:
            return ""
        return _format_citation(mapped, match.group(0))

    return CITATION_RE.sub(replace, answer)


def _normalize_citation_markers(answer: str) -> str:
    """把全角方括号与【】引用统一为半角 [n]，并合并紧邻的重复标记。"""

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        if raw.startswith("[") and raw.endswith("]"):
            return raw
        return _format_citation(_citation_indices(match), "[")

    normalized = CITATION_RE.sub(replace, answer)
    previous = ""
    while previous != normalized:
        previous = normalized
        normalized = ADJACENT_DUPLICATE_CITATION_RE.sub(r"\1", normalized)
    return normalized


def _find_missing_citation_sentences(answer: str) -> list[str]:
    missing, _ = _analyze_missing_citations(answer)
    return missing


def _analyze_missing_citations(answer: str) -> tuple[list[str], int]:
    """按段落、标题与列表块分析事实句引用覆盖情况，返回 (缺失列表, 可校验事实句总数)。"""

    missing: list[str] = []
    total_factual = 0
    inherited_citation = False
    inherited_heading_level: int | None = None
    inherited_from_heading = False

    for kind, level, payload in _iter_answer_blocks(answer):
        if kind == "heading":
            if CITATION_RE.search(payload):
                inherited_citation = True
                inherited_heading_level = level
                inherited_from_heading = True
            elif (
                inherited_citation
                and not inherited_from_heading
                and (inherited_heading_level is None or inherited_heading_level == level)
            ):
                # 列表引导段的继承引用可延续到同级子标题；带引用标题之间的同级新标题不继承。
                inherited_heading_level = level
            elif (
                inherited_citation
                and inherited_from_heading
                and inherited_heading_level is not None
                and level > inherited_heading_level
            ):
                # 更深层的子标题继续沿用上级标题的引用。
                inherited_heading_level = level
            else:
                inherited_citation = False
                inherited_heading_level = None
                inherited_from_heading = False
            continue

        if kind == "table":
            inherited_citation = False
            inherited_heading_level = None
            inherited_from_heading = False
            continue

        if kind == "paragraph":
            sentences = _split_lines_to_sentences(payload)
            if not sentences:
                continue
            checkable_sentences = [
                sentence for sentence in sentences if _is_checkable_factual_sentence(sentence)
            ]
            para_has_citation = any(CITATION_RE.search(item) for item in sentences)
            # 末尾若紧跟免责/提示句，引用应继承自最后一个可校验事实句。
            tail_has_citation = bool(CITATION_RE.search(sentences[-1])) or (
                bool(checkable_sentences)
                and bool(CITATION_RE.search(checkable_sentences[-1]))
            )
            para_covered = para_has_citation and (
                len(sentences) <= 3 or tail_has_citation
            )
            for sentence in checkable_sentences:
                total_factual += 1
                if not para_covered and not CITATION_RE.search(sentence):
                    missing.append(sentence[:200])

            last_sentence = sentences[-1]
            if _is_list_intro(last_sentence) and (
                CITATION_RE.search(last_sentence) or para_covered
            ):
                inherited_citation = True
                inherited_heading_level = None
                inherited_from_heading = False
            else:
                inherited_citation = False
                inherited_heading_level = None
                inherited_from_heading = False
            continue

        if kind == "list_item":
            cleaned_line = LIST_ITEM_RE.sub("", payload, count=1).strip()
            sentences = _split_lines_to_sentences([cleaned_line])
            if not sentences:
                continue
            checkable_sentences = [
                sentence for sentence in sentences if _is_checkable_factual_sentence(sentence)
            ]
            item_has_citation = any(CITATION_RE.search(item) for item in sentences)
            item_tail_cited = bool(CITATION_RE.search(sentences[-1])) or (
                bool(checkable_sentences)
                and bool(CITATION_RE.search(checkable_sentences[-1]))
            )
            item_covered = inherited_citation or (
                item_has_citation and (len(sentences) <= 3 or item_tail_cited)
            )
            for sentence in checkable_sentences:
                total_factual += 1
                if not item_covered and not CITATION_RE.search(sentence):
                    missing.append(sentence[:200])

            last_sentence = sentences[-1]
            if (
                not inherited_citation
                and _is_list_intro(last_sentence)
                and (CITATION_RE.search(last_sentence) or item_covered)
            ):
                inherited_citation = True
                inherited_heading_level = None
                inherited_from_heading = False

    return missing, total_factual


def _iter_answer_blocks(answer: str) -> list[tuple[str, int, Any]]:
    blocks: list[tuple[str, int, Any]] = []
    paragraph_lines: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            blocks.append(("paragraph", 0, list(paragraph_lines)))
            paragraph_lines.clear()

    for raw_line in answer.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            flush_paragraph()
            continue
        heading_match = MARKDOWN_HEADING_RE.match(raw_line)
        if heading_match:
            flush_paragraph()
            blocks.append(("heading", len(heading_match.group(1)), stripped))
            continue
        if BOLD_SUBHEADING_RE.match(raw_line):
            flush_paragraph()
            blocks.append(("heading", 7, stripped))
            continue
        if TABLE_LINE_RE.match(raw_line):
            flush_paragraph()
            blocks.append(("table", 0, stripped))
            continue
        if LIST_ITEM_RE.match(raw_line):
            flush_paragraph()
            blocks.append(("list_item", 0, stripped))
            continue
        paragraph_lines.append(stripped)

    flush_paragraph()
    return blocks


def _split_lines_to_sentences(lines: list[str]) -> list[str]:
    sentences: list[str] = []
    for line in lines:
        cleaned = re.sub(r"^[\s>]+", "", line).strip()
        if not cleaned:
            continue
        for part in SENTENCE_SPLIT_RE.split(cleaned):
            item = part.strip()
            if item:
                sentences.append(item)
    return sentences


def _is_list_intro(sentence: str) -> bool:
    stripped = CITATION_RE.sub("", sentence).strip()
    return bool(stripped and LIST_INTRO_RE.search(stripped) and len(stripped) <= 60)


def _is_checkable_factual_sentence(sentence: str) -> bool:
    stripped = CITATION_RE.sub("", sentence).strip()
    if len(stripped) < 12 or SKIP_SENTENCE_RE.search(stripped):
        return False
    if LIST_INTRO_RE.search(stripped) and len(stripped) <= 60:
        return False
    if PURE_TITLE_RE.match(stripped):
        return False
    return bool(FACT_HINT_RE.search(stripped) or NUMERIC_FACT_RE.search(stripped))
