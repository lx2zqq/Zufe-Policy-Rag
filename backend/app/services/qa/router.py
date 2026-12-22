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
# 具体奖助子类精确匹配：仅询问单一子类金额/条件时仍保留在 G2 快路径。
_SPECIFIC_AWARD_SUBTYPE_RE = re.compile(
    r"国家奖学金|国奖|省政府奖学金|省奖|国家励志奖学金|励志奖学金|"
    r"文华奖学金|优秀学生(?:一|二|三)?等奖学金|优秀学生奖学金|"
    r"[一二三特]等奖学金|[一二三特]等奖|单项奖学金|专项奖学金|创业奖学金|"
    r"出国(?:（境）|\(境\)|境)?奖助学金|"
    r"攻读(?:国内|国（境）外|国\(境\)外)?名校研究生奖学金|名校研究生奖学金|"
    r"国际语言能力提升奖学金|语言能力提升奖学金|"
    r"社会奖学金|学业奖学金|励学奖学金|国家助学金|新生奖学金"
)
# 显式跨类别/多档次汇总问法（不包含“分别”，避免误伤单一奖学金的名额与金额并问）。
_EXPLICIT_SUMMARY_RE = re.compile(
    r"(?:各类|各种|所有|全部).{0,6}(?:奖学金|助学金|奖助学金|补助|资助|补贴|津贴|标准|金额|额度|条件|规定)"
    r"|汇总|一览|都有哪些"
    r"|(?:有哪些|有什么)\s*(?:种类|类别|档次|等级|类型|奖学金|助学金|奖助学金|补助|资助|补贴|津贴)"
    r"|(?:奖学金|助学金|奖助学金|补助|资助|荣誉称号|违纪处分|处分).{0,6}"
    r"(?:有哪些|有什么(?:种类|类别|档次|等级|项目)|分(?:哪|为)?几(?:类|种|等|档))"
)
_BROAD_MULTI_CLAUSE_TOPICS = frozenset({"奖学金", "助学金", "奖助学金", "资助"})
_BROAD_FINANCIAL_TOPIC_RE = re.compile(r"奖学金|助学金|奖助学金|困难补助|资助|补助")
_AMOUNT_OR_TIER_RE = re.compile(
    r"多少钱|多少|金额|额度|奖金|发多少|能拿多少|拿多少|几等|档次|等级|标准|比例"
)
_SPARSE_COMPREHENSIVE_RE = re.compile(
    r"怎么样|怎么|如何|条件|要求|资格|评定|评审|认定|有哪些|有什么|"
    r"规定|规则|办法|后果|影响|处分|多少钱|金额|额度|几等|档次|等级|种类|类别"
)
_NARROW_FACT_RE = re.compile(
    r"截止(?:日期|时间)|哪一天|哪天|几号|什么时候|营业时间|举办日期|"
    r"电话|地点|在哪里|占比|比例是多少|不超过多少|多少分|几分|几天|几日|几次|"
    r"多少份|费用是多少|收费标准"
)
# 校情招生录取统计通常不在本地政策库覆盖范围，开启官网检索时交由 Agent 综合判断。
_ADMISSION_STATS_KEYWORDS = (
    "招生情况",
    "招生人数",
    "录取人数",
    "录取分数",
    "分数线",
    "投档线",
    "招生数据",
)

DEFAULT_G2_REASON = "未命中复杂定位信号，默认走 G2 快路径"
ROUTE_STANDARD_SUMMARY = "常规政策与通知查询，使用标准检索"
ROUTE_ESCALATED_SUMMARY = "首次检索未命中足够依据，已自动切换深度检索重查"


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


def format_route_display_summary(decision: RouteDecision) -> str:
    """生成面向展示的自然中文路由说明，不包含内部模式代号与工具名。"""

    if decision.escalated_from_g2:
        return ROUTE_ESCALATED_SUMMARY
    if decision.target_mode == "G2":
        return ROUTE_STANDARD_SUMMARY

    joined = " ".join(decision.reasons)
    parts: list[str] = []

    has_version_compare = "版本差异对比" in joined
    has_clause = "精确条款" in joined
    has_multi_doc = "书名号政策文件" in joined or "多文件对比" in joined
    if has_version_compare and (has_clause or has_multi_doc):
        parts.append("涉及跨版本对比与条款精确定位")
    elif has_version_compare:
        parts.append("涉及跨版本对比或修订沿革")
    elif has_clause:
        parts.append("涉及条款与原文精确定位")
    elif has_multi_doc:
        parts.append("涉及多份政策交叉核对")

    if "办事流程" in joined:
        parts.append("需要核对办事流程清单")
    if "多轮对话" in joined:
        parts.append("结合多轮上下文重新定位")
    if "跨条款汇总" in joined or "宽泛" in joined:
        parts.append("涉及多条款汇总与全面核对")
    if "身份槽位" in joined or "本科/研究生分版" in joined:
        parts.append("需要确认学生身份")
    if "往期通知与官网" in joined:
        parts.append("涉及往年或近期历史信息查询")
    if "招生录取统计" in joined:
        parts.append("涉及招生录取统计数据查询")

    if not parts:
        return "涉及复杂政策定位，启用深度检索"
    if parts == ["需要确认学生身份"]:
        return "需要确认学生身份后检索"
    return "，".join(parts) + "，启用深度检索"


def route_query(
    question: str,
    slots: QuerySlots,
    *,
    prior_context: list[dict[str, str]] | None = None,
    clarification_asked: bool = False,
    web_search_available: bool = False,
) -> RouteDecision:
    """根据意图、文本特征、多轮上下文与身份槽位做确定性路由。

    web_search_available 仅在官网实时检索可用时生效；离线评测或禁用场景保持原有策略，
    避免历史通知与校情统计类问题被本地弱相关命中截断。
    """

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
    if is_broad_summary_query(text, slots):
        reasons.append("宽泛或跨条款汇总类问法，需目录锁定与多条款补读")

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

    if web_search_available and slots.include_historical_notices:
        reasons.append("明确询问往年或近年情况，需结合往期通知与官网信息核对")
    if web_search_available and any(
        keyword in text for keyword in _ADMISSION_STATS_KEYWORDS
    ):
        reasons.append("包含招生录取统计数据查询特征，需结合官网信息核对")

    if reasons:
        return RouteDecision(target_mode="G3", reasons=reasons)
    return RouteDecision(target_mode="G2", reasons=[DEFAULT_G2_REASON])


def is_broad_summary_query(question: str, slots: QuerySlots) -> bool:
    """识别未指定具体子类、易跨越长文档多条款的宽泛/金额/类别汇总问法。"""

    if slots.intent != "policy_qa":
        return False
    text = (question or "").strip()
    if not text or _SPECIFIC_AWARD_SUBTYPE_RE.search(text):
        return False
    if _EXPLICIT_SUMMARY_RE.search(text):
        return True
    has_broad_topic = (
        slots.policy_topic in _BROAD_MULTI_CLAUSE_TOPICS
        or bool(_BROAD_FINANCIAL_TOPIC_RE.search(text))
    )
    return has_broad_topic and bool(_AMOUNT_OR_TIER_RE.search(text))


def is_sparse_comprehensive_question(question: str, slots: QuerySlots) -> bool:
    """判断问题是否具有宽泛/条件/综述特征，供 G2 稀疏命中时决定是否升级 G3。"""

    if slots.intent != "policy_qa":
        return False
    text = (question or "").strip()
    if not text or _CLAUSE_RE.search(text):
        return False
    if _NARROW_FACT_RE.search(text) or _SPECIFIC_AWARD_SUBTYPE_RE.search(text):
        return False
    return bool(_SPARSE_COMPREHENSIVE_RE.search(text))


def _has_identity_sensitive_topic(text: str, policy_topic: str | None) -> bool:
    if policy_topic in _IDENTITY_SENSITIVE_TOPICS:
        return True
    return any(keyword in text for keyword in _IDENTITY_SENSITIVE_KEYWORDS)
