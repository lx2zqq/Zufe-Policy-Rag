"""G0–G3 + A1/A2/A3 一键评测 CLI。

真实评测从 PostgreSQL 与 DeepSeek/智谱/BGE 读取数据并逐题调用；
``--dry-run`` 使用确定性模拟预测，完全离线，仅用于验证管线与报告产物。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import random
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:  # 包导入
    from eval.metrics import (
        MODE_ORDER,
        answer_label,
        compute_metrics,
        gold_keys,
    )
    from eval.validate_dataset import validate_file
except ImportError:  # 脚本入口：python eval/run_eval.py
    from metrics import MODE_ORDER, answer_label, compute_metrics, gold_keys
    from validate_dataset import validate_file

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = REPO_ROOT / "eval" / "dataset" / "test_seed.jsonl"
DEFAULT_OUT = REPO_ROOT / "eval" / "results" / f"run_{datetime.now(UTC):%Y%m%d_%H%M%S}"
ABLATION_BASE = {"A1": "G2", "A2": "G2", "A3": "G3"}
DOC_STATUS = {
    1: "effective",
    2: "effective",
    3: "pending_review",
    4: "pending_review",
    5: "pending_review",
    6: "pending_review",
    7: "pending_review",
    8: "pending_review",
    9: "repealed",
    10: "pending_review",
    11: "pending_review",
    12: "effective",
    13: "effective",
    14: "pending_review",
    15: "effective",
    16: "effective",
    17: "effective",
    18: "pending_review",
    19: "pending_review",
    20: "effective",
}
NOTICE_SOURCE = {
    1: "校历",
    2: "时效通知",
    3: "时效通知",
    4: "时效通知",
    8: "时效通知",
    10: "时效通知",
}


# ---------------------------------------------------------------------------
# 数据集与断点缓存
# ---------------------------------------------------------------------------


def load_dataset(path: Path) -> list[dict[str, Any]]:
    report = validate_file(path, check_db=False)
    if not report.ok:
        for error in report.errors:
            print(f"数据集校验失败：{error}", file=sys.stderr)
        raise SystemExit(1)
    for warning in report.warnings:
        print(f"数据集提示：{warning}", file=sys.stderr)
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def load_predictions(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """读取并修复中断产生的半行 JSONL，返回 (id, mode) 缓存。"""

    if not path.exists():
        return {}
    valid_lines: list[str] = []
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        question_id, mode = row.get("id"), row.get("mode")
        if not isinstance(question_id, str) or not isinstance(mode, str):
            continue
        valid_lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
        cache[(question_id, mode)] = row
    if len(valid_lines) != len(path.read_text(encoding="utf-8").splitlines()):
        path.write_text("\n".join(valid_lines) + ("\n" if valid_lines else ""), encoding="utf-8")
    return cache


# ---------------------------------------------------------------------------
# 真实评测
# ---------------------------------------------------------------------------


async def _predict_real(
    service: Any,
    session: Any,
    record: dict[str, Any],
    mode: str,
    *,
    judge_client: Any = None,
    judge_enabled: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    slots = record.get("user_slots") or {}
    try:
        result = await service.evaluate(
            session,
            question=record["question"],
            mode=mode,
            grade=slots.get("grade"),
            student_type=slots.get("student_type"),
            # 单轮离线评测不再触发追问，避免把追问话术当作回答计入指标。
            clarification_asked=True,
        )
        prediction = {
            "id": record["id"],
            "mode": mode,
            "question": record["question"],
            "category": record["category"],
            "is_answerable": record["is_answerable"],
            "answer": result.answer,
            "abstained": result.is_abstained,
            "citations": result.citations,
            "retrieved": result.retrieved,
            "trace": result.trace,
            "agent_tools": [
                step.get("tool_name")
                for step in ((result.trace.get("agent") or {}).get("steps") or [])
                if step.get("tool_name") and step.get("phase") in {"tool", "clarification"}
            ],
            "latency_ms": result.latency_ms,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "degraded": result.degraded,
            "warnings": result.warnings,
            "error": None,
            "dry_run": False,
            "generated_at": datetime.now(UTC).isoformat(),
        }
    except Exception as exc:  # 单题失败不阻断整批评测
        await session.rollback()
        prediction = {
            "id": record["id"],
            "mode": mode,
            "question": record["question"],
            "category": record["category"],
            "is_answerable": record["is_answerable"],
            "answer": "",
            "abstained": False,
            "citations": [],
            "retrieved": [],
            "trace": {},
            "agent_tools": [],
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "degraded": True,
            "warnings": [],
            "error": f"{type(exc).__name__}: {exc}",
            "dry_run": False,
            "generated_at": datetime.now(UTC).isoformat(),
        }
    if judge_enabled and judge_client is not None:
        label, reason = await _judge_answer(judge_client, record, prediction["answer"])
        prediction["judge_reason"] = reason
        if label is not None:
            prediction["judge_label"] = label
    return prediction


async def _judge_answer(
    client: Any,
    record: dict[str, Any],
    answer: str,
) -> tuple[str | None, str]:
    prompt = (
        "你是教育政策问答评测员。请比较标准答案与模型回答，只输出 JSON："
        '{"label":"完全正确|部分正确|错误","reason":"不超过50字"}。\n'
        f"问题：{record['question']}\n"
        f"标准答案：{record['gold_answer']}\n"
        f"模型回答：{answer[:1500]}"
    )
    try:
        result = await client.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=200,
            response_format={"type": "json_object"},
        )
        content = result.content.strip()
        if content.startswith("```"):
            content = content.strip("`").strip()
            if content.lower().startswith("json"):
                content = content[4:].strip()
        payload = json.loads(content)
        label = str(payload.get("label") or "").strip()
        if label not in {"完全正确", "部分正确", "错误"}:
            # 非法标签视同解析失败，交由规则评分兜底。
            return None, "Judge 返回标签不合法，已回退规则评分"
        return label, str(payload.get("reason") or "")[:200]
    except Exception as exc:
        return None, f"Judge 调用失败，已回退规则评分：{type(exc).__name__}"


async def _map_gold_doc_business_keys(
    session: Any,
    records: list[dict[str, Any]],
) -> tuple[int, int, list[str]]:
    """把 gold_doc_numbers / gold_source_urls 映射为数据库 ID，并保留原有 gold_doc_ids。"""

    from sqlalchemy import select

    from app.models.policy import PolicyDocument
    from app.services.ingestion.metadata_extractor import normalize_doc_number

    rows = await session.execute(
        select(PolicyDocument.id, PolicyDocument.doc_number, PolicyDocument.source_url)
    )
    ids_by_number: dict[str, list[int]] = defaultdict(list)
    ids_by_url: dict[str, list[int]] = defaultdict(list)
    for doc_id, doc_number, source_url in rows.all():
        if doc_number:
            try:
                normalized = normalize_doc_number(str(doc_number))
            except (TypeError, ValueError):
                normalized = str(doc_number).strip()
            if normalized:
                ids_by_number[normalized].append(int(doc_id))
        if source_url:
            ids_by_url[str(source_url).strip()].append(int(doc_id))

    resolved = unresolved = 0
    unresolved_keys: list[str] = []
    for record in records:
        ids = {int(item) for item in record.get("gold_doc_ids") or []}
        for number in record.get("gold_doc_numbers") or []:
            try:
                normalized = normalize_doc_number(str(number))
            except (TypeError, ValueError):
                normalized = str(number).strip()
            matched = ids_by_number.get(normalized) or []
            if matched:
                ids.update(matched)
                resolved += 1
            else:
                unresolved += 1
                unresolved_keys.append(f"{record.get('id')}: 文号 {number}")
        for url in record.get("gold_source_urls") or []:
            matched = ids_by_url.get(str(url).strip()) or []
            if matched:
                ids.update(matched)
                resolved += 1
            else:
                unresolved += 1
                unresolved_keys.append(f"{record.get('id')}: URL {url}")
        record["gold_doc_ids"] = sorted(ids)
    return resolved, unresolved, unresolved_keys


# ---------------------------------------------------------------------------
# 离线模拟预测
# ---------------------------------------------------------------------------


def _evidence_items(record: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    clauses = record.get("gold_clauses") or []
    for index, doc_id in enumerate(record.get("gold_doc_ids") or []):
        items.append(
            {
                "doc_id": int(doc_id),
                "notice_id": None,
                "source_type": "正式政策",
                "doc_title": f"政策文档 {doc_id}",
                "doc_number": None,
                "clause_number": clauses[index] if index < len(clauses) else None,
                "status": DOC_STATUS.get(int(doc_id), "effective"),
                "is_expired": False,
            }
        )
    for notice_id in record.get("gold_notice_ids") or []:
        items.append(
            {
                "doc_id": None,
                "notice_id": int(notice_id),
                "source_type": NOTICE_SOURCE.get(int(notice_id), "时效通知"),
                "doc_title": f"通知快照 {notice_id}",
                "doc_number": None,
                "clause_number": None,
                "status": "active",
                "is_expired": False,
            }
        )
    return items


def _with_rank(items: list[dict[str, Any]], start: int = 1) -> list[dict[str, Any]]:
    return [{"rank": start + offset, **item} for offset, item in enumerate(items)]


def _as_citations(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"index": index, **item} for index, item in enumerate(items, start=1)]


def predict_dry_run(record: dict[str, Any], mode: str, seed: int) -> dict[str, Any]:
    rng = random.Random(f"{seed}:{mode}:{record['id']}")
    auto_routing: dict[str, Any] | None = None
    if mode == "AUTO":
        # DRY-RUN 按题型模拟路由器：版本对比与流程走 G3，其余默认 G2。
        auto_target = (
            "G3"
            if record.get("category") in {"版本冲突题", "流程题"}
            else "G2"
        )
        base_mode = auto_target
        auto_routing = {
            "target_mode": auto_target,
            "reasons": ["DRY-RUN 按题型模拟 AUTO 路由"],
            "escalated_from_g2": False,
        }
    else:
        base_mode = ABLATION_BASE.get(mode, mode)
    gold_items = _evidence_items(record)
    policy_items = [item for item in gold_items if item.get("doc_id") is not None]
    notice_items = [item for item in gold_items if item.get("notice_id") is not None]
    answerable = bool(record.get("is_answerable", True))
    auto_escalation: dict[str, Any] | None = None
    if mode == "AUTO" and auto_routing is not None and base_mode == "G2" and not gold_items:
        # 模拟 G2 零证据升级：G3 仍无证据时复用首次 G2 结果，不再次回跑。
        auto_routing["escalated_from_g2"] = True
        auto_routing["reasons"].append(
            "DRY-RUN 模拟 G2 零证据升级 G3 后仍无证据，复用 G2"
        )
        auto_escalation = {
            "escalated": True,
            "used_g3": False,
            "reason": "DRY-RUN 模拟 G3 无证据",
        }

    retrieved: list[dict[str, Any]] = []
    citations: list[dict[str, Any]] = []
    if base_mode == "G1":
        retrieved = [item for item in policy_items if rng.random() < 0.85]
    elif base_mode == "G2":
        retrieved = [item for item in policy_items if rng.random() < 0.92]
        if mode != "A1":
            retrieved.extend(item for item in notice_items if rng.random() < 0.92)
    elif base_mode == "G3":
        retrieved = [item for item in policy_items if rng.random() < 0.96]
        retrieved.extend(item for item in notice_items if rng.random() < 0.96)

    if mode == "A2" and record.get("category") == "版本冲突题":
        retrieved.append(
            {
                "doc_id": 9,
                "notice_id": None,
                "source_type": "正式政策",
                "doc_title": "浙江财经大学本科学生勤工助学管理办法（2020版）",
                "doc_number": None,
                "clause_number": "第十五条",
                "status": "repealed",
                "is_expired": False,
            }
        )
    retrieved = _with_rank(retrieved)
    if base_mode == "G2":
        correct_rate = 0.86
    elif base_mode == "G3":
        correct_rate = 0.91
    elif base_mode == "G1":
        correct_rate = 0.62
    else:
        correct_rate = 0.52
    if mode == "A1":
        correct_rate -= 0.04
    if mode == "A2":
        correct_rate -= 0.07

    abstain_rates = {
        "G0": 0.45,
        "G1": 0.65,
        "G2": 0.90,
        "G3": 0.95,
        "A1": 0.90,
        "A2": 0.90,
        "A3": 0.95,
    }
    if answerable:
        correct = rng.random() < correct_rate
        answer = record["gold_answer"] if correct else "建议以学校最新通知和原文条款为准。"
        abstained = False
    else:
        abstained = rng.random() < abstain_rates.get(mode, abstain_rates[base_mode])
        correct = abstained
        answer = "未在公开材料中找到，无法回答。" if abstained else "根据学校规定，可按当年度公布标准执行。"

    if retrieved and base_mode != "G0":
        cited = [item for item in retrieved if rng.random() < 0.78]
        if correct and not cited:
            gold = gold_keys(record)
            cited = [item for item in retrieved if ("policy", item.get("doc_id")) in gold or ("notice", item.get("notice_id")) in gold][:1]
        citations = _as_citations([{key: value for key, value in item.items() if key != "rank"} for item in cited])
    if mode == "A2" and record.get("category") == "版本冲突题":
        gold = gold_keys(record)
        if ("policy", 9) not in gold:
            citations.append(
                {
                    "index": len(citations) + 1,
                    "doc_id": 9,
                    "notice_id": None,
                    "source_type": "正式政策",
                    "doc_title": "浙江财经大学本科学生勤工助学管理办法（2020版）",
                    "doc_number": None,
                    "clause_number": "第十五条",
                    "status": "repealed",
                    "is_expired": False,
                }
            )
    if mode == "A3":
        answer = f"{answer}（另见[99]）"
        citations.append(
            {
                "index": len(citations) + 1,
                "doc_id": None,
                "notice_id": 999,
                "source_type": "时效通知",
                "doc_title": "已过期通知（模拟）",
                "doc_number": None,
                "clause_number": None,
                "status": "expired",
                "is_expired": True,
            }
        )

    if mode == "A1":
        retrieved = [item for item in retrieved if item.get("notice_id") is None]
        citations = [item for item in citations if item.get("notice_id") is None]
    if mode == "G0":
        retrieved = []
        citations = []

    agent_steps: list[dict[str, Any]] = []
    agent_tools: list[str] = []
    if base_mode == "G3":
        category = record.get("category")
        if category == "版本冲突题":
            agent_tools = ["search_policy", "compare_policy_versions"]
        elif category == "时效通知题":
            agent_tools = ["search_notices_and_calendar"]
        elif category == "流程题":
            agent_tools = ["get_process_checklist"]
        else:
            agent_tools = ["search_policy"]
        agent_steps = [
            {
                "step": index,
                "phase": "tool",
                "status": "ok",
                "tool_name": tool_name,
                "arguments": {},
                "summary": "DRY-RUN 模拟工具调用",
            }
            for index, tool_name in enumerate(agent_tools, start=1)
        ]

    latency_base = {"G0": 900, "G1": 1900, "G2": 2600, "G3": 3400}.get(base_mode, 2600)
    latency_ms = int(latency_base + rng.randint(-120, 320))
    prompt_tokens = int(260 + rng.randint(0, 80))
    completion_tokens = int(180 + rng.randint(0, 120))
    trace = {
        "requested_mode": mode,
        "execution_mode": base_mode,
        "ablation": {
            "name": mode if mode.startswith("A") else None,
            "disable_notices": mode == "A1",
            "disable_version_filter": mode == "A2",
            "disable_citation_verify": mode == "A3",
        },
        "retrieval": {
            "include_notices": mode != "A1" and base_mode != "G0",
            "version_filter_applied": mode != "A2",
            "mode": "DRY-RUN",
        },
        "agent": {"steps": agent_steps} if agent_steps else {},
        "dry_run": True,
    }
    if auto_routing is not None:
        trace["routing"] = auto_routing
    if auto_escalation is not None:
        trace["auto_escalation"] = auto_escalation
    return {
        "id": record["id"],
        "mode": mode,
        "question": record["question"],
        "category": record["category"],
        "is_answerable": answerable,
        "answer": answer,
        "abstained": abstained,
        "citations": citations,
        "retrieved": retrieved,
        "trace": trace,
        "agent_tools": agent_tools,
        "latency_ms": latency_ms,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "degraded": False,
        "warnings": ["DRY-RUN 模拟预测，不用于论文结论"],
        "error": None,
        "dry_run": True,
        "generated_at": datetime.now(UTC).isoformat(),
    }


# ---------------------------------------------------------------------------
# 报告产物
# ---------------------------------------------------------------------------


def _fmt(value: Any, *, percent: bool = False) -> str:
    if value is None:
        return "N/A"
    if percent:
        return f"{float(value) * 100:.1f}%"
    return f"{float(value):.3f}"


def _fmt_ms(value: Any) -> str:
    return "N/A" if value is None else f"{float(value):.0f}"


def write_summary_table(
    path: Path,
    *,
    dataset_path: Path,
    records: list[dict[str, Any]],
    modes: list[str],
    result: dict[str, Any],
    dry_run: bool,
) -> None:
    summary = result["summary"]
    lines = [
        "# G0–G3 与消融实验结果",
        "",
        f"- 数据集：`{dataset_path}`",
        f"- 题目数：{len(records)}（可回答 "
        f"{sum(1 for item in records if item.get('is_answerable'))} / 不可回答 "
        f"{sum(1 for item in records if not item.get('is_answerable'))}）",
        f"- 模式：{', '.join(modes)}",
        f"- 生成时间：{datetime.now(UTC).isoformat()}",
        "- 数据来源：**DRY-RUN 离线模拟，仅用于评测管线冒烟，不能作为论文实验结论**"
        if dry_run
        else "- 数据来源：真实模型与数据库调用",
        "",
        "## 总表",
        "",
        "| 模式 | 样本 | 完全正确率 | 部分正确率 | 错误率 | Recall@5 | MRR@10 | "
        "多证据覆盖@5 | 引用准确率 | "
        "引用覆盖率 | 无效引用率 | 旧版误用率 | 版本冲突正确率 | 旧版状态正确率 | "
        "通知命中率 | 来源类型准确率 | 过期信息误用率 | 拒答正确率 | 误答率 | "
        "平均时延(ms) | P95(ms) | 平均Token |",
        "| :--- | " + " | ".join(["---:"] * 21) + " |",
    ]
    for mode in modes:
        metrics = summary.get(mode, {})
        lines.append(
            "| "
            + " | ".join(
                [
                    mode,
                    str(metrics.get("n", 0)),
                    _fmt(metrics.get("full_correct_rate"), percent=True),
                    _fmt(metrics.get("partial_correct_rate"), percent=True),
                    _fmt(metrics.get("wrong_rate"), percent=True),
                    _fmt(metrics.get("recall@5"), percent=True),
                    _fmt(metrics.get("mrr@10")),
                    _fmt(metrics.get("multi_evidence_coverage@5"), percent=True),
                    _fmt(metrics.get("citation_accuracy"), percent=True),
                    _fmt(metrics.get("citation_coverage"), percent=True),
                    _fmt(metrics.get("invalid_citation_rate"), percent=True),
                    _fmt(metrics.get("old_version_misuse_rate"), percent=True),
                    _fmt(metrics.get("version_conflict_accuracy"), percent=True),
                    _fmt(metrics.get("old_version_status_accuracy"), percent=True),
                    _fmt(metrics.get("notice_hit_rate"), percent=True),
                    _fmt(metrics.get("source_type_accuracy"), percent=True),
                    _fmt(metrics.get("expired_info_misuse_rate"), percent=True),
                    _fmt(metrics.get("abstention_accuracy"), percent=True),
                    _fmt(metrics.get("false_answer_rate"), percent=True),
                    _fmt_ms(metrics.get("avg_latency_ms")),
                    _fmt_ms(metrics.get("p95_latency_ms")),
                    _fmt_ms(metrics.get("avg_tokens")),
                ]
            )
            + " |"
        )

    categories = ["事实题", "条件题", "流程题", "版本冲突题", "时效通知题", "不可回答题"]
    lines.extend(
        [
            "",
            "## 分类正确率",
            "",
            "| 模式 | " + " | ".join(categories) + " |",
            "| :--- | " + " | ".join(["---:"] * len(categories)) + " |",
        ]
    )
    for mode in modes:
        category_accuracy = summary.get(mode, {}).get("category_accuracy") or {}
        lines.append(
            "| "
            + mode
            + " | "
            + " | ".join(_fmt(category_accuracy.get(name), percent=True) for name in categories)
            + " |"
        )

    if "AUTO" in summary:
        auto = summary.get("AUTO", {})
        lines.extend(
            [
                "",
                "## AUTO 路由分布",
                "",
                "| 目标 G2 | 目标 G3 | 实际 G2 | 实际 G3 | 升级次数 |",
                "| ---: | ---: | ---: | ---: | ---: |",
                "| "
                f"{auto.get('routing_g2_count', 0)} "
                f"({_fmt(auto.get('routing_g2_rate'), percent=True)}) | "
                f"{auto.get('routing_g3_count', 0)} "
                f"({_fmt(auto.get('routing_g3_rate'), percent=True)}) | "
                f"{auto.get('execution_g2_count', 0)} "
                f"({_fmt(auto.get('execution_g2_rate'), percent=True)}) | "
                f"{auto.get('execution_g3_count', 0)} "
                f"({_fmt(auto.get('execution_g3_rate'), percent=True)}) | "
                f"{auto.get('routing_escalation_count', 0)} |",
                "",
                "> 路由占比按 `trace.routing.target_mode` 统计；实际执行按 "
                "`trace.execution_mode` 统计；升级次数统计 `escalated_from_g2` 为真的样本。",
            ]
        )

    if "G2" in summary:
        lines.extend(
            [
                "",
                "## 相对 G2 的配对显著性（McNemar 精确检验）",
                "",
                "| 对比（A_vs_B） | 配对题数 | A 对/B 错 | A 错/B 对 | p 值 | 显著(p<0.05) |",
                "| :--- | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for name, test in result.get("mcnemar", {}).items():
            if "G2" not in name:
                continue
            lines.append(
                f"| {name} | {test['n_pairs']} | {test['b']} | {test['c']} | "
                f"{test['p_value']:.4f} | {'是' if test['significant_0.05'] else '否'} |"
            )
    lines.extend(
        [
            "",
            "> 指标口径：Recall/MRR 按文档级去重；引用准确率为引用中属于 gold 证据的比例；",
            "> 引用覆盖率为回答引用的 gold 证据占该题全部 gold 证据的比例；旧版误用率统计",
            "> 版本冲突题中引用已废止文档或数据集显式禁用文档的比例。",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_stats_tests(path: Path, result: dict[str, Any], *, dry_run: bool) -> None:
    payload = {
        "dry_run": dry_run,
        "generated_at": datetime.now(UTC).isoformat(),
        "modes": result["modes"],
        "summary": result["summary"],
        "mcnemar": result["mcnemar"],
        "bootstrap": {
            mode: metrics.get("bootstrap", {})
            for mode, metrics in result["summary"].items()
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_human_review_sample(
    path: Path,
    predictions: list[dict[str, Any]],
    records: list[dict[str, Any]],
    *,
    ratio: float,
    seed: int,
) -> None:
    records_by_id = {record["id"]: record for record in records}
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for prediction in predictions:
        record = records_by_id.get(prediction.get("id"))
        if record is None:
            continue
        grouped[(prediction["mode"], record["category"])].append(prediction)

    rng = random.Random(seed)
    sampled: list[dict[str, Any]] = []
    for _, items in sorted(grouped.items()):
        count = max(1, round(len(items) * ratio))
        sampled.extend(rng.sample(items, min(count, len(items))))

    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "id",
                "mode",
                "category",
                "question",
                "gold_answer",
                "model_answer",
                "citations",
                "auto_label",
                "human_label",
                "reviewer_notes",
            ],
        )
        writer.writeheader()
        for prediction in sampled:
            record = records_by_id[prediction["id"]]
            writer.writerow(
                {
                    "id": prediction["id"],
                    "mode": prediction["mode"],
                    "category": record["category"],
                    "question": record["question"],
                    "gold_answer": record["gold_answer"],
                    "model_answer": prediction.get("answer") or "",
                    "citations": json.dumps(
                        prediction.get("citations") or [],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "auto_label": answer_label(prediction, record),
                    "human_label": "",
                    "reviewer_notes": "",
                }
            )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def parse_modes(raw: str) -> list[str]:
    modes = [item.strip().upper() for item in raw.split(",") if item.strip()]
    invalid = [mode for mode in modes if mode not in MODE_ORDER]
    if invalid:
        raise SystemExit(f"不支持的评测模式：{', '.join(invalid)}")
    if not modes:
        raise SystemExit("至少选择一个评测模式")
    return modes


async def _run(args: argparse.Namespace) -> int:
    # 离线评测默认关闭官网实时检索，确保结果可复现且不触发外网请求。
    os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] = "false"
    dataset_path = Path(args.dataset).resolve()
    records = load_dataset(dataset_path)
    records = records[: args.limit] if args.limit else records
    if not records:
        print("数据集为空", file=sys.stderr)
        return 1
    modes = parse_modes(args.modes)
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    predictions_path = out_dir / "predictions.jsonl"
    if not args.resume and predictions_path.exists():
        predictions_path.unlink()
    cache = load_predictions(predictions_path) if args.resume else {}
    if cache and any(bool(item.get("dry_run")) != args.dry_run for item in cache.values()):
        raise SystemExit(
            "输出目录中的缓存与当前 --dry-run 设置不一致，请更换 --out 或移除旧缓存"
        )
    selected_ids = {record["id"] for record in records}

    real_resources: dict[str, Any] = {}
    if not args.dry_run:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
        try:
            from app.core.database import AsyncSessionLocal
            from app.services.llm import build_llm_clients
            from app.services.qa.service import QAService
            from app.services.retrieval.bm25_index import bm25_index
        except Exception as exc:
            print(f"无法加载后端评测依赖：{exc}", file=sys.stderr)
            return 1
        clients = build_llm_clients()
        judge_client = None
        if args.judge == "llm":
            judge_model = os.environ.get("EVAL_JUDGE_MODEL", "").strip()
            if judge_model and judge_model != clients.deepseek.model:
                from app.services.llm import DeepSeekClient

                judge_client = DeepSeekClient(model=judge_model)
            else:
                judge_client = clients.deepseek
        real_resources = {
            "session_factory": AsyncSessionLocal,
            "service": QAService(
                deepseek=clients.deepseek,
                embedding=clients.embedding,
                reranker=clients.reranker,
                bm25=bm25_index,
                disable_web_search=True,
            ),
            "clients": clients,
            "judge_client": judge_client,
            "bm25": bm25_index,
        }

    new_predictions = 0
    try:
        if not args.dry_run:
            async with real_resources["session_factory"]() as session:
                await real_resources["bm25"].rebuild_from_db(session)
            if any(
                record.get("gold_doc_numbers") or record.get("gold_source_urls")
                for record in records
            ):
                async with real_resources["session_factory"]() as session:
                    resolved, unresolved, unresolved_keys = await _map_gold_doc_business_keys(
                        session, records
                    )
                print(
                    f"业务键映射 gold 文档：成功 {resolved}，未匹配 {unresolved}",
                    file=sys.stderr,
                )
                for key in unresolved_keys[:10]:
                    print(f"数据集提示：未能映射 {key}", file=sys.stderr)

        with predictions_path.open("a", encoding="utf-8") as fh:
            if not args.dry_run:
                for mode in modes:
                    for record in records:
                        if (record["id"], mode) in cache:
                            continue
                        # 每题独立 session，避免长事务与 identity map 持续膨胀。
                        async with real_resources["session_factory"]() as session:
                            prediction = await _predict_real(
                                real_resources["service"],
                                session,
                                record,
                                mode,
                                judge_client=real_resources["judge_client"],
                                judge_enabled=args.judge == "llm",
                            )
                        fh.write(
                            json.dumps(prediction, ensure_ascii=False, separators=(",", ":"))
                            + "\n"
                        )
                        fh.flush()
                        cache[(record["id"], mode)] = prediction
                        new_predictions += 1
                        if args.sleep:
                            await asyncio.sleep(args.sleep)
            else:
                for mode in modes:
                    for record in records:
                        if (record["id"], mode) in cache:
                            continue
                        prediction = predict_dry_run(record, mode, args.seed)
                        fh.write(
                            json.dumps(prediction, ensure_ascii=False, separators=(",", ":"))
                            + "\n"
                        )
                        fh.flush()
                        cache[(record["id"], mode)] = prediction
                        new_predictions += 1
    finally:
        if not args.dry_run:
            judge_client = real_resources.get("judge_client")
            if judge_client is not None and judge_client is not real_resources["clients"].deepseek:
                await judge_client.aclose()
            await real_resources["clients"].aclose()

    predictions = [
        prediction
        for (question_id, mode), prediction in cache.items()
        if question_id in selected_ids and mode in modes
    ]
    result = compute_metrics(
        predictions,
        records,
        modes=modes,
        bootstrap_samples=args.bootstrap_samples,
        seed=args.seed,
    )
    write_summary_table(
        out_dir / "summary_table.md",
        dataset_path=dataset_path,
        records=records,
        modes=modes,
        result=result,
        dry_run=args.dry_run,
    )
    write_stats_tests(out_dir / "stats_tests.json", result, dry_run=args.dry_run)
    write_human_review_sample(
        out_dir / "human_review_sample.csv",
        predictions,
        records,
        ratio=args.review_ratio,
        seed=args.seed,
    )
    print(f"新增预测 {new_predictions} 条，报告目录：{out_dir}")
    print(f"- {out_dir / 'summary_table.md'}")
    print(f"- {out_dir / 'stats_tests.json'}")
    print(f"- {out_dir / 'human_review_sample.csv'}")
    print(f"- {predictions_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="G0–G3 与 A1/A2/A3 一键评测")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET), help="评测集 JSONL")
    parser.add_argument(
        "--modes",
        default="G0,G1,G2,G3,A1,A2,A3",
        help="逗号分隔的评测模式",
    )
    parser.add_argument("--limit", type=int, default=0, help="每个模式只跑前 N 题，0 表示全部")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录")
    parser.add_argument("--resume", action="store_true", help="按 (id, mode) 断点续跑")
    parser.add_argument("--dry-run", action="store_true", help="离线模拟预测，仅验证管线")
    parser.add_argument(
        "--judge",
        choices=["rule", "llm", "none"],
        default="rule",
        help="回答评分方式；none 时规则评分仅用于报告",
    )
    parser.add_argument("--seed", type=int, default=42, help="Bootstrap 与抽样随机种子")
    parser.add_argument("--bootstrap-samples", type=int, default=1000)
    parser.add_argument("--review-ratio", type=float, default=0.4, help="人工复核抽样比例")
    parser.add_argument("--sleep", type=float, default=0.0, help="真实模式每题间隔秒数")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.limit < 0:
        raise SystemExit("--limit 不能为负数")
    if not 0 < args.review_ratio <= 1:
        raise SystemExit("--review-ratio 应在 (0, 1] 区间")
    if args.dry_run and args.judge == "llm":
        print("dry-run 模式忽略 --judge llm，使用规则模拟标签")
        args.judge = "rule"
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
