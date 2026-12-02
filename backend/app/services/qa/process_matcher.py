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


def match_process_checklists(
    checklists: list[ProcessChecklist],
    *,
    question: str,
    policy_topic: str | None,
) -> list[ProcessChecklist]:
    """按流程名称、关键词与政策主题依次匹配，保持原有命中顺序。"""

    matched: list[ProcessChecklist] = []
    for checklist in checklists:
        if checklist.process_name in question:
            matched.append(checklist)
            continue
        keywords = PROCESS_KEYWORDS.get(checklist.process_name, ())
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
    )
    return build_process_context(matched)
