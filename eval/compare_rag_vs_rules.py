"""纯 RAG（G2/AUTO）与确定性规则引擎对照实验脚本。

默认使用 ``--offline`` 仅运行确定性规则引擎离线断言；
传入 ``--with-rag --modes G2,AUTO`` 时连接 PostgreSQL 与外部模型，
对比纯问答在复合条件、精确学分公式、冲突口径与禁越权推定上的表现。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

DEFAULT_DATASET = REPO_ROOT / "eval" / "dataset" / "assistance_cases.jsonl"
DEFAULT_OUT = REPO_ROOT / "eval" / "results" / "assistance_compare"


def _load_cases(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"测试样例文件不存在：{path}")
    cases: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        row = json.loads(stripped)
        if not isinstance(row, dict) or not row.get("id") or not row.get("rule_key"):
            raise ValueError(f"{path} 第 {lineno} 行缺少 id 或 rule_key")
        cases.append(row)
    return cases


def evaluate_rules_offline(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """离线加载种子规则，逐条执行确定性条件校验与引擎求值断言。"""

    from app.core.errors import AppError
    from app.services.policy_assistance.rule_engine import evaluate_rule
    from app.services.policy_assistance.rule_validator import (
        validate_rule_definition,
        validate_user_input,
    )
    from app.services.policy_assistance.seed_loader import load_seed_payloads

    seeds_by_key = {str(item["rule_key"]): item for item in load_seed_payloads()}
    results: list[dict[str, Any]] = []

    for case in cases:
        rule_key = str(case["rule_key"])
        raw_seed = seeds_by_key.get(rule_key)
        if raw_seed is None:
            results.append(
                {
                    "id": case["id"],
                    "rule_key": rule_key,
                    "title": case.get("title", ""),
                    "passed": False,
                    "error": f"未找到种子规则 {rule_key}",
                    "latency_ms": 0.0,
                }
            )
            continue

        started = time.perf_counter()
        expected_http = int(case.get("expected_http", 200))
        actual_http = 200
        actual_status: str | None = None
        actual_conflict = False
        actual_missing: list[str] = []
        actual_has_actions = False
        has_eligible_key = False
        error_msg: str | None = None

        try:
            schema, expr, srcs, actions = validate_rule_definition(
                dict(raw_seed.get("input_schema") or {}),
                dict(raw_seed.get("expression") or {}),
                list(raw_seed.get("sources") or []),
                dict(raw_seed.get("actions") or {}),
            )
            normalized = validate_user_input(
                schema,
                expr,
                dict(case.get("inputs") or {}),
                rule_key=rule_key,
            )
            output = evaluate_rule(
                input_schema=schema,
                expression=expr,
                sources=srcs,
                actions=actions,
                normalized_input=normalized,
            )
            dumped = output.model_dump()
            has_eligible_key = "eligible" in dumped
            actual_status = output.overall_status
            actual_conflict = bool(output.conflicts)
            actual_missing = list(output.missing_fields)
            actual_has_actions = bool(output.recommended_items)
        except AppError as exc:
            actual_http = exc.status_code
            error_msg = exc.message

        latency_ms = round((time.perf_counter() - started) * 1000, 3)

        checks: list[bool] = [actual_http == expected_http, not has_eligible_key]
        if expected_http == 200 and actual_http == 200:
            checks.append(actual_status == case.get("expected_overall_status"))
            checks.append(actual_conflict == bool(case.get("expected_conflict", False)))
            expected_missing = set(case.get("expected_missing_fields") or [])
            checks.append(expected_missing <= set(actual_missing))
            checks.append(
                actual_has_actions == bool(case.get("expected_has_actions", False))
            )

        results.append(
            {
                "id": case["id"],
                "rule_key": rule_key,
                "scenario": case.get("scenario"),
                "title": case.get("title", ""),
                "passed": all(checks),
                "expected_http": expected_http,
                "actual_http": actual_http,
                "expected_overall_status": case.get("expected_overall_status"),
                "actual_overall_status": actual_status,
                "expected_conflict": bool(case.get("expected_conflict", False)),
                "actual_conflict": actual_conflict,
                "actual_missing_fields": actual_missing,
                "actual_has_actions": actual_has_actions,
                "error": error_msg,
                "latency_ms": latency_ms,
            }
        )

    return results


async def evaluate_rag_online(
    cases: list[dict[str, Any]],
    *,
    modes: list[str],
) -> list[dict[str, Any]]:
    """连接真实数据库与外部模型，调用 QAService.evaluate() 进行对照评估。"""

    os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] = "false"
    os.environ["NOTICE_SYNC_ENABLED"] = "false"
    from app.core.config import settings
    from app.core.database import AsyncSessionLocal
    from app.services.llm import build_llm_clients
    from app.services.qa.service import QAService
    from app.services.retrieval.bm25_index import bm25_index

    settings.official_web_search_enabled = False
    settings.notice_sync_enabled = False

    if not settings.deepseek_api_key:
        raise RuntimeError("在线对照需要配置 DEEPSEEK_API_KEY")
    if not settings.database_url or "sqlite" in settings.database_url:
        raise RuntimeError("在线对照需要连接已入库的 PostgreSQL 数据库")

    clients = build_llm_clients()
    service = QAService(
        deepseek=clients.deepseek,
        embedding=clients.embedding,
        reranker=clients.reranker,
        bm25=bm25_index,
        disable_web_search=True,
    )
    rows: list[dict[str, Any]] = []
    try:
        async with AsyncSessionLocal() as session:
            await bm25_index.rebuild_from_db(session)

        for case in cases:
            slots = case.get("user_slots") or {}
            keywords = [str(k) for k in (case.get("expected_keywords") or []) if k]
            mode_outputs: dict[str, Any] = {}
            for mode in modes:
                async with AsyncSessionLocal() as session:
                    res = await service.evaluate(
                        session,
                        question=str(case["question"]),
                        mode=mode,
                        grade=slots.get("grade"),
                        student_type=slots.get("student_type"),
                        clarification_asked=True,
                    )
                hit_keywords = [kw for kw in keywords if kw in res.answer]
                keyword_recall = (
                    round(len(hit_keywords) / len(keywords), 3) if keywords else 1.0
                )
                mode_outputs[mode] = {
                    "latency_ms": res.latency_ms,
                    "is_abstained": res.is_abstained,
                    "citation_count": len(res.citations),
                    "keyword_recall": keyword_recall,
                    "hit_keywords": hit_keywords,
                    "answer_preview": res.answer[:160].replace("\n", " "),
                }
            rows.append({"id": case["id"], "modes": mode_outputs})
    finally:
        await clients.aclose()
    return rows


def _render_markdown(
    *,
    dataset_path: Path,
    rule_results: list[dict[str, Any]],
    rag_results: list[dict[str, Any]] | None,
    modes: list[str],
) -> str:
    passed = sum(1 for item in rule_results if item["passed"])
    total = len(rule_results)
    avg_ms = (
        round(sum(item["latency_ms"] for item in rule_results) / total, 3)
        if total
        else 0.0
    )

    lines = [
        "# 确定性规则引擎 vs 纯 RAG 对照实验报告",
        "",
        f"- 生成时间：{datetime.now(UTC).isoformat()}",
        f"- 数据集：`{dataset_path.as_posix()}`（共 {total} 条复合边界样例）",
        f"- 规则引擎离线断言通过率：**{passed}/{total}**（{round(passed / total * 100, 1) if total else 0}%），平均耗时 **{avg_ms} ms**",
        f"- 实时纯 RAG 对照状态：{'已执行 (' + ', '.join(modes) + ')' if rag_results is not None else '未执行（--offline 离线规则验证模式）'}",
        "",
        "## 逐题离线规则验证明细",
        "",
        "| 编号 | 场景 | 期望状态/HTTP | 实际状态/HTTP | 冲突 | 清单 | 耗时(ms) | 结论 |",
        "| :--- | :--- | :--- | :--- | :---: | :---: | ---: | :---: |",
    ]
    for item in rule_results:
        exp = (
            f"HTTP {item['expected_http']}"
            if item["expected_http"] != 200
            else f"{item['expected_overall_status']}"
        )
        act = (
            f"HTTP {item['actual_http']}"
            if item["actual_http"] != 200
            else f"{item['actual_overall_status']}"
        )
        lines.append(
            f"| {item['id']} | {item['scenario']} | {exp} | {act} | "
            f"{'是' if item['actual_conflict'] else '否'} | "
            f"{'有' if item['actual_has_actions'] else '无'} | "
            f"{item['latency_ms']:.3f} | {'PASS' if item['passed'] else 'FAIL'} |"
        )

    if rag_results is not None:
        rag_by_id = {row["id"]: row["modes"] for row in rag_results}
        lines.extend(
            [
                "",
                "## 在线纯 RAG（" + "/".join(modes) + "）补充对照",
                "",
                "| 编号 | " + " | ".join(f"{m} 关键词覆盖/引用/时延" for m in modes) + " |",
                "| :--- | " + " | ".join(":---" for _ in modes) + " |",
            ]
        )
        for item in rule_results:
            m_map = rag_by_id.get(item["id"], {})
            cols = []
            for mode in modes:
                info = m_map.get(mode, {})
                cols.append(
                    f"{info.get('keyword_recall', 0):.1%} · 引用 {info.get('citation_count', 0)} · {info.get('latency_ms', '-')}ms"
                )
            lines.append(f"| {item['id']} | " + " | ".join(cols) + " |")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="确定性规则引擎离线校验及与纯 RAG 的对照评测"
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--offline",
        action="store_true",
        help="仅执行离线规则引擎断言（默认模式）",
    )
    mode_group.add_argument(
        "--with-rag",
        action="store_true",
        help="连接真实数据库与 LLM，同时运行纯 RAG 对照",
    )
    parser.add_argument(
        "--modes",
        default="G2,AUTO",
        help="配合 --with-rag 使用的问答模式列表，逗号分隔",
    )
    args = parser.parse_args(argv)
    # 评测脚本默认关闭官网实时检索并禁用外网兜底。
    os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] = "false"

    # 仅离线模式注入占位环境变量，避免覆盖 .env 中的 PostgreSQL 等真实配置。
    if not args.with_rag:
        os.environ.setdefault("JWT_SECRET", "offline-eval-secret-placeholder")
        os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite://")
        os.environ.setdefault("ADMIN_PASSWORD", "offline-eval-admin-pass")

    cases = _load_cases(args.dataset)
    rule_results = evaluate_rules_offline(cases)
    modes = [item.strip().upper() for item in args.modes.split(",") if item.strip()]

    rag_results: list[dict[str, Any]] | None = None
    if args.with_rag:
        try:
            rag_results = asyncio.run(evaluate_rag_online(cases, modes=modes))
        except Exception as exc:
            print(f"在线 RAG 对照未能执行：{exc}", file=sys.stderr)
            return 1

    args.out.mkdir(parents=True, exist_ok=True)
    summary_md = _render_markdown(
        dataset_path=args.dataset,
        rule_results=rule_results,
        rag_results=rag_results,
        modes=modes,
    )
    (args.out / "summary.md").write_text(summary_md, encoding="utf-8")
    (args.out / "results.json").write_text(
        json.dumps(
            {
                "generated_at": datetime.now(UTC).isoformat(),
                "mode": "with_rag" if args.with_rag else "offline_rules_only",
                "total": len(rule_results),
                "passed": sum(1 for r in rule_results if r["passed"]),
                "rule_results": rule_results,
                "rag_results": rag_results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    passed = sum(1 for item in rule_results if item["passed"])
    print(f"确定性规则对照验证完成：通过 {passed}/{len(rule_results)}")
    print(f"报告已写入：{(args.out / 'summary.md').as_posix()}")
    return 0 if passed == len(rule_results) else 1


if __name__ == "__main__":
    sys.exit(main())
