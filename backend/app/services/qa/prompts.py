"""G0 / G1 / G2 提示词构造。"""

from __future__ import annotations

import json
from typing import Any

from app.services.retrieval.entity_aliases import format_entity_alias_context
from app.services.retrieval.types import Evidence, QuerySlots, VersionContext
from app.services.retrieval.version_resolver import normalize_policy_title

G0_SYSTEM_PROMPT = """你是浙江财经大学学生政策咨询助手。
本轮没有提供任何检索证据，请仅依据你已有的通识回答，并明确说明：
1. 不得编造具体文号、条款号、原文链接或校内办理地点；
2. 涉及学校具体规定时必须提醒用户以学校正式文件为准；
3. 不确定时直接说明不确定，不得强行给出确定性结论；
4. 本轮没有编号证据，不得输出 [1][2] 形式的引用编号。"""

G1_SYSTEM_PROMPT = """你是浙江财经大学学生政策问答助手。
请仅依据下方编号证据回答问题，不要使用常识补全。
要求：
1. 每个关键结论后必须标注证据编号，如 [1][2]；
2. 证据可能包含已废止或待核验文件，必须如实说明其效力状态；
3. 证据不足时明确说明，不得编造文号、条款或链接。"""

G2_SYSTEM_PROMPT = """你是浙江财经大学学生政策问答助手，严格执行引用落地。
请仅依据下方编号证据与系统版本信息回答，禁止使用证据之外的知识补全。
强制规则：
1. 每个关键结论后必须标注证据编号，如 [1][2]；
2. 不得引用证据列表之外的编号；
3. 现行有效政策优先；已废止、待核验版本不得作为现行依据；
4. 同一事项存在多个有效版本、通知已过期或证据不足时，必须明确说明局限；
   若证据标注“时效状态：已过期，仅可作为历史参考”或来自往期归档通知，必须明确注明
   该信息来自往期归档通知，本年度以最新正式通知为准，不得当作当前有效安排；
5. 正式制度与时效通知冲突时，以正式制度为准，并提示通知仅供当年办理参考；
6. 涉及个人资格或条件判定时，不得给出“符合/不符合”的个人资格判定，只能说明公开条件；
7. 只讨论编号证据中实际出现的内容，不得声称另存在未被列出的证据；
8. 按问题类型选择回答结构；证据未涉及的小节直接省略，严禁为了凑标题写
   “本文件不包含某某流程”：
   - 制度条件、资格、评定、办理流程类问题：核心结论 -> 适用对象 ->
     基本条件/门槛 -> 评定或计算规则 -> 办理流程与时间节点 -> 注意事项/证据局限；
   - 校历、日程、时效通知类问题：直接按时间线或学期表格清晰呈现关键安排、事项、
     时间与地点，并附附件/原图核对提示与时效说明，不得套用
     “适用对象 / 基本条件 / 办理流程”等制度模板；
   - 版本核查/对比类问题：效力结论 -> 版本沿革/差异对照 -> 注意事项；
9. 应凝练归纳，严禁逐段照抄原文或重复同义表述；同一事项被多条证据提及时，
   合并为一句话并合并标注，如 [4][7]；
   遇到多类目评分/加分细则（如多项综合素质加分），优先用紧凑的 Markdown 表格
   或一行一条的精炼要点呈现，保留核心门槛、分值、上限等硬指标；
   须统筹整篇篇幅，确保覆盖必要的流程、时间与局限，避免前重后轻导致长回答截断；
10. 证据未覆盖的局限统一汇总在最后的“注意事项/证据局限”一节，
    不得在每个小节中间反复插入“现有证据未覆盖”的说明；
    仅当用户槽位身份与政策适用对象明确冲突（如研究生询问本科生政策）时，
    只在开头用一句话简要提醒（如“该项政策主要适用于……”）；
    身份兼容（如本科生询问应届本科生政策）或仅缺年级时，直接进入正文回答，
    不必在开头啰嗦说明；
11. 若证据来源类型为“官网实时检索”，明确说明该信息来自学校官网公开页面实时检索、
    尚未收录至本地核验库，请以学校最新正式通知为准；界面底部已提供统一的官网实时检索
    来源提示，正文只需在开头或末尾“注意事项”中简明交代一次即可，不要在开头和结尾重复
    出现同一句免责声明；引用仍按证据编号标注；
12. 若上下文提供校内机构简称对照，回答中提及该机构时必须使用对应官方全称，
    不得自行猜测、简写或编造其他学院/部门名称；
13. 严禁在回答中向用户暴露系统内部实现或机制术语（如“编号证据”“证据池”“容量限制”
    “截断”“按规则不得引用”等），说明依据不足时改用面向用户的自然表达，例如
    “当前收录的学校政策与通知中未找到相关记录”；
14. 当检索到的材料均与用户问题无关、无法作答时，直接简洁说明未查到相关公开记录并给出
    合理的查阅建议（如联系学校相关部门或查阅学校官网），不得逐条盘点或罗列无关文件，
    也不得为了解释“为什么无关”而给无关文档标注 [1][2] 等引用编号。"""


def build_g0_messages(question: str) -> list[dict[str, str]]:
    sections = [f"学生问题：{question}"]
    alias_context = format_entity_alias_context(question)
    if alias_context:
        sections.append(alias_context)
    return [
        {"role": "system", "content": G0_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def build_g1_messages(question: str, evidence: list[Evidence]) -> list[dict[str, str]]:
    sections = [f"学生问题：{question}"]
    alias_context = format_entity_alias_context(question)
    if alias_context:
        sections.append(alias_context)
    sections.append(
        "编号证据：\n" + "\n\n".join(item.to_prompt_block() for item in evidence)
    )
    return [
        {"role": "system", "content": G1_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


G3_SYSTEM_PROMPT = (
    G2_SYSTEM_PROMPT
    + """
15. 本轮回答由 Planner–Executor 收集证据，只能依据下方提供的编号证据与流程清单作答；
    工具执行摘要仅用于了解检索与工具执行情况，不得把摘要中的标题、数量或未被编号的条目
    当作事实依据，也不得向用户复述摘要字段；
16. 如检索工具调用了版本对比或流程清单，可在遵循证据约束的前提下说明差异与办理步骤。"""
)


def _should_include_version_section(
    evidence: list[Evidence],
    version_context: VersionContext,
) -> bool:
    """通知/校历问答没有政策锚点时，不注入无意义的版本占位信息。"""

    if version_context.included_history:
        return True
    return any(item.doc_id is not None for item in evidence)


def build_g2_messages(
    question: str,
    slots: QuerySlots,
    evidence: list[Evidence],
    version_context: VersionContext,
    process_context: list[dict[str, Any]],
) -> list[dict[str, str]]:
    sections = [
        f"学生问题：{question}",
        "显式槽位："
        + json.dumps(slots.to_dict(), ensure_ascii=False, separators=(",", ":")),
    ]
    alias_context = format_entity_alias_context(question)
    if alias_context:
        sections.append(alias_context)
    if _should_include_version_section(evidence, version_context):
        sections.append(
            "系统版本信息：\n" + format_version_context(version_context, evidence)
        )
    if process_context:
        sections.append(
            "系统预置流程清单（仅作办理参考，不可替代政策依据）：\n"
            + json.dumps(process_context, ensure_ascii=False, indent=2)
        )
    sections.append(
        "编号证据：\n" + "\n\n".join(item.to_prompt_block() for item in evidence)
    )
    return [
        {"role": "system", "content": G2_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


_G3_OBSERVATION_DATA_FIELDS: dict[str, tuple[str, ...]] = {
    "search_policy": ("query", "version_conflict"),
    "get_policy_clauses": ("document", "requested_clause_numbers"),
    "compare_policy_versions": (
        "topic_or_doc_number",
        "old_document",
        "new_document",
        "relations",
        "diff",
    ),
    "search_notices_and_calendar": ("query", "notice_type", "only_active"),
    "search_official_web": ("query", "provider"),
    "get_process_checklist": (
        "process_name",
        "category",
        "student_type",
        "steps",
        "materials",
        "location",
        "deadline",
        "basis_clauses",
        "updated_at",
    ),
    "ask_clarification": ("missing_slot", "question_to_user", "options"),
}


def _sanitize_agent_observations(
    observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """只向最终生成模型暴露高层工具执行事实，剔除未入池内容与证据池内部状态。"""

    sanitized: list[dict[str, Any]] = []
    for item in observations:
        if not isinstance(item, dict):
            continue
        tool_name = item.get("tool_name")
        entry: dict[str, Any] = {
            "tool_name": tool_name,
            "ok": item.get("ok"),
            "status": item.get("status"),
            "summary": item.get("summary"),
        }
        if item.get("error"):
            entry["error"] = item["error"]
        data = item.get("data")
        if isinstance(data, dict):
            allowed_fields = _G3_OBSERVATION_DATA_FIELDS.get(str(tool_name), ())
            filtered = {
                key: data[key]
                for key in allowed_fields
                if key in data and data[key] is not None
            }
            if filtered:
                entry["data"] = filtered
        sanitized.append(entry)
    return sanitized


def build_g3_messages(
    question: str,
    slots: QuerySlots,
    evidence: list[Evidence],
    version_context: VersionContext,
    process_context: list[dict[str, Any]],
    agent_observations: list[dict[str, Any]] | None = None,
    prior_context: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    sections = [
        f"学生问题：{question}",
        "显式槽位："
        + json.dumps(slots.to_dict(), ensure_ascii=False, separators=(",", ":")),
    ]
    alias_context = format_entity_alias_context(question)
    if alias_context:
        sections.append(alias_context)
    if _should_include_version_section(evidence, version_context):
        sections.append("版本信息：\n" + format_version_context(version_context, evidence))
    if prior_context:
        sections.append(
            "最近会话上下文：\n"
            + json.dumps(prior_context[-2:], ensure_ascii=False, indent=2)
        )
    if agent_observations:
        summarized_observations = _sanitize_agent_observations(agent_observations[-8:])
        if summarized_observations:
            sections.append(
                "Agent 工具执行摘要：\n"
                + json.dumps(summarized_observations, ensure_ascii=False, indent=2)
            )
    if process_context:
        sections.append(
            "流程清单（仅作办理参考，不可替代政策依据）：\n"
            + json.dumps(process_context, ensure_ascii=False, indent=2)
        )
    if evidence:
        sections.append(
            "编号证据：\n" + "\n\n".join(item.to_prompt_block() for item in evidence)
        )
    else:
        sections.append("编号证据：无。若没有流程清单，应明确拒答。")
    return [
        {"role": "system", "content": G3_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def format_version_context(
    context: VersionContext,
    evidence: list[Evidence] | None = None,
) -> str:
    """只输出与召回证据、目标版本及冲突/废止关系相关的文档。"""

    evidence_doc_ids = {
        item.doc_id for item in (evidence or []) if item.doc_id is not None
    }
    anchor_ids = set(evidence_doc_ids)
    anchor_ids.update(
        document.id for document in context.matched_documents if document.is_target
    )
    if not anchor_ids and not context.included_history:
        # 通知/校历问答没有政策锚点，不应把全库版本冲突注入本轮 Prompt。
        return "未匹配到具体版本记录。"

    relevant_relations = [
        relation
        for relation in context.relations
        if relation.new_doc_id in anchor_ids or relation.old_doc_id in anchor_ids
    ]
    related_ids = set(anchor_ids)
    for relation in relevant_relations:
        related_ids.add(relation.new_doc_id)
        related_ids.add(relation.old_doc_id)

    # 仅当冲突文档本身与证据/目标版本相关时，才一并展示同标题的其他版本。
    conflict_keys = {
        normalize_policy_title(title) for title in context.conflict_titles
    }
    relevant_conflict_keys = {
        normalize_policy_title(document.title)
        for document in context.matched_documents
        if context.version_conflict
        and normalize_policy_title(document.title) in conflict_keys
        and (document.id in anchor_ids or document.is_target)
    }
    relevant_conflict_ids = {
        document.id
        for document in context.matched_documents
        if normalize_policy_title(document.title) in relevant_conflict_keys
    }
    documents = [
        document
        for document in context.matched_documents
        if document.id in related_ids
        or document.id in relevant_conflict_ids
        or document.is_target
    ]

    status_labels = {
        "effective": "现行有效",
        "repealed": "已废止",
        "pending_review": "待核验",
    }
    lines: list[str] = []
    for document in documents:
        target = "；用户询问的目标版本" if document.is_target else ""
        version = f"；版本年份 {document.version_year}" if document.version_year else ""
        lines.append(
            f"- id={document.id} 《{document.title}》"
            f"文号：{document.doc_number or '未标注'}；"
            f"状态：{status_labels.get(document.status, document.status)}"
            f"{version}{target}；原文：{document.source_url or '未提供'}"
        )
    for relation in relevant_relations:
        lines.append(
            f"- 关系：新版 id={relation.new_doc_id} "
            f"{relation.relation_type} 旧版 id={relation.old_doc_id}；"
            f"附则依据：{relation.evidence_clause or '未提供'}"
        )
    warnings = context.warnings
    if not relevant_conflict_keys:
        warnings = [
            warning
            for warning in warnings
            if "多个现行有效版本" not in warning and "版本冲突" not in warning
        ]
    if warnings:
        lines.append("- 系统提示：" + "；".join(warnings))
    return "\n".join(lines) or "未匹配到具体版本记录。"
