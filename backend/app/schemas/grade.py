"""入学年份（年级）规范化与合法性校验工具。"""

from __future__ import annotations

import re
from datetime import date

MIN_GRADE_YEAR = 2000
GRADE_INPUT_RE = re.compile(r"^(\d{4})\s*级?$")
GRADE_FORMAT_ERROR = "请输入 4 位入学年份，例如 2022"


def max_grade_year(today: date | None = None) -> int:
    return (today or date.today()).year + 1


def normalize_and_validate_grade(
    value: object,
    *,
    today: date | None = None,
) -> str | None:
    """将空白归一化为 None，将 2019 / 2019级 归一化为 4 位年份并校验合法范围。"""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(GRADE_FORMAT_ERROR)
    stripped = value.strip()
    if not stripped:
        return None
    match = GRADE_INPUT_RE.fullmatch(stripped)
    if match is None:
        raise ValueError(GRADE_FORMAT_ERROR)
    year = int(match.group(1))
    upper = max_grade_year(today)
    if year < MIN_GRADE_YEAR or year > upper:
        raise ValueError(f"入学年份需在 {MIN_GRADE_YEAR}–{upper} 之间")
    return match.group(1)
