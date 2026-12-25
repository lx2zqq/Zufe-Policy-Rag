"""读取人工复核 CSV，计算自动评分与人工评分的一致性 Cohen's kappa。"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

try:
    from eval.metrics import cohens_kappa
except ImportError:  # pragma: no cover - 脚本入口
    from metrics import cohens_kappa

LABEL_ALIASES = {
    "1": "correct",
    "correct": "correct",
    "true": "correct",
    "对": "correct",
    "正确": "correct",
    "完全正确": "correct",
    "0": "wrong",
    "wrong": "wrong",
    "false": "wrong",
    "错": "wrong",
    "错误": "wrong",
    "partial": "partial",
    "部分": "partial",
    "部分正确": "partial",
}
EMPTY_LABELS = {"", "nan", "none", "null", "-"}


def normalize_label(value: str | None) -> str | None:
    raw = (value or "").strip().lower()
    if raw in EMPTY_LABELS:
        return None
    return LABEL_ALIASES.get(raw, raw)


def load_reviews(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def evaluate(
    path: Path,
    *,
    auto_column: str = "auto_label",
    modes: set[str] | None = None,
) -> dict[str, object]:
    rows = load_reviews(path)
    if rows:
        fieldnames = set(rows[0].keys())
        missing_columns = [col for col in (auto_column, "human_label") if col not in fieldnames]
        if missing_columns:
            raise ValueError(f"复核表缺少必要列：{', '.join(missing_columns)}")
    if modes:
        rows = [row for row in rows if (row.get("mode") or "").strip().upper() in modes]
    auto_labels: list[str] = []
    human_labels: list[str] = []
    skipped = 0
    for row in rows:
        auto = normalize_label(row.get(auto_column))
        human = normalize_label(row.get("human_label"))
        if auto is None or human is None:
            skipped += 1
            continue
        auto_labels.append(auto)
        human_labels.append(human)
    result = cohens_kappa(auto_labels, human_labels)
    result.update(
        {
            "source": str(path),
            "auto_column": auto_column,
            "modes_filter": sorted(modes) if modes else None,
            "total_rows": len(rows),
            "reviewed_rows": len(auto_labels),
            "skipped_rows": skipped,
            "auto_label_distribution": dict(Counter(auto_labels)),
            "human_label_distribution": dict(Counter(human_labels)),
        }
    )
    return result


def render(result: dict[str, object]) -> str:
    kappa = result.get("kappa")
    auto_column = result.get("auto_column") or "auto_label"
    modes_filter = result.get("modes_filter")
    lines = [
        "# 人工复核一致性报告（Cohen's kappa）",
        "",
        f"- 复核文件：`{result['source']}`",
        f"- 对比自动列：`{auto_column}`",
    ]
    if modes_filter:
        lines.append(f"- 过滤模式：{', '.join(modes_filter)}")
    lines.extend(
        [
            f"- CSV 总行数：{result['total_rows']}",
            f"- 已回填并参与计算：{result['reviewed_rows']}",
            f"- 未回填跳过：{result['skipped_rows']}",
        ]
    )
    if kappa is None:
        lines.append("- 结论：尚未回填 `human_label`，无法计算 kappa。")
        return "\n".join(lines)
    lines.extend(
        [
            f"- 观察一致率：{float(result['observed_agreement']):.3f}",
            f"- 期望一致率：{float(result['expected_agreement']):.3f}",
            f"- **Cohen's kappa：{float(kappa):.3f}**",
            f"- 标签集合：{', '.join(result.get('labels') or [])}",
            f"- 自动标签分布：{result['auto_label_distribution']}",
            f"- 人工标签分布：{result['human_label_distribution']}",
            "",
            "| 自动 \\ 人工 | "
            + " | ".join(result.get("labels") or [])
            + " |",
            "| :--- | " + " | ".join(["---:"] * len(result.get("labels") or [])) + " |",
        ]
    )
    confusion = result.get("confusion") or {}
    for auto_label in result.get("labels") or []:
        row = confusion.get(auto_label, {}) if isinstance(confusion, dict) else {}
        lines.append(
            f"| {auto_label} | "
            + " | ".join(str(row.get(label, 0)) for label in result.get("labels") or [])
            + " |"
        )
    interpretation = (
        "几乎完全一致" if float(kappa) >= 0.81
        else "高度一致" if float(kappa) >= 0.61
        else "中等一致" if float(kappa) >= 0.41
        else "一般一致" if float(kappa) >= 0.21
        else "一致性较低"
    )
    lines.append(f"\n> 参考 Landis & Koch 标准：{interpretation}。")
    return "\n".join(lines)


def _parse_modes(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    modes = {item.strip().upper() for item in raw.split(",") if item.strip()}
    return modes or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="计算人工复核与自动评分的 Cohen's kappa")
    parser.add_argument(
        "csv_path",
        nargs="?",
        type=Path,
        default=Path("eval/results/holdout_v1_20261224/human_review_sample.csv"),
        help="run_eval.py 输出的 human_review_sample.csv",
    )
    parser.add_argument(
        "--column",
        choices=("auto_label", "rule_label", "judge_label"),
        default="auto_label",
        help="与 human_label 对比的自动评分列，默认 auto_label",
    )
    parser.add_argument(
        "--modes",
        type=str,
        default=None,
        help="可选：仅统计指定模式（逗号分隔，例如 G2,G3,AUTO）",
    )
    parser.add_argument("--out", type=Path, help="可选：将报告写入 Markdown 文件")
    parser.add_argument("--json-out", type=Path, help="可选：将结构化结果写入 JSON 文件")
    args = parser.parse_args(argv)

    if not args.csv_path.exists():
        print(f"复核文件不存在：{args.csv_path}", file=sys.stderr)
        return 1
    try:
        result = evaluate(
            args.csv_path,
            auto_column=args.column,
            modes=_parse_modes(args.modes),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    report = render(result)
    print(report)
    if args.out and result["reviewed_rows"]:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report + "\n", encoding="utf-8")
        print(f"\n报告已写入：{args.out}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"结构化结果：{args.json_out}")
    elif result["reviewed_rows"]:
        json_name = (
            "kappa_report.json"
            if args.column == "auto_label"
            else f"kappa_report_{args.column}.json"
        )
        json_path = args.csv_path.with_name(json_name)
        json_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"结构化结果：{json_path}")
    return 0 if result["reviewed_rows"] else 1


if __name__ == "__main__":
    sys.exit(main())
