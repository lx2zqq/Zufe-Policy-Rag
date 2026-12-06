"""轻量确定性路由器：零额外 LLM 调用，默认 G2，复杂定位走 G3。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.services.retrieval.types import QuerySlots

RouteTarget = Literal["G2", "G3"]

_TITLE_RE = re.compile(r"《[^》]+》")
_CLAUSE_RE = re.compile(r"第\s*[一二三四五六七八九十百0-9]+\s*条")
_REFERENCE_RE = re.compile(
    r"那|这个|上述|前面|呢|硕士呢|博士呢|本科呢",
)
# 多文件对比、叠加推导或冲突判断，单条检索难以稳定覆盖。
_MULTI_FILE_HINTS = (
    "区别",
    "对比",
    "差异",
    "同时满足",
    "兼得",
    "冲突",
    "哪份文件",
)
# 同时存在本科/研究生分版的高频主题；身份缺失时应交由 G3 决定追问或目录锁定。
_IDENTITY_SENSITIVE_TOPICS = frozenset({"奖学金", "奖助学金", "推免", "学籍"})
_IDENTITY_SENSITIVE_KEYWORDS = (
    "奖学金",
    "奖助学金",
    "推免",
    "保研",
    "学籍",
    "培养",
    "毕业",
)
_SHORT_QUESTION_MAX_CHARS = 24

DEFAULT_G2_REASON = "未命中复杂定位信号，默认走 G2 快路径"


@dataclass(slots=True)
class RouteDecision:
    """前置路由结果；升级 G3 时保留初始目标并标记 escalated_from_g2。"""

    target_mode: RouteTarget
    reasons: list[str] = field(default_factory=list)
    escalated_from_g2: bool = False

    def to_trace(self) -> dict[str, Any]:
        return {
            "target_mode": self.target_mode,
            "reasons": list(self.reasons),
            "escalated_from_g2": self.escalated_from_g2,
        }


def route_query(
    question: str,
    slots: QuerySlots,
    *,
    prior_context: list[dict[str, str]] | None = None,
    clarification_asked: bool = False,
) -> RouteDecision:
    """根据意图、文本特征、多轮上下文与身份槽位做确定性路由。"""

    text = (question or "").strip()
    reasons: list[str] = []

    if slots.intent == "version_compare":
        reasons.append("版本差异对比或修订沿革意图，需要 compare_policy_versions")
    if slots.intent == "process_query":
        reasons.append("结构化办事流程清单核对意图，需要 get_process_checklist")

    title_count = len(_TITLE_RE.findall(text))
    if title_count >= 2:
        reasons.append(f"问题涉及 {title_count} 份书名号政策文件，需跨文件定位")
    if _CLAUSE_RE.search(text) or "原文" in text or "逐条" in text:
        reasons.append("包含精确条款/原文定位特征，需条款级检索与核对")
    if any(hint in text for hint in _MULTI_FILE_HINTS):
        reasons.append("包含多文件对比或叠加推导特征，需跨政策交叉核对")

    if prior_context and (
        len(re.sub(r"\s+", "", text)) <= _SHORT_QUESTION_MAX_CHARS
        or _REFERENCE_RE.search(text)
    ):
        reasons.append("多轮对话存在指代或追问延续，需结合上下文重新定位")

    if (
        slots.student_type is None
        and not clarification_asked
        and _has_identity_sensitive_topic(text, slots.policy_topic)
    ):
        reasons.append("身份槽位缺失且主题存在本科/研究生分版，需 G3 决策追问或目录锁定")

    if reasons:
        return RouteDecision(target_mode="G3", reasons=reasons)
    return RouteDecision(target_mode="G2", reasons=[DEFAULT_G2_REASON])


def _has_identity_sensitive_topic(text: str, policy_topic: str | None) -> bool:
    if policy_topic in _IDENTITY_SENSITIVE_TOPICS:
        return True
    return any(keyword in text for keyword in _IDENTITY_SENSITIVE_KEYWORDS)
