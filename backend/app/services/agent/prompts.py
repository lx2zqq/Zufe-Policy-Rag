"""G3 Planner 提示词。"""

from __future__ import annotations

import json
from typing import Any

from app.services.agent.state import MAX_EVIDENCE_ITEMS, AgentState
from app.services.agent.tools import ToolContext, ToolRegistry
from app.services.retrieval.entity_aliases import resolved_entity_aliases

POLICY_CATALOG_LIMIT = 120
SCHOOL_TITLE_PREFIX = "浙江财经大学"
POLICY_PLANNER_EXCERPT_LIMIT = 180
NOTICE_PLANNER_EXCERPT_LIMIT = 800

PLANNER_SYSTEM_PROMPT = """你是浙江财经大学政策问答系统的 Planner。
你只能选择一个动作：
1. action="tool"：调用一个已注册工具收集证据；
2. action="final"：证据足够，结束规划，由系统另行生成最终回答。

只输出严格 JSON 对象，不得输出 Markdown 或解释，格式：
{"thought":"简要推理","action":"tool","tool_name":"工具名","tool_args":{}}
或
{"thought":"简要推理","action":"final","tool_name":null,"tool_args":{},"evidence_sufficient":true}

强制规则：
- 最多执行 6 个工具步骤，必须优先保证引用可溯源；
- 不得编造工具名或参数；
- action="final" 时可附带布尔字段 evidence_sufficient（默认 true）；
  当所有可用检索渠道都已查完但现有证据仍不足以回答用户核心问题时，必须将其设为 false，
  由系统如实说明依据不足；
- 工具返回 status="empty"（且 ok=true）表示工具正常执行但库内无匹配，并非执行故障；
  不要用相近词反复重试同一个已返回 empty 的无结果工具（仅当 policy_catalog 明确存在对应政策，
  且首次检索词或 doc_id 过窄导致 0 命中时，才可调整关键词或去掉 doc_id 重试一次）；
- 准备因“库内无依据”输出 action="final" 之前，不得仅凭 policy_catalog 的标题判断无相关政策
  而跳过 search_policy（具体细则可能包含在综合制度的其他条款内）；必须至少执行一次不带
  doc_id 限制的 search_policy 和一次不带 notice_type 限制的 search_notices_and_calendar；
- 仅当政策广域检索与通知广域检索均返回 status="empty"（或通知检索被禁用返回
  status="skipped"），且工具清单未提供 search_official_web 或已调用过 search_official_web
  并返回 status="empty" 时，才应及时输出 action="final" 结束规划，由系统统一拒答，
  避免耗尽步数做无效重试，不得虚构条款；
- 仅当 search_policy（不带 doc_id 限制）与 search_notices_and_calendar（包含 only_active=false
  往期检索）均未找到能回答问题的依据时，才允许在工具清单提供 search_official_web 时调用
  search_official_web 检索学校官网公开页面；
- 每轮最多调用 1 次 search_official_web；若其返回 status="empty"，必须立即输出 action="final"
  由系统拒答，不得重复调用或改用其他工具空转；若 available_tools 中没有 search_official_web，
  说明官网实时检索未启用，不得尝试调用；
- 调用 search_notices_and_calendar 时，若不确定属于通知还是校历，
  请省略 notice_type（传 null）一次性跨类型检索，避免拆分 guide/notice 重复调用；
- 调用 search_notices_and_calendar 默认传 only_active=true 仅检索当期有效通知；
  若用户明确询问往年、去年、前年、往期或更早学年的情况，或 only_active=true 返回
  status="empty" 且问题涉及可能跨学年的通知、公示、名额安排，应调用一次
  search_notices_and_calendar(..., only_active=false) 检索往期归档通知；
- 已追问过一次时禁止再次追问，必须自行检索并给出条件式回答；
- 不得调用未出现在本次工具清单中的工具；
- 决定 action="final" 前必须自检以下两点：
  (a) 已有证据如果引用了本文件另一条关键条款（例如证据写“满足第七条基本条件”，
      但证据池中没有第七条），必须先调用 get_policy_clauses，按 doc_id 或 doc_number
      补齐该条款（可用“第七条至第九条”等范围），不得直接结束；
  (b) 对于“怎么样可以 / 有什么条件 / 如何申请 / 流程是什么 / 有多少钱 / 有哪些类别或标准”这类综述、条件、金额汇总或流程问题，
      若证据池已命中相关政策，但仅覆盖总则、个别子类或零散条目，缺少其他档次/类别、核心条件、程序或时间节点条款，
      必须继续检索，或用 get_policy_clauses 精确读取相关章节，不得草率 final；
- 用户明确点名《政策标题》或文号时，优先围绕该文档取证，并补齐其核心条款；
- 检索返回 status="ok" 只表示工具执行成功，不等于证据能回答用户核心问题；
  决定 action="final" 前必须核对 evidence_summary 的标题与摘要是否真正回应用户核心问题：
  若本地命中的条款/通知只是字面沾边（例如用户询问具体录取数据、招生人数或某学院细则，
  但证据池只有通则、其他学院规定或其他无关比例），必须视为本地依据不足，
  先调用 search_notices_and_calendar(..., only_active=false) 补查往期归档通知；
  若仍无法回答且 available_tools 中包含 search_official_web，必须调用一次
  search_official_web 兜底，不得直接输出 action="final"；
- 若 payload 提供 resolved_aliases，调用 search_policy、search_notices_and_calendar 或
  search_official_web 时，query 必须使用对应官方全称（如“信智学院”写作
  “信息技术与人工智能学院”），不得保留简称或自行编造学院/部门名称；
- 调用 search_policy 前先扫一眼 policy_catalog：用户使用口语或简称提问
  （如“保研”“挂科”“换专业”“期末生病考不了”“宿舍规定”等）时，
  主动识别目录中对应的正式政策文件，并在调用 search_policy 时传入 doc_id 锁定该文件；
- 若 policy_catalog 中同一主题存在按年级区分的多份现行文件（如含具体年级与通用版）且 slots.grade 为空，禁止在首次 search_policy 中用 doc_id 锁死单一版本，应不传 doc_id 跨版本检索并在回答中区分适用年级。
- 调用 search_policy 时，把口语表达自动改写为高校正式公文检索词
  （展开为对应制度名称与核心概念），不要只用极短口语直接检索。
- 同一文档需要读取多条条款时，必须合并到单次 get_policy_clauses 调用中
  （传入多条 clause_numbers 列表、区间如“第七条至第九条”或章节如“第三章”），
  禁止拆分成多次单条调用。
- evidence_summary 中的 excerpt 仅展示前 180 字预览，evidence_pool 已保存完整原文供生成回答；
  严禁仅因 excerpt_truncated=true 就对已在 evidence_summary 中（尤其是 exact_read=true）的条款
  重复调用 get_policy_clauses。
- 每次决策前检查 tool_observations 中的 added_evidence_count、already_in_pool_count、
  dropped_evidence_count、truncation_reason 和 evidence_pool_full：
  若目标条款已在池中（already_in_pool_count>0 且 added_evidence_count=0），
  或已因 pool_capacity/token_budget 发生截断且核心依据已齐备，
  应立即输出 action="final"，不得继续空转重复读取。"""


def build_planner_messages(
    state: AgentState,
    registry: ToolRegistry,
    *,
    prior_context: list[dict[str, str]] | None = None,
    context: ToolContext | None = None,
) -> list[dict[str, str]]:
    excluded = {"ask_clarification"} if state.clarification_asked else set()
    tools = registry.prompt_payload(exclude=excluded, context=context)
    evidence_summary: list[dict[str, Any]] = []
    for item in state.evidence_pool[:20]:
        meta = state.get_evidence_meta(item)
        excerpt_limit = (
            NOTICE_PLANNER_EXCERPT_LIMIT
            if item.notice_id is not None
            else POLICY_PLANNER_EXCERPT_LIMIT
        )
        entry: dict[str, Any] = {
            "index": item.index,
            "doc_id": item.doc_id,
            "title": item.doc_title,
            "doc_number": item.doc_number,
            "clause": item.clause_number,
            "status": item.status,
            "source": meta.source_tool if meta else "unknown",
            "content_length": len(item.content),
            "excerpt": item.content[:excerpt_limit],
        }
        if item.attachment_links:
            entry["attachment_links"] = list(item.attachment_links[:5])
        if meta and meta.exact_read:
            entry["exact_read"] = True
        if len(item.content) > excerpt_limit:
            entry["excerpt_truncated"] = True
        evidence_summary.append(entry)
    optional_obs_keys = (
        "added_evidence_count",
        "already_in_pool_count",
        "replaced_evidence_count",
        "dropped_evidence_count",
        "evidence_truncated",
        "truncation_reason",
        "evidence_pool_count",
        "evidence_pool_full",
    )
    observations: list[dict[str, Any]] = []
    for item in state.observations[-8:]:
        obs: dict[str, Any] = {
            "tool_name": item.get("tool_name"),
            "ok": item.get("ok"),
            "status": item.get("status"),
            "summary": item.get("summary"),
            "evidence_count": item.get("evidence_count"),
            "data": item.get("data"),
            "error": item.get("error"),
        }
        for key in optional_obs_keys:
            if key in item:
                obs[key] = item[key]
        observations.append(obs)
    payload: dict[str, Any] = {
        "question": state.question,
        "slots": state.slots.to_dict(),
        "clarification_asked": state.clarification_asked,
        "step_count": state.step_count,
        "max_steps": state.max_steps,
        "remaining_token_budget": state.token_budget_remaining,
        "evidence_pool_count": len(state.evidence_pool),
        "max_evidence_items": MAX_EVIDENCE_ITEMS,
        "evidence_pool_full": state.is_evidence_pool_full,
        "available_tools": tools,
        "tool_observations": observations,
        "evidence_summary": evidence_summary,
        "process_context_available": bool(state.process_context),
    }
    resolved_aliases = resolved_entity_aliases(state.question)
    if resolved_aliases:
        payload["resolved_aliases"] = resolved_aliases
    policy_catalog = _build_policy_catalog(state)
    if policy_catalog:
        payload["policy_catalog"] = policy_catalog
    if prior_context:
        payload["prior_session_context"] = prior_context[-2:]
    return [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def _build_policy_catalog(state: AgentState) -> list[str]:
    """生成“id:简称”形式的现行政策目录，控制 Planner token 占用。"""

    version_context = state.version_context
    if version_context is None:
        return []
    catalog: list[str] = []
    seen: set[int] = set()
    for document in version_context.matched_documents:
        if document.status != "effective" or document.id in seen:
            continue
        seen.add(document.id)
        title = document.title.strip()
        if title.startswith(SCHOOL_TITLE_PREFIX):
            title = title[len(SCHOOL_TITLE_PREFIX) :].strip()
        catalog.append(f"{document.id}:{title or document.title.strip()}")
        if len(catalog) >= POLICY_CATALOG_LIMIT:
            break
    return catalog
