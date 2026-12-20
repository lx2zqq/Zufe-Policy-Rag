"""学生身份（本科生/研究生）内容裁剪统一口径。

办事清单接口与「我的事项」导入共用本模块，避免两端对步骤、材料、期限、
依据条款与来源政策展示出不同口径。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app.services.ingestion.process_defaults import MISSING_VALUE

_STEP_PREFIX_RE = re.compile(r"^【([^】]+)】\s*(.*)$", re.DOTALL)
_BRACKET_SEGMENT_RE = re.compile(r"【([^】]+)】")
_GRADUATE_MARKERS = ("研究生", "硕士", "博士")
_UNDERGRADUATE_MARKERS = ("本科",)


def resolve_student_audience(student_type: str | None) -> str | None:
    """把用户学生类别归类为本科/研究生；无法识别时不裁剪清单。"""

    if not student_type:
        return None
    value = student_type.strip()
    if not value:
        return None
    if any(marker in value for marker in _GRADUATE_MARKERS):
        return "graduate"
    if any(marker in value for marker in _UNDERGRADUATE_MARKERS):
        return "undergraduate"
    return None


def _text_audience(text: str | None) -> str | None:
    """按文本中的身份关键词判定人群；同时出现两类词视为通用。"""

    if not text:
        return None
    has_graduate = any(marker in text for marker in _GRADUATE_MARKERS)
    has_undergraduate = any(marker in text for marker in _UNDERGRADUATE_MARKERS)
    if has_graduate and has_undergraduate:
        return "both"
    if has_graduate:
        return "graduate"
    if has_undergraduate:
        return "undergraduate"
    return None


def audience_from_label(label: str | None) -> str | None:
    audience = _text_audience(label)
    return None if audience == "both" else audience


def keep_for_audience(label: str | None, audience: str) -> bool:
    label_audience = _text_audience(label)
    return label_audience in (None, "both") or label_audience == audience


def split_prefixed_segments(text: str) -> list[tuple[str | None, str]]:
    """按【...】标签切分文本，返回 (标签, 正文) 列表。"""

    matches = list(_BRACKET_SEGMENT_RE.finditer(text))
    if not matches:
        return [(None, text.strip())]
    segments: list[tuple[str | None, str]] = []
    leading = text[: matches[0].start()].strip()
    if leading:
        segments.append((None, leading))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end() : end].strip()
        segments.append((match.group(1).strip(), body))
    return segments


def filter_steps_by_audience(
    steps: list[Any],
    audience: str | None,
) -> list[str]:
    valid_steps = [
        str(step).strip()
        for step in steps
        if str(step).strip() and MISSING_VALUE not in str(step)
    ]
    if audience is None:
        return valid_steps
    filtered: list[str] = []
    for step in valid_steps:
        matched = _STEP_PREFIX_RE.match(step)
        label = matched.group(1).strip() if matched else None
        if keep_for_audience(label, audience):
            filtered.append(step)
    # 过滤后为空时回退保留全部，避免清单丢失。
    return filtered or valid_steps


def filter_prefixed_text_by_audience(
    text: str,
    audience: str | None,
) -> str:
    """按【...】标签裁剪地点/时限/材料文本，保留命中的标签以区分适用口径。"""

    if not text or MISSING_VALUE in text:
        return ""
    if audience is None:
        return text
    segments = split_prefixed_segments(text)
    if not any(label for label, _ in segments):
        return text
    kept = [
        (label, body)
        for label, body in segments
        if label is None or keep_for_audience(label, audience)
    ]
    if not kept:
        kept = segments
    rendered: list[str] = []
    for label, body in kept:
        # 相邻标签切分时 body 末尾会带上原句分隔符，清理后统一用“；”拼接。
        content = body.strip().strip("；;。").strip()
        if not content:
            continue
        rendered.append(f"{label}：{content}" if label else content)
    return "；".join(rendered) if rendered else text


def filter_basis_clauses_by_audience(
    text: str,
    audience: str | None,
) -> str:
    """按分号切分依据条款，过滤明显属于另一人群的制度名称。"""

    if not text or MISSING_VALUE in text or audience is None:
        return text
    parts = [part.strip() for part in re.split(r"[；;]", text) if part.strip()]
    if len(parts) <= 1:
        return text
    kept = []
    for part in parts:
        clause_audience = _text_audience(part)
        if clause_audience in (None, "both") or clause_audience == audience:
            kept.append(part)
    # 过滤后为空时回退保留原值。
    return "；".join(kept) if kept else text


def _student_types_audience(applicable_student_types: Sequence[Any] | None) -> str | None:
    if not applicable_student_types:
        return None
    has_graduate = False
    has_undergraduate = False
    for raw in applicable_student_types:
        value = str(raw or "").strip()
        if not value:
            continue
        if value.lower() == "all" or "全部" in value or "通用" in value:
            return None
        audience = _text_audience(value)
        if audience in ("graduate", "both"):
            has_graduate = True
        if audience in ("undergraduate", "both"):
            has_undergraduate = True
    if has_graduate and has_undergraduate:
        return None
    if has_graduate:
        return "graduate"
    if has_undergraduate:
        return "undergraduate"
    return None


def policy_document_audience(
    title: str | None,
    applicable_student_types: Sequence[Any] | None = None,
    category: str | None = None,
) -> str | None:
    """判定政策文档适用人群；返回 None 表示通用或无法确认，应两边保留。"""

    title_audience = _text_audience(title or "")
    if title_audience in {"graduate", "undergraduate"}:
        return title_audience
    if title_audience == "both":
        return None
    # 标题未出现身份词时再参考元数据。注意政策抽取对未识别文件默认写入
    # ["本科生"]，单凭“本科生”无法区分默认值与真实限定，不能据此裁掉研究生。
    if _student_types_audience(applicable_student_types) == "graduate":
        return "graduate"
    category_text = (category or "").strip()
    if "研究生" in category_text and "本科" not in category_text:
        return "graduate"
    return None


def document_applies_to_audience(
    title: str | None,
    applicable_student_types: Sequence[Any] | None,
    category: str | None,
    audience: str,
) -> bool:
    document_audience = policy_document_audience(
        title,
        applicable_student_types,
        category,
    )
    return document_audience is None or document_audience == audience


def notice_title_applies_to_audience(title: str | None, audience: str) -> bool:
    title_audience = _text_audience(title or "")
    return title_audience in (None, "both") or title_audience == audience


def crop_process_fields(
    fields: dict[str, Any],
    audience: str | None,
) -> dict[str, Any]:
    """裁剪办事清单字段；缺失占位原样保留，过滤后为空回退原值。"""

    cropped = dict(fields)
    if audience is None:
        return cropped

    raw_steps = list(fields.get("steps") or [])
    filtered_steps = filter_steps_by_audience(raw_steps, audience)
    if filtered_steps:
        cropped["steps"] = filtered_steps

    for key in ("materials", "location", "deadline"):
        original = str(fields.get(key) or "").strip()
        if not original or MISSING_VALUE in original:
            cropped[key] = original
            continue
        cropped[key] = filter_prefixed_text_by_audience(original, audience) or original

    basis = str(fields.get("basis_clauses") or "").strip()
    if basis and MISSING_VALUE not in basis:
        cropped["basis_clauses"] = filter_basis_clauses_by_audience(basis, audience)
    else:
        cropped["basis_clauses"] = basis
    return cropped
