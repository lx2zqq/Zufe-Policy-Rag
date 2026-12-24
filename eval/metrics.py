"""G0–G3 与消融实验的离线指标、McNemar 检验与 Bootstrap 置信区间。

本模块只依赖 Python 标准库，便于在没有 numpy/scipy 的环境复现论文数据。
预测记录采用 JSONL 一行一题，关键字段：

- ``id`` / ``mode`` / ``category`` / ``is_answerable``
- ``answer`` / ``abstained``
- ``retrieved``: 按检索排序的证据，含 ``doc_id`` 或 ``notice_id``
- ``citations``: 回答实际引用的证据
- ``trace`` / ``agent_tools`` / ``latency_ms`` / ``prompt_tokens`` / ``completion_tokens``

指标口径在函数 docstring 中写明，汇总表使用同一口径。
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

CATEGORIES: tuple[str, ...] = (
    "事实题",
    "条件题",
    "流程题",
    "版本冲突题",
    "时效通知题",
    "不可回答题",
)
SOURCE_TYPES: tuple[str, ...] = ("正式政策", "时效通知", "办事指南", "校历", "无")
MODE_ORDER: tuple[str, ...] = ("G0", "G1", "G2", "G3", "AUTO", "A1", "A2", "A3")
RECALL_KS: tuple[int, ...] = (3, 5, 10)
MRR_KS: tuple[int, ...] = (3, 5, 10)
REFUSAL_HINTS: tuple[str, ...] = (
    "未在公开材料中找到",
    "无法回答",
    "不能回答",
    "没有足够证据",
    "未检索到",
    "无法确定",
    "无法提供",
    "暂无法回答",
)
PUNCTUATION_RE = re.compile(r"[\s　，。；：、（）()《》“”‘’\"'!?？,.;:\[\]【】\-—…·]+")
MARKDOWN_FORMAT_RE = re.compile(r"[*_`~#|]+")
CITATION_RE = re.compile(r"\[(\d{1,3})\]")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def normalize_text(text: str | None) -> str:
    """去除引用编号、Markdown 格式符、空白与常见标点，统一大小写。"""

    if not text:
        return ""
    cleaned = MARKDOWN_FORMAT_RE.sub("", CITATION_RE.sub("", text))
    return PUNCTUATION_RE.sub("", cleaned).lower()


def evidence_key(item: dict[str, Any]) -> tuple[str, int] | None:
    """将证据归一化为可比较的键：政策按 doc_id，通知按 notice_id。"""

    doc_id = item.get("doc_id")
    if doc_id is not None:
        return ("policy", int(doc_id))
    notice_id = item.get("notice_id")
    if notice_id is not None:
        return ("notice", int(notice_id))
    return None


def gold_keys(record: dict[str, Any]) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for doc_id in record.get("gold_doc_ids") or []:
        keys.add(("policy", int(doc_id)))
    for notice_id in record.get("gold_notice_ids") or []:
        keys.add(("notice", int(notice_id)))
    return keys


def retrieved_keys(prediction: dict[str, Any], limit: int | None = None) -> list[tuple[str, int]]:
    """按排名返回去重后的检索键；同一文档多个切片只计一次。"""

    seen: set[tuple[str, int]] = set()
    keys: list[tuple[str, int]] = []
    for item in prediction.get("retrieved") or []:
        key = evidence_key(item)
        if key is None or key in seen:
            continue
        seen.add(key)
        keys.append(key)
        if limit is not None and len(keys) >= limit:
            break
    return keys


def citation_keys(prediction: dict[str, Any]) -> list[tuple[str, int]]:
    seen: set[tuple[str, int]] = set()
    keys: list[tuple[str, int]] = []
    for item in prediction.get("citations") or []:
        key = evidence_key(item)
        if key is None or key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return keys


# ---------------------------------------------------------------------------
# 检索指标
# ---------------------------------------------------------------------------


def recall_at_k(prediction: dict[str, Any], record: dict[str, Any], k: int) -> float:
    """Recall@k：Top-k 命中的 gold 文档/通知占全部 gold 证据的比例。"""

    gold = gold_keys(record)
    if not gold:
        return 1.0
    retrieved = set(retrieved_keys(prediction, limit=k))
    return len(gold & retrieved) / len(gold)


def mrr_at_k(prediction: dict[str, Any], record: dict[str, Any], k: int) -> float:
    """MRR@k：第一个相关证据排名的倒数；未命中为 0。"""

    gold = gold_keys(record)
    if not gold:
        return 1.0
    for rank, key in enumerate(retrieved_keys(prediction, limit=k), start=1):
        if key in gold:
            return 1.0 / rank
    return 0.0


def evidence_coverage_at_k(
    prediction: dict[str, Any],
    record: dict[str, Any],
    k: int,
) -> float:
    """单题证据覆盖率：Top-k 覆盖的 gold 证据比例，与 Recall@k 同口径。"""

    return recall_at_k(prediction, record, k)


def multi_evidence_coverage_at_k(
    prediction: dict[str, Any],
    record: dict[str, Any],
    k: int,
) -> float:
    """多证据覆盖率：该题全部 gold 证据均出现在 Top-k 时记 1，否则记 0。"""

    gold = gold_keys(record)
    if not gold:
        return 1.0
    retrieved = set(retrieved_keys(prediction, limit=k))
    return 1.0 if gold <= retrieved else 0.0


# ---------------------------------------------------------------------------
# 回答与引用指标
# ---------------------------------------------------------------------------


def is_refusal(answer: str | None) -> bool:
    text = answer or ""
    return any(hint in text for hint in REFUSAL_HINTS)


def _matches_keyword_group(text: str, group: str) -> bool:
    alternatives = [item.strip() for item in group.split("|") if item.strip()]
    if not alternatives:
        return True
    return any(normalize_text(alternative) in text for alternative in alternatives)


def keyword_recall(text: str, groups: Sequence[str]) -> float:
    """每个 ``|`` 分隔组命中一个备选词即得分，返回命中组比例。"""

    if not groups:
        return 1.0
    normalized = normalize_text(text)
    matched = sum(1 for group in groups if _matches_keyword_group(normalized, group))
    return matched / len(groups)


def char_bigram_f1(reference: str, candidate: str) -> float:
    left = normalize_text(reference)
    right = normalize_text(candidate)
    if not left or not right:
        return 0.0
    left_grams = Counter(left[index : index + 2] for index in range(max(0, len(left) - 1)))
    right_grams = Counter(right[index : index + 2] for index in range(max(0, len(right) - 1)))
    overlap = sum((left_grams & right_grams).values())
    if overlap == 0:
        return 0.0
    precision = overlap / max(1, sum(right_grams.values()))
    recall = overlap / max(1, sum(left_grams.values()))
    return 2 * precision * recall / max(1e-9, precision + recall)


def matched_and_missing_keywords(
    answer: str | None,
    groups: Sequence[str],
) -> tuple[list[str], list[str]]:
    """按规则口径返回命中的关键词组与缺失的关键词组。"""

    if not groups:
        return [], []
    normalized = normalize_text(answer)
    matched: list[str] = []
    missing: list[str] = []
    for group in groups:
        if _matches_keyword_group(normalized, group):
            matched.append(group)
        else:
            missing.append(group)
    return matched, missing


def rule_answer_label(prediction: dict[str, Any], record: dict[str, Any]) -> str:
    """纯规则评分三分类：完全正确 / 部分正确 / 错误。"""

    if prediction.get("error"):
        return "错误"
    answer = prediction.get("answer") or ""
    if not record.get("is_answerable", True):
        abstained = bool(prediction.get("abstained")) or is_refusal(answer)
        return "完全正确" if abstained else "错误"
    if prediction.get("abstained") or not answer.strip():
        return "错误"
    groups = record.get("gold_keywords") or []
    if groups:
        recall = keyword_recall(answer, groups)
        if recall >= 1.0:
            return "完全正确"
        if recall >= 0.5:
            return "部分正确"
        return "错误"
    f1 = char_bigram_f1(record.get("gold_answer") or "", answer)
    if f1 >= 0.55:
        return "完全正确"
    if f1 >= 0.3:
        return "部分正确"
    return "错误"


def answer_label(prediction: dict[str, Any], record: dict[str, Any]) -> str:
    """回答三分类：完全正确 / 部分正确 / 错误；优先采用 LLM Judge 标签。"""

    if prediction.get("error"):
        return "错误"
    judge_label = prediction.get("judge_label")
    if judge_label in {"完全正确", "部分正确", "错误"}:
        return judge_label
    return rule_answer_label(prediction, record)


def answer_correct(prediction: dict[str, Any], record: dict[str, Any]) -> bool:
    """规则评分：仅“完全正确”计入配对正确率；部分正确按错误处理。"""

    return answer_label(prediction, record) == "完全正确"


def citation_markers(answer: str | None) -> set[int]:
    """提取回答正文中的 [n] 编号。"""

    return {int(match.group(1)) for match in CITATION_RE.finditer(answer or "")}


def invalid_citation_indices(prediction: dict[str, Any]) -> set[int]:
    """回答中无法映射到结构化引用的编号（A3 关闭引用校验时可能残留）。"""

    valid_indices = {int(item.get("index", 0)) for item in prediction.get("citations") or []}
    return citation_markers(prediction.get("answer")) - valid_indices


def citation_accuracy(prediction: dict[str, Any], record: dict[str, Any]) -> float | None:
    """引用准确率：有效且属于 gold 的引用 /（全部结构化引用 + 无效编号）。"""

    if not record.get("is_answerable", True):
        return None
    gold = gold_keys(record)
    if not gold:
        return None
    cited = citation_keys(prediction)
    invalid_count = len(invalid_citation_indices(prediction))
    denominator = len(cited) + invalid_count
    if denominator == 0:
        return 0.0
    return sum(1 for key in cited if key in gold) / denominator


def citation_coverage(prediction: dict[str, Any], record: dict[str, Any]) -> float | None:
    """引用覆盖率：回答引用的 gold 证据占该题 gold 证据的比例。"""

    if not record.get("is_answerable", True):
        return None
    gold = gold_keys(record)
    if not gold:
        return None
    cited = set(citation_keys(prediction))
    return len(gold & cited) / len(gold)


def source_type_accuracy(prediction: dict[str, Any], record: dict[str, Any]) -> float | None:
    """来源类型标注准确率：期望来源类型是否出现在引用（无引用时看检索）中。"""

    expected = record.get("expected_source_type")
    if expected in (None, "", "无"):
        return None
    items = prediction.get("citations") or prediction.get("retrieved") or []
    types = {item.get("source_type") for item in items if item.get("source_type")}
    return 1.0 if expected in types else 0.0


def expired_info_misused(prediction: dict[str, Any], record: dict[str, Any]) -> bool:
    """是否引用了不在 gold 证据中的过期通知。"""

    gold = gold_keys(record)
    for item in prediction.get("citations") or []:
        key = evidence_key(item)
        if key is not None and key not in gold and item.get("is_expired"):
            return True
    return False


def old_version_misused(prediction: dict[str, Any], record: dict[str, Any]) -> bool:
    """是否引用了 gold 之外的已废止政策，或命中数据集显式禁用文档。"""

    gold = gold_keys(record)
    forbidden = {("policy", int(doc_id)) for doc_id in record.get("forbidden_doc_ids") or []}
    for item in prediction.get("citations") or []:
        key = evidence_key(item)
        if key is None or key in gold:
            continue
        if key in forbidden:
            return True
        if key[0] == "policy" and item.get("status") == "repealed":
            return True
    return False


# ---------------------------------------------------------------------------
# Agent 与效率指标
# ---------------------------------------------------------------------------


def agent_tool_calls(prediction: dict[str, Any]) -> list[dict[str, Any]]:
    """从 trace 中提取工具调用；兼容直接给出的 ``agent_tools`` 列表。"""

    trace = prediction.get("trace") or {}
    steps = ((trace.get("agent") or {}).get("steps") or [])
    calls: list[dict[str, Any]] = []
    for step in steps:
        if step.get("tool_name") and step.get("phase") in {"tool", "clarification"}:
            calls.append(
                {
                    "tool_name": step.get("tool_name"),
                    "arguments": step.get("arguments") or {},
                }
            )
    if calls:
        return calls
    simplified = prediction.get("agent_tools") or []
    return [{"tool_name": name, "arguments": {}} for name in simplified if name]


def _subset_match(expected: dict[str, Any], actual: dict[str, Any]) -> bool:
    for key, value in expected.items():
        if key not in actual:
            return False
        actual_value = actual[key]
        if isinstance(value, str) and isinstance(actual_value, str):
            if normalize_text(value) != normalize_text(actual_value):
                return False
        elif actual_value != value:
            return False
    return True


def tool_metrics(
    predictions: Sequence[dict[str, Any]],
    records: Sequence[dict[str, Any]],
) -> dict[str, float | None]:
    """工具选择/参数准确率（需数据集可选 gold 字段）与冗余调用率。"""

    records_by_id = {record["id"]: record for record in records}
    top1_total = top1_hit = 0
    arg_total = arg_hit = 0
    total_calls = redundant_calls = 0

    for prediction in predictions:
        record = records_by_id.get(prediction.get("id"))
        if record is None:
            continue
        calls = agent_tool_calls(prediction)
        total_calls += len(calls)
        seen: set[tuple[str, str]] = set()
        for call in calls:
            signature = (str(call.get("tool_name")), repr(sorted(call.get("arguments", {}).items())))
            if signature in seen:
                redundant_calls += 1
            seen.add(signature)

        expected_tools = record.get("expected_tools") or []
        if expected_tools:
            # 只要该题声明了应选工具就进入分母；漏调工具按未命中计，避免跳过样本虚高。
            top1_total += 1
            if calls and calls[0].get("tool_name") == expected_tools[0]:
                top1_hit += 1

        expected_args = record.get("expected_tool_args") or {}
        if expected_args:
            for tool_name, args in expected_args.items():
                arg_total += 1
                matched = next(
                    (call for call in calls if call.get("tool_name") == tool_name),
                    None,
                )
                if matched and _subset_match(args, matched.get("arguments") or {}):
                    arg_hit += 1

    return {
        "tool_selection_accuracy": top1_hit / top1_total if top1_total else None,
        "tool_argument_accuracy": arg_hit / arg_total if arg_total else None,
        "redundant_call_rate": redundant_calls / total_calls if total_calls else 0.0,
    }


def percentile(values: Sequence[float], percent: float) -> float | None:
    """最近秩百分位，避免引入 numpy。"""

    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return float(ordered[index])


def latency_metrics(predictions: Sequence[dict[str, Any]]) -> dict[str, float | None]:
    latencies = [
        float(item["latency_ms"])
        for item in predictions
        if item.get("latency_ms") is not None
    ]
    tokens = [
        float((item.get("prompt_tokens") or 0) + (item.get("completion_tokens") or 0))
        for item in predictions
        if item.get("prompt_tokens") is not None or item.get("completion_tokens") is not None
    ]
    return {
        "avg_latency_ms": sum(latencies) / len(latencies) if latencies else None,
        "p95_latency_ms": percentile(latencies, 95),
        "avg_tokens": sum(tokens) / len(tokens) if tokens else None,
    }


# ---------------------------------------------------------------------------
# 统计检验
# ---------------------------------------------------------------------------


def mcnemar_exact(b: int, c: int) -> float:
    """McNemar 精确检验双侧 p 值：p = 2 * P(X <= min(b, c)), X ~ Bin(b+c, 0.5)。"""

    total = b + c
    if total == 0:
        return 1.0
    tail = sum(math.comb(total, index) for index in range(min(b, c) + 1)) / (2**total)
    return min(1.0, 2 * tail)


def mcnemar_test(
    predictions_a: Sequence[dict[str, Any]],
    predictions_b: Sequence[dict[str, Any]],
    records: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    records_by_id = {record["id"]: record for record in records}
    by_id_a = {item["id"]: item for item in predictions_a}
    by_id_b = {item["id"]: item for item in predictions_b}
    common = sorted(set(by_id_a) & set(by_id_b) & set(records_by_id))
    b = c = 0
    for question_id in common:
        correct_a = answer_correct(by_id_a[question_id], records_by_id[question_id])
        correct_b = answer_correct(by_id_b[question_id], records_by_id[question_id])
        if correct_a and not correct_b:
            b += 1
        elif correct_b and not correct_a:
            c += 1
    total = b + c
    # 连续性校正；b == c 时校正量为负，必须截断为 0，否则会得到非零统计量。
    statistic = ((max(0, abs(b - c) - 1) ** 2) / total) if total else 0.0
    return {
        "n_pairs": len(common),
        "b": b,
        "c": c,
        "statistic": statistic,
        "p_value": mcnemar_exact(b, c),
        "significant_0.05": mcnemar_exact(b, c) < 0.05,
    }


def bootstrap_ci(
    values: Sequence[float],
    *,
    samples: int = 1000,
    seed: int = 42,
    confidence: float = 0.95,
) -> dict[str, float | None]:
    """对题目级指标做 percentile Bootstrap，返回均值与置信区间。"""

    if not values:
        return {"mean": None, "ci_low": None, "ci_high": None, "n": 0}
    rng = random.Random(seed)
    count = len(values)
    means: list[float] = []
    for _ in range(max(1, samples)):
        means.append(sum(values[rng.randrange(count)] for _ in range(count)) / count)
    means.sort()
    alpha = (1 - confidence) / 2
    low_index = max(0, int(alpha * len(means)) - 1)
    high_index = min(len(means) - 1, int((1 - alpha) * len(means)))
    return {
        "mean": sum(values) / count,
        "ci_low": means[low_index],
        "ci_high": means[high_index],
        "n": count,
    }


def cohens_kappa(labels_a: Sequence[str], labels_b: Sequence[str]) -> dict[str, Any]:
    """Cohen's kappa：支持二分类与三分类标签。"""

    if len(labels_a) != len(labels_b):
        raise ValueError("两组标签数量必须一致")
    total = len(labels_a)
    if total == 0:
        return {
            "n": 0,
            "kappa": None,
            "observed_agreement": None,
            "expected_agreement": None,
            "labels": [],
            "confusion": {},
        }
    observed = sum(1 for left, right in zip(labels_a, labels_b, strict=True) if left == right) / total
    counts_a = Counter(labels_a)
    counts_b = Counter(labels_b)
    labels = sorted(set(labels_a) | set(labels_b))
    expected = sum((counts_a[label] / total) * (counts_b[label] / total) for label in labels)
    kappa = 1.0 if expected >= 1.0 else (observed - expected) / (1.0 - expected)
    confusion: dict[str, dict[str, int]] = defaultdict(dict)
    for left, right in zip(labels_a, labels_b, strict=True):
        confusion[left][right] = confusion[left].get(right, 0) + 1
    return {
        "n": total,
        "kappa": kappa,
        "observed_agreement": observed,
        "expected_agreement": expected,
        "labels": labels,
        "confusion": dict(confusion),
    }


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------


def _mean(values: Iterable[float | None]) -> float | None:
    filtered = [value for value in values if value is not None]
    return sum(filtered) / len(filtered) if filtered else None


def summarize_mode(
    predictions: Sequence[dict[str, Any]],
    records: Sequence[dict[str, Any]],
    *,
    bootstrap_samples: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    records_by_id = {record["id"]: record for record in records}
    pairs = [
        (prediction, records_by_id[prediction["id"]])
        for prediction in predictions
        if prediction.get("id") in records_by_id
    ]
    answerable = [(prediction, record) for prediction, record in pairs if record.get("is_answerable", True)]
    unanswerable = [
        (prediction, record) for prediction, record in pairs if not record.get("is_answerable", True)
    ]
    version_pairs = [(prediction, record) for prediction, record in pairs if record.get("category") == "版本冲突题"]
    notice_pairs = [
        (prediction, record) for prediction, record in pairs if record.get("category") == "时效通知题"
    ]
    old_status_pairs = [
        (prediction, record)
        for prediction, record in pairs
        if "old_version_status" in (record.get("tags") or [])
    ]
    # 不可回答题没有 gold 证据，不参与 Recall/MRR/覆盖率的均值，避免虚高。
    retrieval_pairs = [
        (prediction, record) for prediction, record in pairs if gold_keys(record)
    ]

    correctness = [answer_correct(prediction, record) for prediction, record in pairs]
    labels = [answer_label(prediction, record) for prediction, record in pairs]
    rule_labels = [rule_answer_label(prediction, record) for prediction, record in pairs]
    valid_judge_labels = {"完全正确", "部分正确", "错误"}
    judge_compared = [
        (prediction.get("judge_label"), rule_label)
        for (prediction, _), rule_label in zip(pairs, rule_labels, strict=True)
        if prediction.get("judge_label") in valid_judge_labels
    ]
    judge_disagreements = sum(
        1 for judge_label, rule_label in judge_compared if judge_label != rule_label
    )
    recall_values = {
        f"recall@{k}": [
            recall_at_k(prediction, record, k) for prediction, record in retrieval_pairs
        ]
        for k in RECALL_KS
    }
    mrr_values = {
        f"mrr@{k}": [
            mrr_at_k(prediction, record, k) for prediction, record in retrieval_pairs
        ]
        for k in MRR_KS
    }
    coverage_values = {
        f"evidence_coverage@{k}": [
            evidence_coverage_at_k(prediction, record, k)
            for prediction, record in retrieval_pairs
        ]
        for k in (3, 5)
    }
    multi_coverage_values = {
        f"multi_evidence_coverage@{k}": [
            multi_evidence_coverage_at_k(prediction, record, k)
            for prediction, record in retrieval_pairs
        ]
        for k in (3, 5)
    }

    citation_accuracy_values = [
        citation_accuracy(prediction, record) for prediction, record in answerable
    ]
    citation_coverage_values = [
        citation_coverage(prediction, record) for prediction, record in answerable
    ]
    source_type_values = [source_type_accuracy(prediction, record) for prediction, record in pairs]

    old_misuse = sum(old_version_misused(prediction, record) for prediction, record in version_pairs)
    version_correct = sum(
        answer_correct(prediction, record) and not old_version_misused(prediction, record)
        for prediction, record in version_pairs
    )
    old_status_correct = sum(
        answer_correct(prediction, record) for prediction, record in old_status_pairs
    )
    notice_hit = 0
    notice_denom = 0
    for prediction, record in notice_pairs:
        expected_notices = {("notice", int(item)) for item in record.get("gold_notice_ids") or []}
        if not expected_notices:
            continue
        notice_denom += 1
        retrieved = set(retrieved_keys(prediction, limit=10)) | set(citation_keys(prediction))
        if expected_notices & retrieved:
            notice_hit += 1

    abstention_correct = sum(
        bool(prediction.get("abstained")) or is_refusal(prediction.get("answer"))
        for prediction, _ in unanswerable
    )
    false_answers = len(unanswerable) - abstention_correct
    # 与 abstention_correct / answer_label 同口径：显式拒答话术也算误拒答。
    false_refusals = sum(
        bool(prediction.get("abstained")) or is_refusal(prediction.get("answer"))
        for prediction, _ in answerable
    )
    expired_misuse = sum(expired_info_misused(prediction, record) for prediction, record in pairs)

    metrics: dict[str, Any] = {
        "n": len(pairs),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "answer_accuracy": sum(correctness) / len(correctness) if correctness else None,
        "correct_count": sum(correctness),
        "full_correct_rate": labels.count("完全正确") / len(labels) if labels else None,
        "partial_correct_rate": labels.count("部分正确") / len(labels) if labels else None,
        "wrong_rate": labels.count("错误") / len(labels) if labels else None,
        "rule_full_correct_rate": (
            rule_labels.count("完全正确") / len(rule_labels) if rule_labels else None
        ),
        "rule_partial_correct_rate": (
            rule_labels.count("部分正确") / len(rule_labels) if rule_labels else None
        ),
        "rule_wrong_rate": (
            rule_labels.count("错误") / len(rule_labels) if rule_labels else None
        ),
        "judge_compared_count": len(judge_compared),
        "judge_rule_disagreement_count": judge_disagreements,
        "judge_rule_agreement_rate": (
            (len(judge_compared) - judge_disagreements) / len(judge_compared)
            if judge_compared
            else None
        ),
    }
    metrics.update({name: _mean(values) for name, values in recall_values.items()})
    metrics.update({name: _mean(values) for name, values in mrr_values.items()})
    metrics.update({name: _mean(values) for name, values in coverage_values.items()})
    metrics.update({name: _mean(values) for name, values in multi_coverage_values.items()})
    metrics.update(
        {
            "citation_accuracy": _mean(citation_accuracy_values),
            "citation_coverage": _mean(citation_coverage_values),
            "citation_answer_rate": _mean([1.0 if citation_keys(pred) else 0.0 for pred, _ in answerable]),
            "invalid_citation_rate": _mean(
                [1.0 if invalid_citation_indices(prediction) else 0.0 for prediction, _ in pairs]
            ),
            "old_version_misuse_rate": old_misuse / len(version_pairs) if version_pairs else None,
            "version_conflict_accuracy": version_correct / len(version_pairs) if version_pairs else None,
            "old_version_status_accuracy": (
                old_status_correct / len(old_status_pairs) if old_status_pairs else None
            ),
            "notice_hit_rate": notice_hit / notice_denom if notice_denom else None,
            "source_type_accuracy": _mean(source_type_values),
            "expired_info_misuse_rate": expired_misuse / len(pairs) if pairs else None,
            "abstention_accuracy": (
                abstention_correct / len(unanswerable) if unanswerable else None
            ),
            "false_answer_rate": false_answers / len(unanswerable) if unanswerable else None,
            "false_refusal_rate": false_refusals / len(answerable) if answerable else None,
        }
    )
    metrics.update(tool_metrics(predictions, records))
    metrics.update(latency_metrics(predictions))
    metrics.update(_auto_routing_metrics(predictions))

    metrics["bootstrap"] = {
        name: bootstrap_ci(values, samples=bootstrap_samples, seed=seed)
        for name, values in {
            "recall@5": recall_values["recall@5"],
            "mrr@10": mrr_values["mrr@10"],
            "answer_correct": [1.0 if item else 0.0 for item in correctness],
        }.items()
    }
    metrics["category_accuracy"] = _category_accuracy(pairs)
    metrics["judge_distribution"] = dict(
        Counter(
            prediction.get("judge_label")
            for prediction in predictions
            if prediction.get("judge_label")
        )
    )
    return metrics


def _auto_routing_metrics(
    predictions: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """AUTO 模式的路由目标、实际执行模式与升级次数；非 AUTO 返回空字典。"""

    routing_targets: Counter[str] = Counter()
    execution_modes: Counter[str] = Counter()
    escalations = 0
    for prediction in predictions:
        trace = prediction.get("trace") or {}
        routing = trace.get("routing") or {}
        target = routing.get("target_mode")
        if target in {"G2", "G3"}:
            routing_targets[target] += 1
        execution = trace.get("execution_mode")
        if execution in {"G2", "G3"}:
            execution_modes[execution] += 1
        if routing.get("escalated_from_g2"):
            escalations += 1

    total = sum(routing_targets.values())
    if total == 0:
        return {}
    execution_total = sum(execution_modes.values()) or total
    return {
        "routing_g2_count": routing_targets.get("G2", 0),
        "routing_g3_count": routing_targets.get("G3", 0),
        "routing_g2_rate": routing_targets.get("G2", 0) / total,
        "routing_g3_rate": routing_targets.get("G3", 0) / total,
        "execution_g2_count": execution_modes.get("G2", 0),
        "execution_g3_count": execution_modes.get("G3", 0),
        "execution_g2_rate": execution_modes.get("G2", 0) / execution_total,
        "execution_g3_rate": execution_modes.get("G3", 0) / execution_total,
        "routing_escalation_count": escalations,
    }


def _category_accuracy(
    pairs: Sequence[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, float | None]:
    grouped: dict[str, list[bool]] = defaultdict(list)
    for prediction, record in pairs:
        grouped[record.get("category", "未知")].append(answer_correct(prediction, record))
    return {
        category: sum(values) / len(values) if values else None
        for category, values in grouped.items()
    }


def compute_metrics(
    predictions: Sequence[dict[str, Any]],
    records: Sequence[dict[str, Any]],
    *,
    modes: Sequence[str] | None = None,
    bootstrap_samples: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """按模式汇总指标，并输出两两 McNemar 检验。"""

    records_by_id = {record["id"]: record for record in records}
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for prediction in predictions:
        if prediction.get("id") not in records_by_id:
            continue
        by_mode[str(prediction.get("mode"))].append(prediction)

    ordered_modes = [mode for mode in (modes or MODE_ORDER) if mode in by_mode]
    summary = {
        mode: summarize_mode(
            by_mode[mode],
            [records_by_id[prediction["id"]] for prediction in by_mode[mode]],
            bootstrap_samples=bootstrap_samples,
            seed=seed,
        )
        for mode in ordered_modes
    }

    mcnemar: dict[str, Any] = {}
    for index, mode_a in enumerate(ordered_modes):
        for mode_b in ordered_modes[index + 1 :]:
            mcnemar[f"{mode_a}_vs_{mode_b}"] = mcnemar_test(
                by_mode[mode_a],
                by_mode[mode_b],
                records,
            )

    return {
        "modes": ordered_modes,
        "summary": summary,
        "mcnemar": mcnemar,
        "n_predictions": len(predictions),
        "n_questions": len({prediction.get("id") for prediction in predictions}),
    }
