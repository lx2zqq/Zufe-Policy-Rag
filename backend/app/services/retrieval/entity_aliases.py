"""浙江财经大学校内学院与部门简称映射、查询扩展与提示词对照辅助。"""

from __future__ import annotations

# 简称/常用名 -> 官方全称；官方全称自身也纳入映射，便于统一识别与去重。
ENTITY_ALIASES: dict[str, str] = {
    "信智学院": "信息技术与人工智能学院",
    "信智": "信息技术与人工智能学院",
    "信息技术与人工智能学院": "信息技术与人工智能学院",
    "财税学院": "财政税务学院",
    "财税": "财政税务学院",
    "财政税务学院": "财政税务学院",
    "公管学院": "公共管理学院",
    "公管": "公共管理学院",
    "公共管理学院": "公共管理学院",
    "会院": "会计学院",
    "会计学院": "会计学院",
    "金院": "金融学院",
    "金融学院": "金融学院",
    "经院": "经济学院",
    "经济学院": "经济学院",
    "管院": "管理学院",
    "管理学院": "管理学院",
    "数科学院": "数据科学学院",
    "数科": "数据科学学院",
    "数据科学学院": "数据科学学院",
    "法学院": "法学院",
    "外语学院": "外国语学院",
    "外院": "外国语学院",
    "外国语学院": "外国语学院",
    "人文学院": "人文与传播学院",
    "人文与传播学院": "人文与传播学院",
    "艺院": "艺术学院",
    "艺术学院": "艺术学院",
    "马院": "马克思主义学院",
    "马克思主义学院": "马克思主义学院",
    "体军部": "体育部",
    "体育军训部": "体育部",
    "体育部": "体育部",
    "学工部": "学生工作部",
    "学生处": "学生工作部",
    "学生工作部": "学生工作部",
    "教务处": "教务处",
    "研院": "研究生院",
    "研究生院": "研究生院",
}


def extract_entity_aliases(text: str) -> dict[str, str]:
    """按最长且不重叠原则抽取文本中的校内机构简称及其官方全称。"""

    if not text:
        return {}
    candidates: list[tuple[int, int, str, str]] = []
    for alias, official in sorted(
        ENTITY_ALIASES.items(),
        key=lambda item: (-len(item[0]), item[0]),
    ):
        start = 0
        while True:
            position = text.find(alias, start)
            if position < 0:
                break
            candidates.append(
                (position, position + len(alias), alias, official)
            )
            start = position + 1

    # 同一位置优先保留更长简称（如“信智学院”优先于“信智”），并丢弃重叠命中。
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    occupied: list[tuple[int, int]] = []
    selected: list[tuple[int, int, str, str]] = []
    for candidate in candidates:
        start, end, _, _ = candidate
        if any(start < used_end and used_start < end for used_start, used_end in occupied):
            continue
        occupied.append((start, end))
        selected.append(candidate)

    selected.sort(key=lambda item: item[0])
    result: dict[str, str] = {}
    for _, _, alias, official in selected:
        result.setdefault(alias, official)
    return result


def resolved_entity_aliases(text: str) -> dict[str, str]:
    """仅返回真正发生改写的“简称 -> 官方全称”对照。"""

    return {
        alias: official
        for alias, official in extract_entity_aliases(text).items()
        if alias != official
    }


def expand_query_with_aliases(
    text: str,
    aliases: dict[str, str] | None = None,
) -> str:
    """命中简称时在查询末尾追加官方全称；未命中时原样返回查询。"""

    resolved = extract_entity_aliases(text) if aliases is None else aliases
    additions: list[str] = []
    for alias, official in resolved.items():
        if alias == official or official in text or official in additions:
            continue
        additions.append(official)
    if not additions:
        return text
    return f"{text} {' '.join(additions)}".strip()


def format_entity_alias_context(question: str) -> str:
    """生成注入最终问答 Prompt 的官方全称对照说明。"""

    aliases = resolved_entity_aliases(question)
    if not aliases:
        return ""
    pairs = "；".join(
        f"“{alias}”指“{official}”" for alias, official in aliases.items()
    )
    return (
        f"校内机构简称对照：{pairs}。"
        "回答中提及该机构时必须使用对应官方全称，不得猜测、简写或编造其他学院/部门名称。"
    )
