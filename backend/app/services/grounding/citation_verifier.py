"""后置引用校验：越界拦截、缺失引用识别与结构化引用输出。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.retrieval.types import Evidence

_CITATION_ITEM = r"\d{1,3}(?:\s*[-–—~]\s*\d{1,3})?"
_CITATION_CONTENT = rf"{_CITATION_ITEM}(?:\s*[,、，]\s*{_CITATION_ITEM})*"
CITATION_RE = re.compile(
    rf"\[({_CITATION_CONTENT})\]|【({_CITATION_CONTENT})】"
)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])|\n+")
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
SKIP_SENTENCE_RE = re.compile(r"仅供参考|请以|如有疑问|建议咨询|以上信息")
MAX_CITATION_RANGE = 50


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

    warnings: list[str] = []
    if invalid:
        warnings.append(
            "回答中出现无效引用编号 "
            + "、".join(f"[{index}]" for index in invalid)
            + "，已移除。"
        )

    missing = _find_missing_citation_sentences(sanitized) if require_citations else []
    if missing:
        warnings.append("部分结论缺少原文引用，请以引用原文为准。")
    if require_citations and evidence and not referenced:
        warnings.append("回答未引用任何有效证据。")

    citations = [evidence_by_index[index].to_citation() for index in referenced]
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


def append_answer_limitations(
    answer: str,
    *,
    warnings: list[str],
) -> str:
    limitations = [warning for warning in warnings if warning]
    if not limitations:
        return answer
    block = "\n".join(f"- {warning}" for warning in dict.fromkeys(limitations))
    return f"{answer.rstrip()}\n\n> 引用校验提示：\n{block}"


def _citation_indices(match: re.Match[str]) -> list[int]:
    content = match.group(1) or match.group(2) or ""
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


def _find_missing_citation_sentences(answer: str) -> list[str]:
    missing: list[str] = []
    for raw in SENTENCE_SPLIT_RE.split(answer):
        sentence = re.sub(r"^[\s#>*\-•\d.、]+", "", raw).strip()
        if len(sentence) < 12 or SKIP_SENTENCE_RE.search(sentence):
            continue
        if CITATION_RE.search(sentence):
            continue
        if FACT_HINT_RE.search(sentence) or NUMERIC_FACT_RE.search(sentence):
            missing.append(sentence[:200])
    return missing
