"""查询槽位抽取：只识别用户明确表达的信息，不做推断。"""

from __future__ import annotations

import re
from datetime import date

from app.services.retrieval.types import Intent, QuerySlots

GRADE_RE = re.compile(r"(?<!\d)(?:(20\d{2})|(\d{2}))\s*级")
YEAR_VERSION_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*(?:年)?\s*(?:版|版本|修订版)")
# 仅在出现版本线索时结合对比词判定 version_compare，避免政策间比较误开历史库。
VERSION_COMPARE_CONTEXT_RE = re.compile(
    r"版本|版次|年份|年度|新旧|旧版|新版|老版|现行版|修订|废止|"
    r"(?:政策|规定|办法|细则|通知).{0,8}(?:变化|调整|变动|差异)|"
    r"(?<!\d)(?:19|20)\d{2}\s*年"
)
# “电子版/纸质版”等日常表达不应触发版本核查。
VERSION_MARK_RE = re.compile(r"(?:新|旧|老|现行|修订|\d{4}年?)版")
YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年")
ACADEMIC_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*[-—–至]\s*((?:19|20)\d{2})\s*学年")
SEMESTER_RE = re.compile(r"((?:19|20)\d{2}\s*[-—–至]\s*(?:19|20)\d{2}\s*学年\s*第?[一二1-2]学期)")
QUOTED_TITLE_RE = re.compile(r"《[^》]*》")
# 文号括号内的年份不是年级，政策标题中的身份词也不代表提问者身份。
DOC_NUMBER_PAREN_RE = re.compile(
    r"[（(][^（）()]{0,80}[〔\[（(]\s*(?:19|20)\d{2}\s*[〕\]）)][^（）()]{0,30}号[）)]"
)
# 单独的文号（如“浙财大〔2025〕302号”）同样不参与历史年份判定。
BARE_DOC_NUMBER_RE = re.compile(
    r"[^\s，。！？；、]{0,12}[〔\[（(]\s*(?:19|20)\d{2}\s*[〕\]）)]\s*第?\d+\s*号"
)
COHORT_RE = re.compile(r"(?<!\d)(?:(?:19|20)\d{2}|\d{2})\s*届")
HISTORICAL_NOTICE_KEYWORDS = (
    "去年",
    "前年",
    "往年",
    "往期",
    "往届",
    "历年",
    "上一学年",
    "上学年",
    "前几年",
    "近年来",
    "近几年",
    "近三年",
    "历史通知",
    "历史公告",
    "往期归档",
)
# “攻读/报考研究生”等表达描述目标，不代表提问者当前身份。
GRADUATE_TARGET_RE = re.compile(
    r"(?:推荐)?免试(?:攻读)?(?:硕士|博士)?研究生|"
    r"推免(?:攻读)?(?:硕士|博士)?研究生|"
    r"(?:攻读|报考|考取)(?:硕士|博士)?研究生|"
    r"考研|保研"
)
_EXPLICIT_PREFIX_RE = re.compile(
    r"(?:我是|本人是|本人为|我是一名|本人是一名|作为|身为|"
    r"我读|我就读|本人在读|我目前是|我现为)[^。！？；，,\n]{0,8}$"
)
# 句尾只有明确的自称/在读表述才算提问者身份；“本科生可以申请吗”等资格问句不覆盖身份槽位。
_EXPLICIT_SUFFIX_RE = re.compile(r"^(?:在读|身份(?:为|是)?)[^。！？；，,\n]{0,4}$")
# “研究生院/本科生院/研究生会”等机构名不是提问者身份。
_INSTITUTION_SUFFIX_RE = re.compile(
    r"^(?:院|处|部|工作部|工作处|教育|招生|培养|学位|会|班级|同学|阶段|学历)"
)

VERSION_COMPARE_KEYWORDS = (
    "对比",
    "比较",
    "区别",
    "差异",
    "不同",
    "变化",
    "相比",
    "差别",
)
VERSION_CHECK_KEYWORDS = (
    "还能用吗",
    "还能不能用",
    "还有效吗",
    "是否有效",
    "有效吗",
    "失效",
    "作废",
    "废止",
    "旧版",
    "老版",
    "现行版本",
    "最新版本",
    "哪一版",
    "被替代",
    "版本状态",
)
NOTICE_KEYWORDS = (
    "通知",
    "公告",
    "公示",
    "名单",
    "截止",
    "报名",
    "校历",
    "日程",
    "时间安排",
    "办理时间",
    "什么时候",
    "哪天",
    "几号",
)
PROCESS_KEYWORDS = (
    "流程",
    "步骤",
    "材料",
    "怎么办理",
    "如何办理",
    "怎么办",
    "怎么申请",
    "如何申请",
    "去哪里",
    "办理地点",
    "所需材料",
)

STUDENT_TYPE_ALIASES: tuple[tuple[str, str], ...] = (
    ("高等学历继续教育", "继续教育本科生"),
    ("继续教育本科生", "继续教育本科生"),
    ("继续教育", "继续教育本科生"),
    ("自考本科", "继续教育本科生"),
    ("自考", "继续教育本科生"),
    ("成教", "继续教育本科生"),
    ("博士研究生", "博士研究生"),
    ("博士生", "博士研究生"),
    ("学术型博士", "博士研究生"),
    ("专业型博士", "博士研究生"),
    ("博士", "博士研究生"),
    ("硕士研究生", "硕士研究生"),
    ("硕士生", "硕士研究生"),
    ("学术型硕士", "硕士研究生"),
    ("专业型硕士", "硕士研究生"),
    ("学术硕士", "硕士研究生"),
    ("专业硕士", "硕士研究生"),
    ("学硕", "硕士研究生"),
    ("专硕", "硕士研究生"),
    ("硕士", "硕士研究生"),
    ("研究生", "研究生"),
    ("本科生", "本科生"),
    ("专科生", "专科生"),
    ("留学生", "留学生"),
    ("本科", "本科生"),
)

TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "勤工助学": ("勤工助学", "勤工俭学"),
    "奖助学金": ("奖助学金", "助学贷款", "困难补助"),
    "奖学金": ("奖学金",),
    "助学金": ("助学金",),
    "荣誉称号": ("荣誉称号", "评优", "优秀学生"),
    "学籍": ("学籍",),
    "违纪处分": ("违纪处分", "纪律处分", "处分"),
    "学生申诉": ("学生申诉", "申诉"),
    "综合测评": ("综合测评", "综测"),
    "缓考": ("缓考",),
    "成绩证明": ("成绩证明", "成绩单"),
    "学分绩点": ("学分绩点", "绩点", "学分"),
    "休学": ("休学",),
    "复学": ("复学",),
    "转专业": ("转专业",),
    "推免": ("推免", "推荐免试", "保研"),
    "课程考核": ("课程考核", "考试管理", "考试"),
    "课程替代": ("课程替代", "免修", "课程认定"),
    "大类分流": ("大类分流", "专业准入", "专业准出", "大类培养"),
    "公寓": ("公寓", "宿舍"),
    "资助": ("资助",),
}


def extract_slots(
    question: str,
    *,
    grade_hint: str | None = None,
    student_type_hint: str | None = None,
    student_type_explicit: bool = False,
) -> QuerySlots:
    """抽取显式槽位；请求或用户资料中的槽位仅作为缺省值。

    student_type_explicit 区分“用户在提问框主动选择类别”与“账号默认资料”：
    只有显式选择才允许覆盖问题中出现的群体词，默认资料仅在没有群体提及时兜底。
    """

    text = question.strip()
    # 书名号与文号括号内的年份、身份词不参与槽位判定。
    grade_match = GRADE_RE.search(_mask_titles_and_doc_numbers(text))
    mentioned_type, explicit = _extract_student_type(text)
    normalized_hint = normalize_student_type(student_type_hint)
    if explicit:
        student_type = mentioned_type
    elif mentioned_type:
        # 问题中出现明确群体词（如“博士研究生奖学金”）时以问题为准，除非用户主动选择了类别。
        student_type = (
            normalized_hint
            if (normalized_hint and student_type_explicit)
            else mentioned_type
        )
    else:
        student_type = normalized_hint
    time_ref = _extract_time_ref(text)
    intent = _extract_intent(text, time_ref)
    topic = _extract_topic(text)

    return QuerySlots(
        grade=_grade_from_match(grade_match) if grade_match else _normalize_grade(grade_hint),
        student_type=student_type,
        policy_topic=topic,
        time_ref=time_ref,
        intent=intent,
        include_historical_notices=has_historical_notice_intent(text),
    )


def _grade_from_match(match: re.Match[str]) -> str:
    """四位年份优先；两位简称按 20xx 级归一，如 22级 -> 2022。"""

    return match.group(1) or f"20{match.group(2)}"


def _normalize_grade(grade: str | None) -> str | None:
    if not grade:
        return None
    value = re.sub(r"\s*级$", "", str(grade).strip())
    if re.fullmatch(r"20\d{2}", value):
        return value
    if re.fullmatch(r"\d{2}", value):
        return f"20{value}"
    return None


def normalize_student_type(student_type: str | None) -> str | None:
    if not student_type:
        return None
    value = student_type.strip()
    for alias, canonical in STUDENT_TYPE_ALIASES:
        if value == alias or alias in value:
            return canonical
    return value or None


# 兼容既有内部调用名称。
_normalize_student_type = normalize_student_type


def _mask_titles_and_doc_numbers(text: str) -> str:
    masked = QUOTED_TITLE_RE.sub(lambda match: " " * len(match.group(0)), text)
    masked = DOC_NUMBER_PAREN_RE.sub(lambda match: " " * len(match.group(0)), masked)
    return BARE_DOC_NUMBER_RE.sub(lambda match: " " * len(match.group(0)), masked)


def _mask_historical_noise(text: str) -> str:
    """屏蔽书名号、文号与入学年级/届别，避免其中的年份误判为往期意图。"""

    masked = _mask_titles_and_doc_numbers(text)
    masked = GRADE_RE.sub(lambda match: " " * len(match.group(0)), masked)
    return COHORT_RE.sub(lambda match: " " * len(match.group(0)), masked)


def _current_academic_year_start(today: date) -> int:
    # 9 月进入新学年；其余月份仍属于上一年开学的学年。
    return today.year if today.month >= 9 else today.year - 1


def has_historical_notice_intent(
    question: str,
    *,
    today: date | None = None,
) -> bool:
    """判断问题是否明确指向往期/历史学年通知。"""

    text = (question or "").strip()
    if not text:
        return False
    masked = _mask_historical_noise(text)
    if any(keyword in masked for keyword in HISTORICAL_NOTICE_KEYWORDS):
        return True
    current_start = _current_academic_year_start(today or date.today())
    for match in ACADEMIC_YEAR_RE.finditer(masked):
        if int(match.group(1)) < current_start:
            return True
    for match in YEAR_RE.finditer(masked):
        if int(match.group(1)) < current_start:
            return True
    return False


def _mask_graduate_targets(text: str) -> str:
    return GRADUATE_TARGET_RE.sub(lambda match: " " * len(match.group(0)), text)


def _extract_student_type(text: str) -> tuple[str | None, bool]:
    """返回 (学生类别, 是否明确自称)；仅明确自称时才可覆盖前端槽位。"""

    searchable = _mask_graduate_targets(_mask_titles_and_doc_numbers(text))
    raw_matches: list[tuple[int, int, str]] = []
    for alias, canonical in STUDENT_TYPE_ALIASES:
        for match in re.finditer(re.escape(alias), searchable):
            raw_matches.append((match.start(), match.end(), canonical))
    candidates: list[tuple[int, int, str, bool]] = []
    for start, end, canonical in raw_matches:
        # 同一位置只采用最长别名，避免“本科生院”里“本科”绕过长别名的机构名过滤。
        if any(
            other_start == start and other_end > end
            for other_start, other_end, _ in raw_matches
        ):
            continue
        # 机构名（研究生院/本科生院/研究生会等）整体移出候选，不参与身份槽位推断。
        if _INSTITUTION_SUFFIX_RE.match(searchable[end:]):
            continue
        candidates.append(
            (
                start,
                -(end - start),
                canonical,
                _is_explicit_student_mention(searchable, start, end),
            )
        )
    if not candidates:
        return None, False
    explicit = [candidate for candidate in candidates if candidate[3]]
    chosen = min(explicit or candidates, key=lambda item: (item[0], item[1]))
    return chosen[2], chosen[3]


def _is_explicit_student_mention(text: str, start: int, end: int) -> bool:
    prefix = text[:start]
    suffix = text[end:]
    if _EXPLICIT_PREFIX_RE.search(prefix):
        return True
    return bool(_EXPLICIT_SUFFIX_RE.match(suffix))


def _extract_time_ref(text: str) -> str | None:
    semester_match = SEMESTER_RE.search(text)
    if semester_match:
        return re.sub(r"\s+", "", semester_match.group(1))
    academic_match = ACADEMIC_YEAR_RE.search(text)
    if academic_match:
        return f"{academic_match.group(1)}-{academic_match.group(2)}学年"
    version_match = YEAR_VERSION_RE.search(text)
    if version_match:
        return version_match.group(1)
    year_match = YEAR_RE.search(text)
    if year_match:
        return year_match.group(1)
    return None


# “失效/作废”只有处于政策/版本语境时才按版本核查处理，避免“校园卡失效了怎么办”。
_VERSION_STATUS_CONTEXT_RE = re.compile(
    r"政策|规定|办法|细则|条例|方案|意见|制度|章程|规则|指南|"
    r"通知|文件|条款|版本|旧版|新版|老版|现行|修订|废止|"
    r"替代|取代|有效|效力|还能用"
)
_POLICY_NOUN_RE = re.compile(
    r"办法|规定|细则|条例|方案|意见|制度|章程|规则|指南|"
    r"实施细则|实施方案|政策"
)
_VERSION_CHECK_KEYWORDS_STRICT = tuple(
    keyword for keyword in VERSION_CHECK_KEYWORDS if keyword not in {"失效", "作废"}
)


def _extract_intent(text: str, time_ref: str | None) -> Intent:
    if any(
        keyword in text for keyword in VERSION_COMPARE_KEYWORDS
    ) and VERSION_COMPARE_CONTEXT_RE.search(text):
        return "version_compare"
    if any(keyword in text for keyword in _VERSION_CHECK_KEYWORDS_STRICT):
        return "version_check"
    if any(keyword in text for keyword in ("失效", "作废")) and (
        _VERSION_STATUS_CONTEXT_RE.search(text)
    ):
        return "version_check"
    if time_ref and (
        YEAR_VERSION_RE.search(text)
        or "版本" in text
        or VERSION_MARK_RE.search(text)
    ):
        return "version_check"
    if (
        time_ref
        and YEAR_RE.search(text)
        and _POLICY_NOUN_RE.search(text)
    ):
        # “2020年勤工助学管理办法第八条…”默认是按年份查询历史版本，保留 time_ref。
        return "version_check"
    if any(keyword in text for keyword in NOTICE_KEYWORDS):
        return "notice_query"
    if any(keyword in text for keyword in PROCESS_KEYWORDS):
        return "process_query"
    return "policy_qa"


def _extract_topic(text: str) -> str | None:
    matches: list[tuple[int, int, str]] = []
    for canonical, keywords in TOPIC_KEYWORDS.items():
        for keyword in keywords:
            position = text.find(keyword)
            if position >= 0:
                # 关键词越长越具体；同位置时优先更具体的主题。
                matches.append((position, -len(keyword), canonical))
    if not matches:
        return None
    matches.sort()
    return matches[0][2]
