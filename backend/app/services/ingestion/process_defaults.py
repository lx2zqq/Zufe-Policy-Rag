"""首批办事流程清单的保守预置数据。

公开材料尚未核验的字段一律使用固定中文占位，禁止由程序或模型猜测补全。
"""

from __future__ import annotations

from typing import Any

MISSING_VALUE = "未在公开材料中找到"
CHECKLIST_KEYS = ("steps", "materials", "location", "deadline", "basis_clauses")
STEP_MODE_KEY = "steps_mode"
STEP_MODE_VALUES = ("ordered", "category")

DEFAULT_PROCESS_CHECKLISTS: list[dict[str, Any]] = [
    {
        "process_name": "缓考申请",
        "category": "教学事务",
    },
    {
        "process_name": "勤工助学申请",
        "category": "学生资助",
    },
    {
        "process_name": "成绩证明开具",
        "category": "教学服务",
    },
    {
        "process_name": "休学办理",
        "category": "学籍管理",
    },
    {
        "process_name": "复学办理",
        "category": "学籍管理",
    },
    {
        "process_name": "奖助学金申请",
        "category": "学生资助",
    },
    {
        "process_name": "转专业申请",
        "category": "学籍管理",
    },
    {
        "process_name": "综合测评与评优",
        "category": "学生工作",
    },
    {
        "process_name": "学生违纪申诉",
        "category": "学生事务",
    },
    {
        "process_name": "补考与重修办理",
        "category": "教学事务",
    },
    {
        "process_name": "毕业与学位资格审核",
        "category": "学籍管理",
    },
]


def missing_checklist_template() -> dict[str, Any]:
    return {
        "steps": [MISSING_VALUE],
        "materials": MISSING_VALUE,
        "location": MISSING_VALUE,
        "deadline": MISSING_VALUE,
        "basis_clauses": MISSING_VALUE,
    }


def normalize_checklist_fields(fields: dict[str, Any] | None) -> dict[str, Any]:
    """补齐全部字段；空值、None 与空数组统一改写为固定占位。"""

    normalized = missing_checklist_template()
    for key in CHECKLIST_KEYS:
        value = (fields or {}).get(key)
        if key == "steps":
            if isinstance(value, list) and any(str(item).strip() for item in value):
                normalized[key] = [str(item).strip() for item in value if str(item).strip()]
            elif isinstance(value, str) and value.strip():
                normalized[key] = [value.strip()]
            continue
        if isinstance(value, list):
            joined = "；".join(str(item).strip() for item in value if str(item).strip())
            if joined:
                normalized[key] = joined
            continue
        if value is not None and str(value).strip():
            normalized[key] = str(value).strip()
    # 显式步骤展示模式仅在提供合法值时保留；缺省保持旧结构，由前端兼容推断。
    mode = (fields or {}).get(STEP_MODE_KEY)
    if isinstance(mode, str) and mode.strip() in STEP_MODE_VALUES:
        normalized[STEP_MODE_KEY] = mode.strip()
    return normalized


def is_complete_checklist(fields: dict[str, Any] | None) -> bool:
    """判断清单是否已核验完整：步骤非空且所有字段都不含缺失占位。"""

    normalized = normalize_checklist_fields(fields)
    steps = normalized["steps"]
    if not steps or any(MISSING_VALUE in str(step) for step in steps):
        return False
    return all(
        MISSING_VALUE not in str(normalized[key])
        for key in ("materials", "location", "deadline", "basis_clauses")
    )
