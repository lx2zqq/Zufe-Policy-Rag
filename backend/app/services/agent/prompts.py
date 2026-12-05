"""G3 Planner 提示词。"""

from __future__ import annotations

import json
from typing import Any

from app.services.agent.state import AgentState
from app.services.agent.tools import ToolRegistry

PLANNER_SYSTEM_PROMPT = """你是浙江财经大学政策问答系统的 Planner。
你只能选择一个动作：
1. action="tool"：调用一个已注册工具收集证据；
2. action="final"：证据足够，结束规划，由系统另行生成最终回答。

只输出严格 JSON 对象，不得输出 Markdown 或解释，格式：
{"thought":"简要推理","action":"tool","tool_name":"工具名","tool_args":{}}
或
{"thought":"简要推理","action":"final","tool_name":null,"tool_args":{}}

强制规则：
- 最多执行 4 个工具步骤，必须优先保证引用可溯源；
- 不得编造工具名或参数；
- 工具无结果时可换工具或结束，不得虚构条款；
- 已追问过一次时禁止再次追问，必须自行检索并给出条件式回答；
- 不得调用未出现在本次工具清单中的工具；
- 决定 action="final" 前必须自检以下两点：
  (a) 已有证据如果引用了本文件另一条关键条款（例如证据写“满足第七条基本条件”，
      但证据池中没有第七条），必须先调用 get_policy_clauses，按 doc_id 或 doc_number
      补齐该条款（可用“第七条至第九条”等范围），不得直接结束；
  (b) 对于“怎么样可以 / 有什么条件 / 如何申请 / 流程是什么”这类综述、条件或流程问题，
      如果证据只覆盖总则、零散条目，缺少核心条件、程序或时间节点条款，必须继续检索，
      或用 get_policy_clauses 精确读取相关章节，不得草率 final；
- 用户明确点名《政策标题》或文号时，优先围绕该文档取证，并补齐其核心条款。"""


def build_planner_messages(
    state: AgentState,
    registry: ToolRegistry,
    *,
    prior_context: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    excluded = {"ask_clarification"} if state.clarification_asked else set()
    tools = registry.prompt_payload(exclude=excluded)
    evidence_summary = [
        {
            "index": item.index,
            "doc_id": item.doc_id,
            "title": item.doc_title,
            "doc_number": item.doc_number,
            "clause": item.clause_number,
            "status": item.status,
            "excerpt": item.content[:180],
        }
        for item in state.evidence_pool[:20]
    ]
    observations = [
        {
            "tool_name": item.get("tool_name"),
            "ok": item.get("ok"),
            "summary": item.get("summary"),
            "evidence_count": item.get("evidence_count"),
            "data": item.get("data"),
            "error": item.get("error"),
        }
        for item in state.observations[-8:]
    ]
    payload: dict[str, Any] = {
        "question": state.question,
        "slots": state.slots.to_dict(),
        "clarification_asked": state.clarification_asked,
        "step_count": state.step_count,
        "max_steps": state.max_steps,
        "remaining_token_budget": state.token_budget_remaining,
        "available_tools": tools,
        "tool_observations": observations,
        "evidence_summary": evidence_summary,
        "process_context_available": bool(state.process_context),
    }
    if prior_context:
        payload["prior_session_context"] = prior_context[-2:]
    return [
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]
