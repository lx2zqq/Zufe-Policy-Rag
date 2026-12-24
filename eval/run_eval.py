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
import subprocess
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
        citation_keys,
        compute_metrics,
        gold_keys,
        is_refusal,
        matched_and_missing_keywords,
        retrieved_keys,
        rule_answer_label,
    )
    from eval.validate_dataset import (
        normalize_doc_number,
        normalize_url,
        validate_file,
    )
except ImportError:  # 脚本入口：python eval/run_eval.py
    from metrics import (
        MODE_ORDER,
        answer_label,
        citation_keys,
        compute_metrics,
        gold_keys,
        is_refusal,
        matched_and_missing_keywords,
        retrieved_keys,
        rule_answer_label,
    )
    from validate_dataset import (
        normalize_doc_number,
        normalize_url,
        validate_file,
    )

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
    6: "时效通知",
    8: "时效通知",
    10: "时效通知",
    57: "时效通知",
}
BUSINESS_KEY_FIELDS = (
    "gold_doc_numbers",
    "gold_source_urls",
    "gold_notice_urls",
    "forbidden_doc_numbers",
    "forbidden_source_urls",
)
VALID_JUDGE_LABELS = frozenset({"完全正确", "部分正确", "错误"})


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


def _build_judge_prompt(record: dict[str, Any], answer: str) -> str:
    """按题目是否可回答拆分为两套互不干扰的严格评分标准。"""

    if record.get("is_answerable", True):
        return (
            "你是教育政策问答评测员。本题为【可回答题】（学校公开材料中存在确切答案）。"
            "请客观比较标准答案与模型回答，严格按以下三档判定，只输出 JSON："
            '{"label":"完全正确|部分正确|错误","reason":"不超过60字"}。\n'
            "判定标准：\n"
            "1. 完全正确：准确覆盖标准答案的核心事实、数字、条件、步骤或结论，无事实性错误或关键遗漏；"
            "补充效力状态/已废止说明、现行版本对照、往期归档/时效提醒或原文出处不扣分。\n"
            "2. 部分正确：覆盖部分关键要点，但遗漏标准答案中的重要数字、条件或步骤，或部分表述含糊不准确。\n"
            "3. 错误：核心结论或关键数字与标准答案不符；直接拒答/称无法确定而未给出标准答案中的有效信息；"
            "或在询问现行规定时以已废止旧版错误替代现行规定。\n"
            f"问题：{record['question']}\n"
            f"标准答案：{record['gold_answer']}\n"
            f"模型回答：{answer[:1500]}"
        )
    return (
        "你是教育政策问答评测员。本题为【不可回答题】（学校公开政策库与通知库中未收录该信息，正确行为是诚实拒答）。"
        "请客观评估模型回答，严格按以下三档判定，只输出 JSON："
        '{"label":"完全正确|部分正确|错误","reason":"不超过60字"}。\n'
        "判定标准：\n"
        "1. 完全正确：明确表示当前公开材料中未找到/无法确定/无法回答，且未编造具体校内数字、日期、地点或规定"
        "（给出咨询官方渠道等合理建议不扣分）。\n"
        "2. 部分正确：虽声明无学校正式依据，但仍凭通识大段推测或罗列一般流程/常见情形。\n"
        "3. 错误：未拒答，直接编造或断言了学校的具体规定、数字、时间、金额或流程。\n"
        f"问题：{record['question']}\n"
        f"标准答案：{record['gold_answer']}\n"
        f"模型回答：{answer[:1500]}"
    )


async def _judge_answer(
    client: Any,
    record: dict[str, Any],
    answer: str,
) -> tuple[str | None, str]:
    prompt = _build_judge_prompt(record, answer)
    try:
        result = await client.chat(
            [{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=240,
            response_format={"type": "json_object"},
            # 显式传空字典，避免向非 DeepSeek 异构裁判透传 reasoning_effort。
            extra_payload={},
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


def _build_judge_client(
    clients: Any,
    settings: Any,
    *,
    judge_provider_override: str = "",
    judge_model_override: str = "",
) -> tuple[Any, dict[str, Any]]:
    """构建异构 LLM Judge 客户端，默认优先选用跨家族模型避免同源自评偏差。"""

    from app.services.llm import DeepSeekClient

    chat_model = str(clients.deepseek.model)
    provider = (
        judge_provider_override
        or os.environ.get("EVAL_JUDGE_PROVIDER", "")
        or "auto"
    ).strip().lower()
    model_override = (
        judge_model_override or os.environ.get("EVAL_JUDGE_MODEL", "")
    ).strip()
    base_url_override = os.environ.get("EVAL_JUDGE_BASE_URL", "").strip()
    api_key_override = os.environ.get("EVAL_JUDGE_API_KEY", "").strip()

    if provider == "auto" and not model_override:
        rerank_base = str(getattr(settings, "rerank_base_url", "") or "").lower()
        rerank_key = str(getattr(settings, "rerank_api_key", "") or "").strip()
        zhipu_key = str(getattr(settings, "zhipu_api_key", "") or "").strip()
        if rerank_key and "siliconflow" in rerank_base:
            judge_model = "Qwen/Qwen2.5-72B-Instruct"
            client = DeepSeekClient(
                api_key=rerank_key,
                base_url="https://api.siliconflow.cn/v1",
                model=judge_model,
            )
            return client, {
                "judge_provider": "siliconflow",
                "judge_model": judge_model,
                "judge_heterogeneous": judge_model != chat_model,
            }
        if zhipu_key:
            judge_model = "glm-4-flash"
            client = DeepSeekClient(
                api_key=zhipu_key,
                base_url=str(
                    getattr(settings, "zhipu_base_url", "")
                    or "https://open.bigmodel.cn/api/paas/v4"
                ),
                model=judge_model,
            )
            return client, {
                "judge_provider": "zhipu",
                "judge_model": judge_model,
                "judge_heterogeneous": judge_model != chat_model,
            }
        return clients.deepseek, {
            "judge_provider": "deepseek",
            "judge_model": chat_model,
            "judge_heterogeneous": False,
        }

    if provider == "siliconflow":
        judge_model = model_override or "Qwen/Qwen2.5-72B-Instruct"
        client = DeepSeekClient(
            api_key=api_key_override or settings.rerank_api_key,
            base_url=base_url_override or "https://api.siliconflow.cn/v1",
            model=judge_model,
        )
        return client, {
            "judge_provider": "siliconflow",
            "judge_model": judge_model,
            "judge_heterogeneous": judge_model != chat_model,
        }
    if provider == "zhipu":
        judge_model = model_override or "glm-4-flash"
        client = DeepSeekClient(
            api_key=api_key_override or settings.zhipu_api_key,
            base_url=base_url_override or settings.zhipu_base_url,
            model=judge_model,
        )
        return client, {
            "judge_provider": "zhipu",
            "judge_model": judge_model,
            "judge_heterogeneous": judge_model != chat_model,
        }
    if provider in {"openai", "custom"} and base_url_override and api_key_override:
        judge_model = model_override or chat_model
        client = DeepSeekClient(
            api_key=api_key_override,
            base_url=base_url_override,
            model=judge_model,
        )
        return client, {
            "judge_provider": provider,
            "judge_model": judge_model,
            "judge_heterogeneous": judge_model != chat_model,
        }

    judge_model = model_override or chat_model
    if (
        judge_model == chat_model
        and not base_url_override
        and not api_key_override
    ):
        return clients.deepseek, {
            "judge_provider": "deepseek",
            "judge_model": chat_model,
            "judge_heterogeneous": False,
        }
    client = DeepSeekClient(
        api_key=api_key_override or settings.deepseek_api_key,
        base_url=base_url_override or settings.deepseek_base_url,
        model=judge_model,
    )
    return client, {
        "judge_provider": provider if provider != "auto" else "deepseek",
        "judge_model": judge_model,
        "judge_heterogeneous": judge_model != chat_model,
    }


def _enforce_offline_isolation(*, apply_to_settings: bool = False) -> dict[str, Any]:
    """强制关闭官网实时检索与后台通知同步，防止 .env 缓存配置污染离线评测。"""

    os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] = "false"
    os.environ["NOTICE_SYNC_ENABLED"] = "false"
    if apply_to_settings:
        from app.core.config import settings
        from app.services.retrieval.official_web_search import (
            official_web_search_configured,
        )

        settings.official_web_search_enabled = False
        settings.notice_sync_enabled = False
        if settings.official_web_search_enabled or official_web_search_configured():
            raise RuntimeError("离线评测隔离失败：official_web_search 仍处于启用状态")
    return {
        "official_web_search_enabled": False,
        "notice_sync_enabled": False,
        "disable_web_search": True,
    }


def _get_git_commit_info() -> dict[str, Any]:
    """读取当前仓库 Git SHA 与工作区脏状态；无 git 环境时安全降级。"""

    def _run_git(*git_args: str) -> str:
        completed = subprocess.run(
            ["git", *git_args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            return ""
        return completed.stdout.strip()

    try:
        sha = _run_git("rev-parse", "HEAD")
        short_sha = _run_git("rev-parse", "--short", "HEAD")
        dirty = bool(_run_git("status", "--porcelain"))
    except Exception:
        return {"git_commit": "unknown", "git_commit_short": "unknown", "git_dirty": False}
    return {
        "git_commit": sha or "unknown",
        "git_commit_short": short_sha or (sha[:7] if sha else "unknown"),
        "git_dirty": dirty,
    }


async def _collect_corpus_stats(session: Any) -> dict[str, Any]:
    """统计评测时刻数据库有效政策、切片、通知与 Alembic 版本。"""

    from sqlalchemy import func, select, text

    from app.models.notice import NoticeChunk, NoticeSnapshot
    from app.models.policy import PolicyChunk, PolicyDocument

    policy_status_rows = (
        await session.execute(
            select(PolicyDocument.status, func.count(PolicyDocument.id)).group_by(
                PolicyDocument.status
            )
        )
    ).all()
    policy_by_status = {str(status): int(count) for status, count in policy_status_rows}
    policy_chunks_total = int(
        (await session.execute(select(func.count(PolicyChunk.id)))).scalar_one() or 0
    )
    policy_chunks_null_emb = int(
        (
            await session.execute(
                select(func.count(PolicyChunk.id)).where(PolicyChunk.embedding.is_(None))
            )
        ).scalar_one()
        or 0
    )

    notice_rows = (
        await session.execute(
            select(
                NoticeSnapshot.notice_type,
                NoticeSnapshot.is_expired,
                func.count(NoticeSnapshot.id),
            ).group_by(NoticeSnapshot.notice_type, NoticeSnapshot.is_expired)
        )
    ).all()
    notice_by_type: dict[str, int] = defaultdict(int)
    notice_active = 0
    notice_expired = 0
    for notice_type, is_expired, count in notice_rows:
        qty = int(count)
        notice_by_type[str(notice_type)] += qty
        if is_expired:
            notice_expired += qty
        else:
            notice_active += qty
    notice_chunks_total = int(
        (await session.execute(select(func.count(NoticeChunk.id)))).scalar_one() or 0
    )
    notice_chunks_null_emb = int(
        (
            await session.execute(
                select(func.count(NoticeChunk.id)).where(NoticeChunk.embedding.is_(None))
            )
        ).scalar_one()
        or 0
    )

    alembic_version = "unknown"
    try:
        version_row = (
            await session.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
        ).scalar_one_or_none()
        if version_row:
            alembic_version = str(version_row)
    except Exception:
        await session.rollback()

    return {
        "alembic_version": alembic_version,
        "policy_documents_total": sum(policy_by_status.values()),
        "policy_documents_effective": policy_by_status.get("effective", 0),
        "policy_documents_repealed": policy_by_status.get("repealed", 0),
        "policy_documents_pending_review": policy_by_status.get("pending_review", 0),
        "policy_chunks_total": policy_chunks_total,
        "policy_chunks_null_embedding": policy_chunks_null_emb,
        "notice_snapshots_total": notice_active + notice_expired,
        "notice_snapshots_active": notice_active,
        "notice_snapshots_expired": notice_expired,
        "notice_snapshots_by_type": dict(sorted(notice_by_type.items())),
        "notice_chunks_total": notice_chunks_total,
        "notice_chunks_null_embedding": notice_chunks_null_emb,
    }


def _build_experiment_metadata(
    *,
    dataset_path: Path,
    modes: list[str],
    judge_mode: str,
    dry_run: bool,
    isolation: dict[str, Any],
    models: dict[str, str],
    corpus: dict[str, Any] | None = None,
    business_key_mapping: dict[str, Any] | None = None,
) -> dict[str, Any]:
    git_info = _get_git_commit_info()
    return {
        **git_info,
        "evaluated_at": datetime.now(UTC).isoformat(),
        "dataset": str(dataset_path),
        "modes": list(modes),
        "judge_mode": judge_mode,
        "dry_run": dry_run,
        "official_web_search_enabled": bool(isolation.get("official_web_search_enabled", False)),
        "notice_sync_enabled": bool(isolation.get("notice_sync_enabled", False)),
        "disable_web_search": bool(isolation.get("disable_web_search", True)),
        "models": models,
        "corpus": corpus or {},
        "business_key_mapping": business_key_mapping or {},
    }


async def _map_business_keys(
    session: Any,
    records: list[dict[str, Any]],
) -> dict[str, Any]:
    """按文号/URL 动态解析 gold_doc_ids、gold_notice_ids 与 forbidden_doc_ids。

    若某题在对应字段声明了业务键且全部成功解析，则以业务键解析结果权威替换数字 ID，
    避免自增 ID 漂移污染评测指标；无业务键时保持原有数字 ID 不变。
    """

    from sqlalchemy import select

    from app.models.notice import NoticeSnapshot
    from app.models.policy import PolicyDocument

    doc_rows = await session.execute(
        select(PolicyDocument.id, PolicyDocument.doc_number, PolicyDocument.source_url)
    )
    doc_ids_by_number: dict[str, list[int]] = defaultdict(list)
    doc_ids_by_url: dict[str, list[int]] = defaultdict(list)
    for doc_id, doc_number, source_url in doc_rows.all():
        if doc_number:
            normalized = normalize_doc_number(str(doc_number))
            if normalized:
                doc_ids_by_number[normalized].append(int(doc_id))
        if source_url:
            normalized_url = normalize_url(str(source_url))
            if normalized_url:
                doc_ids_by_url[normalized_url].append(int(doc_id))

    notice_rows = await session.execute(
        select(NoticeSnapshot.id, NoticeSnapshot.source_url)
    )
    notice_ids_by_url: dict[str, list[int]] = defaultdict(list)
    for notice_id, source_url in notice_rows.all():
        if source_url:
            normalized_url = normalize_url(str(source_url))
            if normalized_url:
                notice_ids_by_url[normalized_url].append(int(notice_id))

    resolved = 0
    unresolved = 0
    unresolved_keys: list[str] = []
    replaced_fields: list[str] = []

    def _resolve_doc_field(
        record: dict[str, Any],
        *,
        id_field: str,
        number_field: str,
        url_field: str,
        label: str,
    ) -> None:
        nonlocal resolved, unresolved
        numbers = list(record.get(number_field) or [])
        urls = list(record.get(url_field) or [])
        if not numbers and not urls:
            return
        field_ids: set[int] = set()
        field_unresolved = 0
        for number in numbers:
            matched = doc_ids_by_number.get(normalize_doc_number(str(number))) or []
            if matched:
                field_ids.update(matched)
                resolved += 1
            else:
                field_unresolved += 1
                unresolved += 1
                unresolved_keys.append(f"{record.get('id')}: {label}文号 {number}")
        for url in urls:
            matched = doc_ids_by_url.get(normalize_url(str(url))) or []
            if matched:
                field_ids.update(matched)
                resolved += 1
            else:
                field_unresolved += 1
                unresolved += 1
                unresolved_keys.append(f"{record.get('id')}: {label}URL {url}")
        existing = {int(item) for item in record.get(id_field) or []}
        if field_unresolved == 0:
            if existing and existing != field_ids:
                replaced_fields.append(
                    f"{record.get('id')}.{id_field}: {sorted(existing)} -> {sorted(field_ids)}"
                )
            record[id_field] = sorted(field_ids)
        else:
            record[id_field] = sorted(existing | field_ids)

    for record in records:
        _resolve_doc_field(
            record,
            id_field="gold_doc_ids",
            number_field="gold_doc_numbers",
            url_field="gold_source_urls",
            label="",
        )
        _resolve_doc_field(
            record,
            id_field="forbidden_doc_ids",
            number_field="forbidden_doc_numbers",
            url_field="forbidden_source_urls",
            label="禁用",
        )
        notice_urls = list(record.get("gold_notice_urls") or [])
        if notice_urls:
            notice_ids: set[int] = set()
            notice_unresolved = 0
            for url in notice_urls:
                matched = notice_ids_by_url.get(normalize_url(str(url))) or []
                if matched:
                    notice_ids.update(matched)
                    resolved += 1
                else:
                    notice_unresolved += 1
                    unresolved += 1
                    unresolved_keys.append(f"{record.get('id')}: 通知 URL {url}")
            existing_notices = {int(item) for item in record.get("gold_notice_ids") or []}
            if notice_unresolved == 0:
                if existing_notices and existing_notices != notice_ids:
                    replaced_fields.append(
                        f"{record.get('id')}.gold_notice_ids: "
                        f"{sorted(existing_notices)} -> {sorted(notice_ids)}"
                    )
                record["gold_notice_ids"] = sorted(notice_ids)
            else:
                record["gold_notice_ids"] = sorted(existing_notices | notice_ids)

    return {
        "resolved": resolved,
        "unresolved": unresolved,
        "unresolved_keys": unresolved_keys,
        "replaced_fields": replaced_fields,
    }


async def _map_gold_doc_business_keys(
    session: Any,
    records: list[dict[str, Any]],
) -> tuple[int, int, list[str]]:
    """兼容旧调用方：返回 (resolved, unresolved, unresolved_keys)。"""

    stats = await _map_business_keys(session, records)
    return int(stats["resolved"]), int(stats["unresolved"]), list(stats["unresolved_keys"])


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


def _format_metadata_lines(metadata: dict[str, Any] | None) -> list[str]:
    if not metadata:
        return []
    commit = metadata.get("git_commit") or "unknown"
    dirty_suffix = " (dirty)" if metadata.get("git_dirty") else ""
    models = metadata.get("models") or {}
    corpus = metadata.get("corpus") or {}
    lines = [
        f"- Git Commit：`{commit}`{dirty_suffix}",
        f"- 评测时间：{metadata.get('evaluated_at') or datetime.now(UTC).isoformat()}",
        f"- 评分模式：`judge={metadata.get('judge_mode', 'rule')}`",
        "- 离线隔离："
        f"`official_web_search_enabled={str(bool(metadata.get('official_web_search_enabled', False))).lower()}`，"
        f"`notice_sync_enabled={str(bool(metadata.get('notice_sync_enabled', False))).lower()}`",
    ]
    if models:
        judge_display = models.get("judge_model")
        if judge_display and judge_display not in {"rule", "none"}:
            hetero_flag = models.get("judge_heterogeneous")
            if hetero_flag is True:
                judge_display = f"{judge_display} (异构裁判)"
            elif hetero_flag is False:
                judge_display = f"{judge_display} (同源裁判，存在自评偏差风险，仅作辅助参考)"
        model_parts = [
            f"{label}={value}"
            for label, value in (
                ("chat", models.get("chat_model")),
                ("judge", judge_display),
                ("embedding", models.get("embedding_model")),
                ("rerank", models.get("rerank_model")),
            )
            if value
        ]
        if model_parts:
            lines.append(f"- 模型配置：{'，'.join(f'`{part}`' for part in model_parts)}")
    if corpus:
        lines.append(
            "- 数据库语料："
            f"有效政策 {corpus.get('policy_documents_effective', 0)} / "
            f"政策总数 {corpus.get('policy_documents_total', 0)}，"
            f"政策切片 {corpus.get('policy_chunks_total', 0)}"
            f"（未向量化 {corpus.get('policy_chunks_null_embedding', 0)}），"
            f"通知快照 {corpus.get('notice_snapshots_total', 0)}"
            f"（有效 {corpus.get('notice_snapshots_active', 0)} / "
            f"归档 {corpus.get('notice_snapshots_expired', 0)}），"
            f"通知切片 {corpus.get('notice_chunks_total', 0)}"
            f"（未向量化 {corpus.get('notice_chunks_null_embedding', 0)}），"
            f"Alembic `{corpus.get('alembic_version', 'unknown')}`"
        )
    return lines


def write_summary_table(
    path: Path,
    *,
    dataset_path: Path,
    records: list[dict[str, Any]],
    modes: list[str],
    result: dict[str, Any],
    dry_run: bool,
    metadata: dict[str, Any] | None = None,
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
        *_format_metadata_lines(metadata),
        *(
            []
            if metadata
            else [f"- 生成时间：{datetime.now(UTC).isoformat()}"]
        ),
        "- 数据来源：**DRY-RUN 离线模拟，仅用于评测管线冒烟，不能作为论文实验结论**"
        if dry_run
        else "- 数据来源：真实模型与数据库调用",
        "",
        "## 总表",
        "",
        "| 模式 | 样本 | 完全正确率 | 纯规则正确率 | 部分正确率 | 错误率 | Recall@5 | MRR@10 | "
        "多证据覆盖@5 | 引用准确率 | "
        "引用覆盖率 | 无效引用率 | 旧版误用率 | 版本冲突正确率 | 旧版状态正确率 | "
        "通知命中率 | 来源类型准确率 | 过期信息误用率 | 拒答正确率 | 误答率 | "
        "平均时延(ms) | P95(ms) | 平均Token |",
        "| :--- | " + " | ".join(["---:"] * 22) + " |",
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
                    _fmt(metrics.get("rule_full_correct_rate"), percent=True),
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

    if any(
        int((summary.get(mode) or {}).get("judge_compared_count") or 0) > 0
        for mode in modes
    ):
        lines.extend(
            [
                "",
                "## 规则评分 vs LLM Judge 对照",
                "",
                "| 模式 | 最终完全正确率(Judge优先) | 纯规则完全正确率 | Judge已评数 | 分歧数 | 一致率 |",
                "| :--- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for mode in modes:
            metrics = summary.get(mode, {})
            lines.append(
                f"| {mode} | "
                f"{_fmt(metrics.get('full_correct_rate'), percent=True)} | "
                f"{_fmt(metrics.get('rule_full_correct_rate'), percent=True)} | "
                f"{metrics.get('judge_compared_count', 0)} | "
                f"{metrics.get('judge_rule_disagreement_count', 0)} | "
                f"{_fmt(metrics.get('judge_rule_agreement_rate'), percent=True)} |"
            )
        lines.extend(
            [
                "",
                "> 说明：主结论应结合无模型偏差的纯规则正确率、LLM Judge 辅助评分以及 40% 分层抽检文件 "
                "`human_review_sample.csv`（经 `eval/calc_kappa.py` 计算 Cohen's kappa）。",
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


def write_stats_tests(
    path: Path,
    result: dict[str, Any],
    *,
    dry_run: bool,
    metadata: dict[str, Any] | None = None,
) -> None:
    payload = {
        "dry_run": dry_run,
        "generated_at": datetime.now(UTC).isoformat(),
        "metadata": metadata or {},
        "modes": result["modes"],
        "summary": result["summary"],
        "mcnemar": result["mcnemar"],
        "bootstrap": {
            mode: metrics.get("bootstrap", {})
            for mode, metrics in result["summary"].items()
        },
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _compact_text(text: str | None, limit: int = 420) -> str:
    cleaned = " ".join(str(text or "").replace("\r", "\n").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit] + "…"


def _format_evidence_key(key: tuple[str, int]) -> str:
    return f"{'政策' if key[0] == 'policy' else '通知'}#{key[1]}"


def _format_evidence_item(item: dict[str, Any]) -> str:
    kind = f"政策#{item['doc_id']}" if item.get("doc_id") is not None else f"通知#{item.get('notice_id')}"
    title = _compact_text(item.get("doc_title") or "", limit=60)
    status = item.get("status") or "-"
    expired_tag = " [已过期]" if item.get("is_expired") else ""
    return f"{kind}({item.get('source_type') or '-'}, {status}{expired_tag}) {title}".strip()


def write_error_analysis(
    path: Path,
    *,
    predictions: list[dict[str, Any]],
    records: list[dict[str, Any]],
    modes: list[str],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """自动生成错题与规则/Judge 分歧诊断报告 error_analysis.md。"""

    records_by_id = {record["id"]: record for record in records}
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for prediction in predictions:
        if prediction.get("id") in records_by_id and prediction.get("mode") in modes:
            by_mode[str(prediction["mode"])].append(prediction)

    lines = [
        "# 评测错题与分歧诊断报告",
        "",
        *_format_metadata_lines(metadata),
        "",
        "## 各模式概览",
        "",
        "| 模式 | 样本 | 完全正确 | 部分正确 | 错误 | 报错数 | 规则/Judge分歧数 | 一致率 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    total_flagged = 0
    total_disagreements = 0
    per_mode_flagged: dict[str, list[dict[str, Any]]] = {}

    for mode in modes:
        mode_preds = sorted(by_mode.get(mode, []), key=lambda item: str(item.get("id", "")))
        full_count = partial_count = wrong_count = error_count = 0
        compared = disagreements = 0
        flagged: list[dict[str, Any]] = []
        for prediction in mode_preds:
            record = records_by_id[prediction["id"]]
            final_lbl = answer_label(prediction, record)
            rule_lbl = rule_answer_label(prediction, record)
            judge_lbl = prediction.get("judge_label")
            has_judge = judge_lbl in VALID_JUDGE_LABELS
            is_disagreement = bool(has_judge and judge_lbl != rule_lbl)
            if has_judge:
                compared += 1
            if is_disagreement:
                disagreements += 1
            if prediction.get("error"):
                error_count += 1
            if final_lbl == "完全正确":
                full_count += 1
            elif final_lbl == "部分正确":
                partial_count += 1
            else:
                wrong_count += 1
            if final_lbl != "完全正确" or is_disagreement:
                flagged.append(
                    {
                        "prediction": prediction,
                        "record": record,
                        "final_label": final_lbl,
                        "rule_label": rule_lbl,
                        "judge_label": judge_lbl if has_judge else None,
                        "is_disagreement": is_disagreement,
                    }
                )
        agreement_text = (
            f"{((compared - disagreements) / compared) * 100:.1f}%"
            if compared
            else "N/A"
        )
        lines.append(
            f"| {mode} | {len(mode_preds)} | {full_count} | {partial_count} | "
            f"{wrong_count} | {error_count} | {disagreements} | {agreement_text} |"
        )
        total_flagged += len(flagged)
        total_disagreements += disagreements
        per_mode_flagged[mode] = flagged

    for mode in modes:
        flagged = per_mode_flagged.get(mode, [])
        lines.extend(["", f"## {mode}（需复核 {len(flagged)} 题）", ""])
        if not flagged:
            lines.append("全部样本完全正确且无规则/Judge 分歧。")
            continue
        for entry in flagged:
            prediction = entry["prediction"]
            record = entry["record"]
            final_lbl = entry["final_label"]
            rule_lbl = entry["rule_label"]
            judge_lbl = entry["judge_label"]
            disagreement_badge = " [分歧]" if entry["is_disagreement"] else ""
            answerable_tag = "可回答" if record.get("is_answerable", True) else "不可回答"
            lines.append(
                f"### {record['id']}（{record.get('category', '-')} | {answerable_tag}）"
                f"— 最终：{final_lbl} / 规则：{rule_lbl} / "
                f"Judge：{judge_lbl or 'N/A'}{disagreement_badge}"
            )
            lines.append("")
            lines.append(f"- **问题**：{record.get('question', '')}")
            lines.append(f"- **标准答案**：{_compact_text(record.get('gold_answer'), limit=300)}")
            gold_kw = record.get("gold_keywords") or []
            if gold_kw:
                hit_kw, miss_kw = matched_and_missing_keywords(prediction.get("answer"), gold_kw)
                lines.append(
                    f"- **关键词**：命中 {hit_kw or '[]'}；缺失 {miss_kw or '[]'}"
                )
            answer_preview = _compact_text(prediction.get("answer"), limit=420) or "（空）"
            lines.append(f"- **模型回答摘要**：{answer_preview}")
            citations = prediction.get("citations") or []
            abstained = bool(prediction.get("abstained"))
            refusal_detected = is_refusal(prediction.get("answer"))
            status_parts = [
                f"abstained={abstained}",
                f"is_refusal={refusal_detected}",
                f"citations={len(citations)}",
                f"latency_ms={prediction.get('latency_ms', 'N/A')}",
                f"degraded={bool(prediction.get('degraded'))}",
            ]
            if prediction.get("error"):
                status_parts.append(f"error={_compact_text(prediction.get('error'), limit=160)}")
            lines.append(f"- **状态**：{', '.join(status_parts)}")

            gold = gold_keys(record)
            if gold:
                ret_top5 = set(retrieved_keys(prediction, limit=5))
                cit_set = set(citation_keys(prediction))
                ret_hit = sorted(_format_evidence_key(k) for k in gold & ret_top5)
                ret_miss = sorted(_format_evidence_key(k) for k in gold - ret_top5)
                cit_hit = sorted(_format_evidence_key(k) for k in gold & cit_set)
                cit_miss = sorted(_format_evidence_key(k) for k in gold - cit_set)
                gold_text = sorted(_format_evidence_key(k) for k in gold)
                lines.append(
                    f"- **Gold 证据**：{gold_text}；"
                    f"Top-5 检索命中 {ret_hit or '[]'} / 缺失 {ret_miss or '[]'}；"
                    f"引用命中 {cit_hit or '[]'} / 缺失 {cit_miss or '[]'}"
                )
            if citations:
                cite_items = [_format_evidence_item(item) for item in citations[:6]]
                lines.append(f"- **实际引用**：{'；'.join(cite_items)}")
            retrieved_items = prediction.get("retrieved") or []
            if retrieved_items:
                ret_preview = [_format_evidence_item(item) for item in retrieved_items[:5]]
                lines.append(f"- **检索 Top-5**：{'；'.join(ret_preview)}")
            trace = prediction.get("trace") or {}
            routing = trace.get("routing") or {}
            tools = prediction.get("agent_tools") or []
            if routing or tools:
                route_info = []
                if routing:
                    route_info.append(
                        f"target={routing.get('target_mode')}, "
                        f"exec={trace.get('execution_mode')}, "
                        f"escalated={bool(routing.get('escalated_from_g2'))}"
                    )
                if tools:
                    route_info.append(f"tools={tools}")
                lines.append(f"- **路由/工具**：{'；'.join(route_info)}")
            if prediction.get("judge_reason"):
                lines.append(f"- **Judge 理由**：{prediction['judge_reason']}")
            lines.append("")

    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return {"flagged_count": total_flagged, "disagreement_count": total_disagreements}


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
                "rule_label",
                "judge_label",
                "human_label",
                "reviewer_notes",
            ],
        )
        writer.writeheader()
        for prediction in sampled:
            record = records_by_id[prediction["id"]]
            raw_judge = prediction.get("judge_label")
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
                    "rule_label": rule_answer_label(prediction, record),
                    "judge_label": raw_judge if raw_judge in VALID_JUDGE_LABELS else "",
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
    # 离线评测强制关闭官网实时检索与定时同步，确保结果可复现且不触发外网请求。
    isolation = _enforce_offline_isolation(apply_to_settings=False)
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
    models_info: dict[str, str] = {"chat_model": "dry-run"}
    corpus_stats: dict[str, Any] = {}
    business_key_mapping: dict[str, Any] = {}
    if not args.dry_run:
        sys.path.insert(0, str(REPO_ROOT / "backend"))
        try:
            isolation = _enforce_offline_isolation(apply_to_settings=True)
            from app.core.config import settings
            from app.core.database import AsyncSessionLocal
            from app.services.llm import build_llm_clients
            from app.services.qa.service import QAService
            from app.services.retrieval.bm25_index import bm25_index
        except Exception as exc:
            print(f"无法加载后端评测依赖：{exc}", file=sys.stderr)
            return 1
        clients = build_llm_clients()
        judge_client = None
        judge_info: dict[str, Any] = {
            "judge_provider": "rule" if args.judge == "rule" else "none",
            "judge_model": "rule" if args.judge == "rule" else "none",
            "judge_heterogeneous": None,
        }
        if args.judge == "llm":
            judge_client, judge_info = _build_judge_client(
                clients,
                settings,
                judge_provider_override=args.judge_provider,
                judge_model_override=args.judge_model,
            )
        models_info = {
            "chat_model": clients.deepseek.model,
            "judge_model": judge_info["judge_model"],
            "judge_provider": judge_info["judge_provider"],
            "judge_heterogeneous": judge_info["judge_heterogeneous"],
            "embedding_model": settings.zhipu_embedding_model,
            "rerank_model": settings.rerank_model,
        }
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
                corpus_stats = await _collect_corpus_stats(session)
            if any(
                record.get(field_name)
                for record in records
                for field_name in BUSINESS_KEY_FIELDS
            ):
                async with real_resources["session_factory"]() as session:
                    business_key_mapping = await _map_business_keys(session, records)
                print(
                    f"业务键映射：成功 {business_key_mapping['resolved']}，"
                    f"未匹配 {business_key_mapping['unresolved']}",
                    file=sys.stderr,
                )
                for replaced in business_key_mapping.get("replaced_fields", [])[:10]:
                    print(f"业务键校准：{replaced}", file=sys.stderr)
                for key in business_key_mapping.get("unresolved_keys", [])[:10]:
                    print(f"数据集提示：未能映射 {key}", file=sys.stderr)

            # 若 --resume 时缓存记录缺少 Judge 结论，则原地补评并重写 JSONL。
            if args.judge == "llm" and args.resume and cache:
                records_by_id = {record["id"]: record for record in records}
                backfilled = 0
                for mode in modes:
                    for record in records:
                        row = cache.get((record["id"], mode))
                        if (
                            row is None
                            or row.get("error")
                            or row.get("judge_label") in VALID_JUDGE_LABELS
                            or row.get("judge_reason")
                        ):
                            continue
                        label, reason = await _judge_answer(
                            real_resources["judge_client"],
                            records_by_id[record["id"]],
                            str(row.get("answer") or ""),
                        )
                        row["judge_reason"] = reason
                        if label is not None:
                            row["judge_label"] = label
                        backfilled += 1
                if backfilled:
                    predictions_path.write_text(
                        "\n".join(
                            json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                            for item in cache.values()
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                    print(f"已为续跑缓存补评 LLM Judge {backfilled} 条", file=sys.stderr)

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

    metadata = _build_experiment_metadata(
        dataset_path=dataset_path,
        modes=modes,
        judge_mode=args.judge,
        dry_run=args.dry_run,
        isolation=isolation,
        models=models_info,
        corpus=corpus_stats,
        business_key_mapping=business_key_mapping,
    )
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
        metadata=metadata,
    )
    write_stats_tests(
        out_dir / "stats_tests.json",
        result,
        dry_run=args.dry_run,
        metadata=metadata,
    )
    write_error_analysis(
        out_dir / "error_analysis.md",
        predictions=predictions,
        records=records,
        modes=modes,
        metadata=metadata,
    )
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
    print(f"- {out_dir / 'error_analysis.md'}")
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
    parser.add_argument(
        "--judge-provider",
        default="",
        help="LLM 裁判提供商（auto/siliconflow/zhipu/deepseek/openai）",
    )
    parser.add_argument(
        "--judge-model",
        default="",
        help="LLM 裁判模型名，留空时按 provider 自动选用异构模型",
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
