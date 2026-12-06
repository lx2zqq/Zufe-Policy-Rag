"""办事流程关键词匹配与流程清单上下文序列化。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from app.models.notice import ProcessChecklist

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.retrieval.types import QuerySlots

PROCESS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "缓考申请": ("缓考",),
    "勤工助学申请": ("勤工助学", "勤工俭学"),
    "成绩证明开具": ("成绩证明", "成绩单"),
    "休学办理": ("休学",),
    "复学办理": ("复学",),
    "奖助学金申请": ("奖助学金", "奖学金", "助学金", "资助"),
    "转专业申请": ("转专业", "专业分流", "大类分流"),
    "综合测评与评优": ("综合测评", "评优", "评奖评优", "荣誉称号", "优秀学生"),
    "学生违纪申诉": ("违纪", "申诉", "处分"),
    "补考与重修办理": ("补考", "重修"),
}

_GRADUATE_MARKERS = ("研究生", "硕士", "博士")
_UNDERGRADUATE_MARKERS = ("本科",)


def _checklist_matches_student_type(
    checklist: ProcessChecklist,
    student_type: str | None,
) -> bool:
    """按流程名称与依据条款中的群体线索过滤当前学生类别。"""

    if not student_type:
        return True
    scope = _checklist_student_scope(checklist)
    if scope == "graduate":
        return _is_graduate_student(student_type)
    if scope == "undergraduate":
        return not _is_graduate_student(student_type)
    return True


def _checklist_student_scope(checklist: ProcessChecklist) -> str | None:
    text = checklist.process_name or ""
    steps = checklist.steps_json if isinstance(checklist.steps_json, dict) else {}
    text += _flatten_basis_clauses(steps.get("basis_clauses"))
    has_graduate = any(marker in text for marker in _GRADUATE_MARKERS)
    has_undergraduate = any(marker in text for marker in _UNDERGRADUATE_MARKERS)
    # 同时引用本科与研究生制度的通用清单，不视为某一群体专属。
    if has_graduate and has_undergraduate:
        return None
    if has_graduate:
        return "graduate"
    if has_undergraduate:
        return "undergraduate"
    return None


def _flatten_basis_clauses(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, set)):
        return "".join(str(item) for item in value)
    if value is None:
        return ""
    return str(value)


def _is_graduate_student(student_type: str) -> bool:
    return any(marker in student_type for marker in _GRADUATE_MARKERS)


def _process_keywords(process_name: str) -> tuple[str, ...]:
    """兼容“研究生休学办理”等带身份前缀的流程名称。"""

    keywords: list[str] = []
    for key, values in PROCESS_KEYWORDS.items():
        if key in process_name:
            keywords.extend(values)
    return tuple(dict.fromkeys(keywords))


def match_process_checklists(
    checklists: list[ProcessChecklist],
    *,
    question: str,
    policy_topic: str | None,
    student_type: str | None = None,
) -> list[ProcessChecklist]:
    """先按学生身份过滤，再按流程名称、关键词与主题依次匹配。"""

    matched: list[ProcessChecklist] = []
    for checklist in checklists:
        if not _checklist_matches_student_type(checklist, student_type):
            continue
        if checklist.process_name in question:
            matched.append(checklist)
            continue
        keywords = _process_keywords(checklist.process_name)
        if any(keyword in question for keyword in keywords):
            matched.append(checklist)
            continue
        if policy_topic and policy_topic in checklist.process_name:
            matched.append(checklist)
    return matched


def build_process_context(
    checklists: list[ProcessChecklist],
) -> list[dict[str, Any]]:
    return [
        {
            "process_name": checklist.process_name,
            "category": checklist.category,
            "steps": checklist.steps_json,
            "updated_at": checklist.updated_at.isoformat()
            if checklist.updated_at
            else None,
        }
        for checklist in checklists[:2]
    ]


async def load_process_context(
    db: AsyncSession,
    question: str,
    slots: QuerySlots,
) -> list[dict[str, Any]]:
    checklists = list(
        await db.scalars(select(ProcessChecklist).order_by(ProcessChecklist.id))
    )
    matched = match_process_checklists(
        checklists,
        question=question,
        policy_topic=slots.policy_topic,
        student_type=slots.student_type,
    )
    return build_process_context(matched)
