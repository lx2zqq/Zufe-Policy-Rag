"""从政策正文提取文号、落款日期、生效日期与适用范围。"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

from app.services.ingestion.parser import normalize_text
from app.services.ingestion.types import DocumentStatus, ExtractedMetadata

DOC_NUMBER_RE = re.compile(
    r"(?P<number>[一-龥A-Za-z]{2,16}\s*[〔\[\(（]\s*(?:19|20)\d{2}\s*"
    r"[〕\]\)）]\s*\d{1,5}\s*号)"
)
CN_YEAR = r"(?:19|20)\d{2}|[二〇零一二三四五六七八九]{4}"
CN_NUMBER = r"\d{1,2}|[一二三四五六七八九十]{1,3}"
CHINESE_DATE_RE = re.compile(
    rf"(?P<date>(?P<year>{CN_YEAR})\s*年\s*(?P<month>{CN_NUMBER})\s*月"
    rf"\s*(?P<day>{CN_NUMBER})\s*日)"
)
NUMERIC_DATE_RE = re.compile(
    r"(?P<date>(?P<year>(?:19|20)\d{2})[-/.](?P<month>\d{1,2})[-/.](?P<day>\d{1,2}))"
)
BODY_REFERENCE_PREFIX_RE = re.compile(r"(根据|依据|按照|参照|原《)[^。；\n]{0,80}$")
BODY_REFERENCE_SUFFIX_RE = re.compile(r"^[^。；\n]{0,20}(同时废止|已废止)")
HEADER_CONTEXT_RE = re.compile(r"(关于印发|关于[^。\n]{0,60}?的通知|的通知|文件)")
PUBLISH_EFFECTIVE_RE = re.compile(
    r"自\s*(?:发布|公布|印发|下发)\s*之日起\s*(?:施行|实施|执行|生效)"
)
GRADE_RE = re.compile(r"(?P<year>20\d{2})\s*级")
GRADE_TOKEN_RE = re.compile(
    r"^(?P<year>(?:19|20)\d{2}|\d{2})\s*(?:级)?\s*"
    r"(?P<bound>及以后|及之后|以后|之后|及以前|及之前|以前|之前|\+|-)?$"
)
ALL_GRADE_TOKENS = {"all", "全部年级", "全体年级"}
DOCTOR_RE = re.compile(r"博士研究生|博士生")
MASTER_RE = re.compile(r"硕士研究生|硕士生")
GRADUATE_RE = re.compile(r"研究生")
# 推免、考研等目标/考试类表述描述升学去向，不代表政策适用培养层次。
GRADUATE_TARGET_RE = re.compile(
    r"(?:(?:推荐|免试|推免)\s*)*(?:攻读|报考|考取)(?:硕士|博士)?(?:学位)?研究生|"
    r"全国(?:硕士|博士)?研究生招生考试|"
    r"研究生招生单位|"
    r"硕士(?:学位)?研究生招生"
)
UNDERGRADUATE_RE = re.compile(r"本科生|本科学生|本科毕业生|普通本科|全日制本科")
JUNIOR_COLLEGE_RE = re.compile(r"专科生|高职生")
INTERNATIONAL_RE = re.compile(r"留学生|国际学生")
ALL_GRADES_RE = re.compile(r"(全体|所有|各)(?:在籍|在校)?(?:本科)?(?:学生|年级|生)")
ALL_TYPES_RE = re.compile(r"全体学生|所有学生|各类学生")

CN_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def normalize_doc_number(value: str) -> str:
    """将全角/半角括号与空格归一，便于跨来源关联文号。"""

    normalized = unicodedata.normalize("NFKC", value)
    normalized = re.sub(r"\s+", "", normalized)
    normalized = re.sub(r"[\[\(（［【]", "〔", normalized)
    normalized = re.sub(r"[\]\)）］】]", "〕", normalized)
    return normalized


def normalize_title(value: str) -> str:
    """标题去空白与《》后用于版本关系匹配，不做模糊猜测。"""

    normalized = unicodedata.normalize("NFKC", value)
    normalized = normalized.replace("《", "").replace("》", "")
    normalized = re.sub(r"[\s　·—\-_:：,，。.、]", "", normalized)
    return normalized


def _cn_number(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        return int(token)
    if not token:
        return None
    if all(char in CN_DIGITS for char in token):
        return int("".join(str(CN_DIGITS[char]) for char in token))
    if "十" in token:
        parts = token.split("十")
        if len(parts) != 2:
            return None
        tens = CN_DIGITS.get(parts[0], 0) if parts[0] else 1
        ones = CN_DIGITS.get(parts[1], 0) if parts[1] else 0
        if parts[0] and parts[0] not in CN_DIGITS:
            return None
        if parts[1] and parts[1] not in CN_DIGITS:
            return None
        return tens * 10 + ones
    return None


def _date_from_match(match: re.Match[str]) -> date | None:
    year_token = match.group("year")
    month_token = match.group("month")
    day_token = match.group("day")
    year = _cn_number(year_token)
    month = _cn_number(month_token)
    day = _cn_number(day_token)
    if year is None or month is None or day is None:
        return None
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None
    return parsed if 1990 <= parsed.year <= 2100 else None


def iter_date_candidates(text: str) -> list[tuple[date, int, int, str]]:
    """返回 (日期, 起止位置, 原始文本)，覆盖中文与数字日期写法。"""

    candidates: list[tuple[date, int, int, str]] = []
    for pattern in (CHINESE_DATE_RE, NUMERIC_DATE_RE):
        for match in pattern.finditer(text):
            parsed = _date_from_match(match)
            if parsed:
                candidates.append((parsed, match.start(), match.end(), match.group("date")))
    candidates.sort(key=lambda item: item[1])
    return candidates


def parse_date_value(value: Any) -> date | None:
    """解析 Manifest 中的日期字段，允许 date 或常见字符串。"""

    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()
    iso_match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso_match:
        try:
            return date(*map(int, iso_match.groups()))
        except ValueError:
            return None
    for parsed, _start, _end, _raw in iter_date_candidates(text):
        return parsed
    return None


def _line_text_at(text: str, position: int) -> str:
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    if end == -1:
        end = len(text)
    return text[start:end].strip()


def extract_doc_number(text: str) -> str | None:
    """优先识别正文顶部独立发文文号，排除依据/废止条款中的引用文号。"""

    candidates: list[tuple[int, str]] = []
    for match in DOC_NUMBER_RE.finditer(text):
        raw = match.group("number")
        start = match.start()
        line = _line_text_at(text, start)
        before = text[max(0, start - 80) : start]
        after = text[match.end() : match.end() + 40]
        context = before + raw + after
        score = 0
        if normalize_doc_number(line) == normalize_doc_number(raw):
            score += 6
        if start < 800:
            score += 3

        # “关于印发《…》的通知”是公文版头，不能按正文引用扣分。
        header_context = bool(
            HEADER_CONTEXT_RE.search(line)
            or re.search(r"(关于印发|的通知|文件)\s*$", before.strip())
        )
        body_reference = bool(
            BODY_REFERENCE_PREFIX_RE.search(before)
            or BODY_REFERENCE_SUFFIX_RE.search(after)
        ) and not header_context
        if body_reference:
            score -= 7
        elif header_context and start < 800:
            score += 2

        if re.search(r"(文号|发文字号)\s*[：:]", context):
            score += 4
        if start > len(text) * 0.8:
            score -= 2
        candidates.append((score, raw))

    if not candidates:
        return None
    best_score, best_number = max(candidates, key=lambda item: (item[0], -len(item[1])))
    if best_score <= 0:
        return None
    return normalize_doc_number(best_number)


def _same_sentence_prefix(text: str, position: int) -> str:
    """返回 position 所在句子的前文，避免跨段落下文的语境污染。"""

    return re.split(r"[。！？；\n]", text[:position])[-1]


def extract_issue_date(text: str) -> date | None:
    """优先采用正文尾部独立落款日期，不使用网页列表或发布时间。"""

    scored: list[tuple[int, date]] = []
    text_length = max(1, len(text))
    for parsed, start, end, raw in iter_date_candidates(text):
        line = _line_text_at(text, start)
        context_before = _same_sentence_prefix(text, start)
        context_after = text[end : end + 24]
        score = 0
        if start >= text_length * 0.72:
            score += 5
        if normalize_text(line) == normalize_text(raw):
            score += 3
        is_effective_clause = bool(
            re.search(r"自\s*$", context_before)
            or re.search(r"^[^。；\n]{0,10}起\s*(?:施行|实施|执行|生效)", context_after)
        )
        if is_effective_clause:
            score -= 8
        if re.search(r"(根据|依据|修订|修订前|原《|同时废止)", context_before):
            score -= 5
        if start < 400 and "号" in context_before:
            score += 1
        scored.append((score, parsed))

    if not scored:
        return None
    best_score, best_date = max(scored, key=lambda item: item[0])
    return best_date if best_score > 0 else None


def extract_effective_date(text: str, issue_date: date | None = None) -> date | None:
    """抽取“自某日起施行”；“自发布之日起施行”仅在已有落款日期时采用落款日。"""

    for parsed, start, end, _raw in iter_date_candidates(text):
        before = text[max(0, start - 24) : start]
        after = text[end : end + 24]
        if re.search(r"^[^。；\n]{0,12}起\s*(?:施行|实施|执行|生效)", after) or (
            re.search(r"自\s*$", before)
            and re.search(r"^[^。；\n]{0,12}(施行|实施|执行|生效)", after)
        ):
            return parsed
    if PUBLISH_EFFECTIVE_RE.search(text) and issue_date is not None:
        return issue_date
    return None


def normalize_grade_token(raw: str) -> str:
    """把年级输入归一为 all / YYYY / YYYY+ / YYYY-；无法识别时抛 ValueError。"""

    text = unicodedata.normalize("NFKC", str(raw)).strip()
    text = re.sub(r"\s+", "", text)
    if text.lower() in ALL_GRADE_TOKENS:
        return "all"
    match = GRADE_TOKEN_RE.fullmatch(text)
    if match is None:
        raise ValueError(f"无法识别的年级标记：{raw}")
    year_token = match.group("year")
    year = f"20{year_token}" if len(year_token) == 2 else year_token
    bound = match.group("bound")
    if bound in {"及以后", "及之后", "以后", "之后", "+"}:
        return f"{year}+"
    if bound in {"及以前", "及之前", "以前", "之前", "-"}:
        return f"{year}-"
    return year


def extract_applicable_grades(text: str) -> list[str]:
    """抽取适用年级；区分闭区间、“YYYY级及以后”与“YYYY级及以前”开放区间。"""

    closed_years: set[int] = set()
    open_years: set[int] = set()
    upper_years: set[int] = set()
    for match in GRADE_RE.finditer(text):
        year = int(match.group("year"))
        following = re.split(
            r"[，。、；\n]",
            text[match.end() : match.end() + 20],
            maxsplit=1,
        )[0]
        if re.search(r"(及以后|及之后|以后|之后|起)", following):
            open_years.add(year)
        elif re.search(r"(及以前|及之前|以前|之前)", following):
            upper_years.add(year)
        else:
            closed_years.add(year)

    closed_years -= open_years | upper_years
    grades = [
        f"{year}+"
        if year in open_years
        else f"{year}-"
        if year in upper_years
        else str(year)
        for year in sorted(closed_years | open_years | upper_years)
    ]
    if grades:
        return grades
    if ALL_GRADES_RE.search(text):
        return ["all"]
    return ["all"]


def extract_student_types(text: str, title: str | None = None) -> list[str]:
    """抽取适用学生类别，默认本科生。"""

    scope_parts = [title or ""]
    for match in re.finditer(
        r"(?:适用(?:对象|范围)?|面向|本办法所称|申请对象)([^。；\n]{0,120})", text
    ):
        scope_parts.append(match.group(1))
    scope = "\n".join(scope_parts) if len(scope_parts) > 1 else text[:1500]

    if ALL_TYPES_RE.search(scope):
        return ["all"]

    found: set[str] = set()
    # 先掩码目标/考试类表述，避免“免试攻读研究生”把本科生政策误标为研究生。
    graduate_scope = GRADUATE_TARGET_RE.sub(" ", scope)
    if DOCTOR_RE.search(graduate_scope):
        found.add("博士研究生")
    if MASTER_RE.search(graduate_scope):
        found.add("硕士研究生")
    if GRADUATE_RE.search(graduate_scope) and not (
        {"博士研究生", "硕士研究生"} & found
    ):
        found.add("研究生")
    if UNDERGRADUATE_RE.search(scope):
        found.add("本科生")
    if JUNIOR_COLLEGE_RE.search(scope):
        found.add("专科生")
    if INTERNATIONAL_RE.search(scope):
        found.add("留学生")

    if not found:
        return ["本科生"]
    order = {
        "本科生": 0,
        "硕士研究生": 1,
        "博士研究生": 2,
        "研究生": 3,
        "专科生": 4,
        "留学生": 5,
    }
    return sorted(found, key=lambda item: order.get(item, 99))


def _extract_title(text: str, title_hint: str | None) -> str | None:
    if title_hint:
        title = normalize_text(title_hint).splitlines()[0].strip()
        title = re.sub(r"\s*[-_|]\s*(浙江财经大学|教务处|学生工作部|学生处).*$", "", title)
        if title:
            return title

    for line in text.splitlines()[:8]:
        candidate = line.strip()
        if not (4 <= len(candidate) <= 180):
            continue
        if re.match(r"^第[一二三四五六七八九十百零〇\d]+[章节条]", candidate):
            continue
        if DOC_NUMBER_RE.fullmatch(candidate):
            continue
        if re.fullmatch(r"\d{4}年\d{1,2}月\d{1,2}日", candidate):
            continue
        return candidate
    return None


def extract_metadata(text: str, *, title_hint: str | None = None) -> ExtractedMetadata:
    """完整抽取元数据，并根据关键项完整性给出初始状态。"""

    normalized = normalize_text(text)
    title = _extract_title(normalized, title_hint)
    doc_number = extract_doc_number(normalized)
    issue_date = extract_issue_date(normalized)
    effective_date = extract_effective_date(normalized, issue_date)
    applicable_grades = extract_applicable_grades(normalized)
    student_types = extract_student_types(normalized, title)

    reasons: list[str] = []
    if not title:
        reasons.append("缺少标题")
    if not doc_number:
        reasons.append("缺少发文文号")
    if not issue_date:
        reasons.append("缺少正文落款/发文日期")
    if not normalized.strip():
        reasons.append("缺少正文")

    status: DocumentStatus = "pending_review" if reasons else "effective"
    warnings: list[str] = []
    doc_number_matches = {normalize_doc_number(item) for item in DOC_NUMBER_RE.findall(normalized)}
    if len(doc_number_matches) > 1:
        warnings.append("正文包含多个文号，已按版头优先规则选择")
    if effective_date is None:
        warnings.append("未识别到明确生效日期")

    return ExtractedMetadata(
        title=title,
        doc_number=doc_number,
        issue_date=issue_date,
        effective_date=effective_date,
        applicable_grades=applicable_grades,
        applicable_student_types=student_types,
        status=status,
        review_reasons=reasons,
        warnings=warnings,
    )
