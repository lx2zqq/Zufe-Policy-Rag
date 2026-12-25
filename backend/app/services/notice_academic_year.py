"""通知学年归属解析与基于学年的归档判定工具（纯 Python，无 DB 依赖）。"""

from __future__ import annotations

import re
from datetime import date, datetime

ACADEMIC_YEAR_START_MONTH = 9
ACADEMIC_YEAR_START_DAY = 1
BODY_SCAN_LIMIT = 600

# 匹配 "2026-2027学年"、"2026-2027学年度"、"2026-2027学年第一学期"、
# "2026-2027（1）学期"、"2026-2027-2学期" 等显式学年区间。
EXPLICIT_AY_RANGE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*[-—–－~～至/]\s*((?:19|20)\d{2})\s*"
    r"(?:学年度?|年度?第?[一二1-2]学期|[（(]\s*[12一二]\s*[）)]\s*学期?|[-—–－]\s*[12]\s*学期)"
)
# 匹配 "2026年秋季学期" / "2026年秋学期" -> 2026-2027。
FALL_SEMESTER_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*年\s*(?:秋季|秋)\s*学期"
)
# 匹配 "2027年春季学期" / "2027年春学期" -> 2026-2027。
SPRING_SEMESTER_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*年\s*(?:春季|春)\s*学期"
)
# 仅校历类型允许匹配裸学年区间（如 "2026-2027 校历"）。
BARE_AY_RANGE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*[-—–－~～至/]\s*((?:19|20)\d{2})(?!\d)"
)
# 扫描正文时屏蔽书名号内旧政策标题与发文文号，避免误提取历史学年。
QUOTED_TITLE_RE = re.compile(r"《[^》]*》")
DOC_NUMBER_RE = re.compile(r"[〔\[（(]\s*(?:19|20)\d{2}\s*[〕\]）)]\s*第?\d*\s*号")
# 严格 ISO / 中文日期解析（保持纯 Python，避免循环导入 metadata_extractor）。
_DATE_PARSE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})日?")
_CANONICAL_AY_RE = re.compile(r"^\s*((?:19|20)\d{2})\s*[-—–－]\s*((?:19|20)\d{2})\s*$")


def _coerce_date(value: date | datetime | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    match = _DATE_PARSE_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _is_valid_span(start_year: int, end_year: int) -> bool:
    return 1990 <= start_year <= 2100 and end_year == start_year + 1


def format_academic_year(start_year: int) -> str:
    """将起始年份格式化为标准学年字符串，如 2026 -> '2026-2027'。"""

    return f"{start_year}-{start_year + 1}"


def parse_academic_year(value: str | None) -> tuple[int, int] | None:
    """解析标准学年字符串 'YYYY-YYYY'，校验相邻两年且位于合理年份区间。"""

    if not value:
        return None
    match = _CANONICAL_AY_RE.fullmatch(str(value))
    if not match:
        return None
    start_year, end_year = int(match.group(1)), int(match.group(2))
    if not _is_valid_span(start_year, end_year):
        return None
    return start_year, end_year


def academic_year_for_date(value: date) -> str:
    """按 9 月 1 日学年边界将日期映射至所属学年。"""

    if (value.month, value.day) >= (ACADEMIC_YEAR_START_MONTH, ACADEMIC_YEAR_START_DAY):
        return format_academic_year(value.year)
    return format_academic_year(value.year - 1)


def academic_year_start_date(academic_year: str) -> date:
    """返回指定学年的起始日期（起始年 9 月 1 日）。"""

    parsed = parse_academic_year(academic_year)
    if parsed is None:
        raise ValueError(f"非法学年格式：{academic_year}")
    return date(parsed[0], ACADEMIC_YEAR_START_MONTH, ACADEMIC_YEAR_START_DAY)


def current_academic_year(
    today: date | None = None,
    *,
    reference_start_date: date | None = None,
) -> str:
    """获取当前学年；若传入 reference_start_date 则优先按其所在学年计算。"""

    if reference_start_date is not None:
        return academic_year_for_date(reference_start_date)
    return academic_year_for_date(today or date.today())


def current_academic_year_start_date(today: date | None = None) -> date:
    """返回当前学年的起始日（如 2026-12-25 -> 2026-09-01）。"""

    return academic_year_start_date(current_academic_year(today))


def _mask_body_noise(text: str) -> str:
    masked = QUOTED_TITLE_RE.sub(lambda m: " " * len(m.group(0)), text)
    return DOC_NUMBER_RE.sub(lambda m: " " * len(m.group(0)), masked)


def extract_explicit_academic_year(
    text: str | None,
    *,
    allow_bare_range: bool = False,
    mask_quoted: bool = False,
) -> str | None:
    """从文本中提取显式学年标识；命中多个合法学年时取最新者。

    不会将 '2025级'、'2027届'、'2026年' 或单独 '2027学年' 误判为学年区间。
    """

    if not text:
        return None
    searchable = _mask_body_noise(text) if mask_quoted else text
    candidates: list[int] = []

    for match in EXPLICIT_AY_RANGE_RE.finditer(searchable):
        start_year, end_year = int(match.group(1)), int(match.group(2))
        if _is_valid_span(start_year, end_year):
            candidates.append(start_year)

    for match in FALL_SEMESTER_RE.finditer(searchable):
        start_year = int(match.group(1))
        if _is_valid_span(start_year, start_year + 1):
            candidates.append(start_year)

    for match in SPRING_SEMESTER_RE.finditer(searchable):
        start_year = int(match.group(1)) - 1
        if _is_valid_span(start_year, start_year + 1):
            candidates.append(start_year)

    if allow_bare_range:
        for match in BARE_AY_RANGE_RE.finditer(searchable):
            start_year, end_year = int(match.group(1)), int(match.group(2))
            if _is_valid_span(start_year, end_year):
                candidates.append(start_year)

    if not candidates:
        return None
    return format_academic_year(max(candidates))


def resolve_notice_academic_year(
    title: str | None = None,
    content: str | None = None,
    publish_date: date | datetime | str | None = None,
    *,
    notice_type: str | None = None,
) -> str | None:
    """判定通知所属学年：标题显式学年 -> 正文开头显式学年 -> publish_date 回退。

    正文命中的显式学年若早于 publish_date 所属学年（如操作截图示例或旧背景引用），
    不将通知往回拉至更早学年，避免新通知被误归档。
    """

    published = _coerce_date(publish_date)
    date_ay = academic_year_for_date(published) if published is not None else None
    allow_bare = (notice_type or "").strip().lower() == "calendar"

    title_ay = extract_explicit_academic_year(
        title,
        allow_bare_range=allow_bare,
        mask_quoted=False,
    )
    if title_ay is not None:
        return title_ay

    body_snippet = (content or "")[:BODY_SCAN_LIMIT]
    body_ay = extract_explicit_academic_year(
        body_snippet,
        allow_bare_range=allow_bare,
        mask_quoted=True,
    )
    if body_ay is not None:
        if date_ay is None:
            return body_ay
        body_parsed = parse_academic_year(body_ay)
        date_parsed = parse_academic_year(date_ay)
        if body_parsed is not None and date_parsed is not None and body_parsed[0] >= date_parsed[0]:
            return body_ay

    return date_ay


def is_academic_year_past(notice_ay: str | None, target_ay: str) -> bool:
    """判断 notice_ay 是否严格早于 target_ay。"""

    notice_parsed = parse_academic_year(notice_ay)
    target_parsed = parse_academic_year(target_ay)
    if notice_parsed is None or target_parsed is None:
        return False
    return notice_parsed[0] < target_parsed[0]


def is_notice_expired_by_academic_year(
    notice_type: str | None,
    *,
    title: str | None = None,
    content: str | None = None,
    publish_date: date | datetime | str | None = None,
    academic_year: str | None = None,
    today: date | None = None,
    current_ay: str | None = None,
    keep_forever: bool = False,
) -> bool:
    """按学年唯一边界判定通知是否应自动归档。

    - keep_forever=True：永久豁免自动归档；
    - guide：指南类默认不参与自动归档，仅人工覆盖可归档；
    - notice / calendar：所属学年早于当前学年时归档，同学年或更晚学年不归档。
    """

    if keep_forever:
        return False
    normalized = (notice_type or "notice").strip().lower()
    if normalized == "guide":
        return False

    resolved_ay = (
        academic_year.strip()
        if academic_year and parse_academic_year(academic_year) is not None
        else resolve_notice_academic_year(
            title=title,
            content=content,
            publish_date=publish_date,
            notice_type=normalized,
        )
    )
    if resolved_ay is None:
        return False

    target_ay = (
        current_ay.strip()
        if current_ay and parse_academic_year(current_ay) is not None
        else current_academic_year(today)
    )
    return is_academic_year_past(resolved_ay, target_ay)
