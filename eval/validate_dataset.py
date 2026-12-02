"""评测数据集 JSONL 质检：Schema、ID 唯一性、题型分布与数据库一致性。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:  # 作为脚本运行时 eval/ 在 sys.path；作为包导入时走相对导入。
    from eval.metrics import CATEGORIES, SOURCE_TYPES
except ImportError:  # pragma: no cover - 脚本入口
    from metrics import CATEGORIES, SOURCE_TYPES

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASETS = (
    REPO_ROOT / "eval" / "dataset" / "dev_seed.jsonl",
    REPO_ROOT / "eval" / "dataset" / "test_seed.jsonl",
)
REQUIRED_FIELDS = {
    "id": str,
    "question": str,
    "category": str,
    "user_slots": dict,
    "gold_answer": str,
    "gold_clauses": list,
    "expected_source_type": str,
    "is_answerable": bool,
}
OPTIONAL_FIELDS = {
    # gold_doc_ids 可被业务键替代，由 run_eval.py 在真实评测时映射为数据库 ID。
    "gold_doc_ids": list,
    "gold_doc_numbers": list,
    "gold_source_urls": list,
    "gold_notice_ids": list,
    "gold_keywords": list,
    "tags": list,
    "forbidden_doc_ids": list,
    "expected_tools": list,
    "expected_tool_args": dict,
}
CLAUSE_CORE_RE = re.compile(r"第?\s*([一二三四五六七八九十百零〇\d]+)\s*条?")
NOTICE_TYPE_LABELS = {
    "notice": "时效通知",
    "guide": "办事指南",
    "calendar": "校历",
}


@dataclass
class ValidationReport:
    source: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def render(self) -> str:
        lines = [f"### {self.source}", f"- 题目数：{self.stats.get('total', 0)}"]
        distribution = self.stats.get("categories") or {}
        if distribution:
            lines.append(
                "- 题型分布："
                + "，".join(f"{name} {count}" for name, count in distribution.items())
            )
        answerable = self.stats.get("answerable")
        if answerable is not None:
            lines.append(
                f"- 可回答 {answerable} 题，不可回答 "
                f"{self.stats.get('unanswerable', 0)} 题"
            )
        for warning in self.warnings:
            lines.append(f"- [WARN] {warning}")
        for error in self.errors:
            lines.append(f"- [ERROR] {error}")
        if self.ok and not self.warnings:
            lines.append("- [OK] 校验通过")
        return "\n".join(lines)


def _load_dotenv_value(key: str) -> str | None:
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip() == key:
            return value.strip().strip('"').strip("'")
    return None


def _database_url() -> str | None:
    raw = os.getenv("DATABASE_URL") or _load_dotenv_value("DATABASE_URL")
    if not raw:
        return None
    raw = raw.replace("postgresql+asyncpg://", "postgresql://")
    if urlsplit(raw).scheme not in {"postgres", "postgresql"}:
        return None
    return raw


def _check_list_of(type_name: str, value: Any) -> bool:
    if type_name == "int":
        return all(isinstance(item, int) and not isinstance(item, bool) for item in value)
    return all(isinstance(item, str) and item.strip() for item in value)


def validate_record(
    record: Any,
    *,
    location: str,
    seen_ids: set[str],
    report: ValidationReport,
) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        report.errors.append(f"{location} 不是 JSON 对象")
        return None

    for name, type_name in REQUIRED_FIELDS.items():
        if name not in record:
            report.errors.append(f"{location} 缺少字段 {name}")
            continue
        value = record[name]
        if type_name is bool:
            valid = isinstance(value, bool)
        else:
            valid = isinstance(value, type_name)
        if not valid:
            report.errors.append(f"{location} 字段 {name} 类型应为 {type_name.__name__}")
    for name, type_name in OPTIONAL_FIELDS.items():
        if name in record and not isinstance(record[name], type_name):
            report.errors.append(f"{location} 可选字段 {name} 类型应为 {type_name.__name__}")

    question_id = record.get("id")
    if isinstance(question_id, str):
        if not question_id.strip():
            report.errors.append(f"{location} id 不能为空")
        elif question_id in seen_ids:
            report.errors.append(f"{location} id 重复：{question_id}")
        else:
            seen_ids.add(question_id)
    if not str(record.get("question") or "").strip():
        report.errors.append(f"{location} question 不能为空")
    category = record.get("category")
    if category not in CATEGORIES:
        report.errors.append(f"{location} category 非法：{category!r}")
    expected_source = record.get("expected_source_type")
    if expected_source not in SOURCE_TYPES:
        report.errors.append(f"{location} expected_source_type 非法：{expected_source!r}")
    slots = record.get("user_slots")
    if isinstance(slots, dict):
        grade = slots.get("grade")
        if grade is not None and not (isinstance(grade, str) and re.fullmatch(r"20\d{2}", grade)):
            report.errors.append(f"{location} user_slots.grade 应为四位年份或 null")
        student_type = slots.get("student_type")
        if student_type is not None and not isinstance(student_type, str):
            report.errors.append(f"{location} user_slots.student_type 应为字符串或 null")
    if isinstance(record.get("gold_doc_ids"), list) and not _check_list_of(
        "int", record["gold_doc_ids"]
    ):
        report.errors.append(f"{location} gold_doc_ids 必须全部为整数")
    for field_name in ("gold_notice_ids", "forbidden_doc_ids"):
        if isinstance(record.get(field_name), list) and not _check_list_of(
            "int", record[field_name]
        ):
            report.errors.append(f"{location} {field_name} 必须全部为整数")
    for field_name in (
        "gold_doc_numbers",
        "gold_source_urls",
        "gold_clauses",
        "gold_keywords",
        "tags",
        "expected_tools",
    ):
        if isinstance(record.get(field_name), list) and not _check_list_of(
            "str", record[field_name]
        ):
            report.errors.append(f"{location} {field_name} 必须全部为非空字符串")

    answerable = record.get("is_answerable")
    gold_docs = record.get("gold_doc_ids") or []
    gold_notices = record.get("gold_notice_ids") or []
    # 业务键允许在真实评测时动态映射为数据库 ID，因此也可作为 gold 文档来源。
    gold_doc_keys = (record.get("gold_doc_numbers") or []) + (
        record.get("gold_source_urls") or []
    )
    gold_answer = str(record.get("gold_answer") or "").strip()
    if answerable is True:
        if not gold_answer:
            report.errors.append(f"{location} 可回答题 gold_answer 不能为空")
        if not gold_docs and not gold_notices and not gold_doc_keys:
            report.errors.append(f"{location} 可回答题至少需要一个 gold 文档或通知")
        if expected_source == "无":
            report.errors.append(f"{location} 可回答题 expected_source_type 不能为“无”")
        if expected_source == "正式政策" and not gold_docs and not gold_doc_keys:
            report.errors.append(
                f"{location} 期望正式政策但 gold_doc_ids/gold_doc_numbers/gold_source_urls 均为空"
            )
        if expected_source in {"时效通知", "办事指南", "校历"} and not gold_notices:
            report.errors.append(f"{location} 期望通知类来源但 gold_notice_ids 为空")
    elif answerable is False:
        if gold_docs or gold_notices or gold_doc_keys:
            report.errors.append(f"{location} 不可回答题不应设置 gold 文档/通知")
        if expected_source != "无":
            report.errors.append(f"{location} 不可回答题 expected_source_type 应为“无”")
    if record.get("gold_clauses") and not gold_docs and not gold_doc_keys:
        report.errors.append(
            f"{location} gold_clauses 只能与 gold 文档 ID 或业务键同时使用"
        )
    return record


def validate_records(
    records: list[Any],
    *,
    source: str,
    check_db: bool = False,
) -> ValidationReport:
    report = ValidationReport(source=source)
    seen_ids: set[str] = set()
    valid_records: list[dict[str, Any]] = []
    for index, record in enumerate(records, start=1):
        validated = validate_record(
            record,
            location=f"第 {index} 行",
            seen_ids=seen_ids,
            report=report,
        )
        if validated is not None:
            valid_records.append(validated)

    categories = Counter(
        record.get("category") for record in valid_records if isinstance(record, dict)
    )
    report.stats = {
        "total": len(records),
        "categories": {name: categories.get(name, 0) for name in CATEGORIES},
        "answerable": sum(1 for record in valid_records if record.get("is_answerable") is True),
        "unanswerable": sum(
            1 for record in valid_records if record.get("is_answerable") is False
        ),
    }
    for name in CATEGORIES:
        if categories.get(name, 0) == 0:
            report.warnings.append(f"题型“{name}”没有题目")
    counts = [categories.get(name, 0) for name in CATEGORIES]
    if counts and max(counts) - min(counts) > 3:
        report.warnings.append("题型分布差异超过 3 题，建议补充样本保持均衡")
    questions = Counter(str(record.get("question") or "") for record in valid_records)
    duplicates = [question for question, count in questions.items() if question and count > 1]
    for question in duplicates[:5]:
        report.warnings.append(f"题目重复：{question}")

    if check_db and report.ok:
        asyncio.run(_check_database(valid_records, report))
    return report


def _clause_core(value: str) -> str:
    match = CLAUSE_CORE_RE.search(value)
    return match.group(1) if match else value.strip()


async def _check_database(records: list[dict[str, Any]], report: ValidationReport) -> None:
    try:
        import asyncpg
    except ImportError:
        report.warnings.append("未安装 asyncpg，已跳过数据库一致性校验")
        return
    database_url = _database_url()
    if not database_url:
        report.warnings.append("未找到 DATABASE_URL，已跳过数据库一致性校验")
        return
    try:
        connection = await asyncpg.connect(database_url, timeout=5)
    except Exception as exc:  # 离线环境不阻断 Schema 质检
        report.warnings.append(f"数据库不可用，已跳过一致性校验：{exc}")
        return
    try:
        documents = {
            row["id"]: row
            for row in await connection.fetch(
                "SELECT id, title, status FROM policy_documents"
            )
        }
        notices = {
            row["id"]: row
            for row in await connection.fetch(
                "SELECT id, title, notice_type FROM notice_snapshots"
            )
        }
        chunks = await connection.fetch(
            "SELECT document_id, clause_number FROM policy_chunks"
        )
    finally:
        await connection.close()

    clauses_by_doc: dict[int, set[str]] = {}
    for row in chunks:
        if row["clause_number"]:
            clauses_by_doc.setdefault(row["document_id"], set()).add(row["clause_number"])

    for record in records:
        question_id = record.get("id")
        for doc_id in record.get("gold_doc_ids") or []:
            if doc_id not in documents:
                report.errors.append(f"{question_id}: gold_doc_id {doc_id} 不存在于数据库")
                continue
            document = documents[doc_id]
            if record.get("expected_source_type") == "正式政策" and document["status"] not in {
                "effective",
                "pending_review",
                "repealed",
            }:
                report.warnings.append(
                    f"{question_id}: 文档 {doc_id} 状态异常 {document['status']}"
                )
        for notice_id in record.get("gold_notice_ids") or []:
            if notice_id not in notices:
                report.errors.append(f"{question_id}: gold_notice_id {notice_id} 不存在于数据库")
                continue
            expected = record.get("expected_source_type")
            actual = NOTICE_TYPE_LABELS.get(notices[notice_id]["notice_type"])
            if expected in NOTICE_TYPE_LABELS.values() and expected != actual:
                report.warnings.append(
                    f"{question_id}: 通知 {notice_id} 实际类型为 {actual}，"
                    f"数据集期望 {expected}"
                )
        clause_pool = {
            item
            for doc_id in record.get("gold_doc_ids") or []
            for item in clauses_by_doc.get(doc_id, set())
        }
        for clause in record.get("gold_clauses") or []:
            if not clause_pool:
                report.warnings.append(
                    f"{question_id}: gold 文档没有条款切片，跳过 gold_clauses 校验"
                )
                break
            core = _clause_core(clause)
            if not any(
                core in _clause_core(item) or _clause_core(item) in core
                for item in clause_pool
            ):
                report.errors.append(
                    f"{question_id}: gold 文档中不存在条款 {clause!r}"
                )


def validate_file(path: Path, *, check_db: bool = False) -> ValidationReport:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        report = ValidationReport(source=str(path))
        report.errors.append(f"无法读取文件：{exc}")
        return report

    records: list[Any] = []
    report = ValidationReport(source=str(path))
    for line_number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            report.warnings.append(f"第 {line_number} 行为空行，已忽略")
            continue
        try:
            records.append(json.loads(stripped))
        except json.JSONDecodeError as exc:
            report.errors.append(f"第 {line_number} 行 JSON 解析失败：{exc.msg}")
    if not records:
        report.errors.append("文件没有有效题目")
        return report

    file_report = validate_records(records, source=str(path), check_db=check_db)
    report.errors.extend(file_report.errors)
    report.warnings.extend(file_report.warnings)
    report.stats = file_report.stats
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 eval/dataset JSONL 评测集")
    parser.add_argument(
        "datasets",
        nargs="*",
        type=Path,
        help="JSONL 文件；默认检查 dev_seed.jsonl 与 test_seed.jsonl",
    )
    parser.add_argument("--skip-db", action="store_true", help="跳过数据库一致性校验")
    args = parser.parse_args(argv)

    paths = args.datasets or list(DEFAULT_DATASETS)
    reports = [
        validate_file(path, check_db=not args.skip_db)
        for path in paths
    ]
    print("# 评测数据集校验报告\n")
    for report in reports:
        print(report.render())
        print()

    total_errors = sum(len(report.errors) for report in reports)
    total_warnings = sum(len(report.warnings) for report in reports)
    print(f"结论：{len(reports)} 个文件，{total_errors} 个错误，{total_warnings} 个警告。")
    return 1 if total_errors else 0


if __name__ == "__main__":
    sys.exit(main())
