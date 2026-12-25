"""scripts/load_test.py 与 eval/calc_kappa.py 的离线单元测试。"""

from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval import calc_kappa  # noqa: E402
from scripts import load_test  # noqa: E402


def test_load_test_percentile_and_concurrency_parsing() -> None:
    assert load_test.percentile([], 95) == 0.0
    assert load_test.percentile([42.5], 50) == 42.5
    assert load_test.percentile([10.0, 20.0, 30.0, 40.0], 50) == 25.0
    assert load_test.percentile([10.0, 20.0, 30.0, 40.0], 95) == 38.5
    assert load_test.parse_concurrency_levels("5, 10,20") == [5, 10, 20]
    with pytest.raises(ValueError):
        load_test.parse_concurrency_levels("0")
    with pytest.raises(ValueError):
        load_test.parse_concurrency_levels(" , ")


def test_load_test_read_mix_hits_expected_endpoints_and_handles_errors() -> None:
    seen_paths: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path == "/api/v1/notices":
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(200, json={"ok": True})

    payload = asyncio.run(
        load_test.run_load_test(
            base_url="http://testserver",
            concurrency_levels=[2],
            requests_per_level=6,
            scenario="read_mix",
            transport=httpx.MockTransport(handler),
        )
    )
    assert seen_paths.count("/api/v1/health") == 2
    assert seen_paths.count("/api/v1/policies") == 2
    assert seen_paths.count("/api/v1/notices") == 2

    res = payload["results"][0]
    assert res["total_requests"] == 6
    assert res["success_count"] == 4
    assert res["error_count"] == 2
    assert res["status_counts"] == {"200": 4, "500": 2}
    assert res["rps"] > 0
    assert res["p50_ms"] <= res["p95_ms"] <= res["p99_ms"] <= res["max_ms"]


def test_load_test_qa_sync_and_stream_with_mock_login() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "tok-123"})
        assert request.headers.get("Authorization") == "Bearer tok-123"
        if request.url.path == "/api/v1/qa/ask":
            return httpx.Response(200, json={"answer": "ok"})
        if request.url.path == "/api/v1/qa/stream":
            sse = (
                'event: trace\ndata: {"mode":"AUTO"}\n\n'
                'event: done\ndata: {"status":"completed"}\n\n'
            )
            return httpx.Response(
                200,
                content=sse.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    sync_payload = asyncio.run(
        load_test.run_load_test(
            base_url="http://testserver",
            concurrency_levels=[2],
            requests_per_level=4,
            scenario="qa_sync",
            username="u",
            password="p",
            transport=transport,
        )
    )
    assert sync_payload["results"][0]["success_count"] == 4

    stream_payload = asyncio.run(
        load_test.run_load_test(
            base_url="http://testserver",
            concurrency_levels=[2],
            requests_per_level=4,
            scenario="qa_stream",
            username="u",
            password="p",
            transport=transport,
        )
    )
    assert stream_payload["results"][0]["success_count"] == 4


def test_load_test_cli_dry_run_and_missing_credentials(tmp_path: Path) -> None:
    out_json = tmp_path / "load_report.json"
    code = load_test.main(
        [
            "--dry-run",
            "--concurrency",
            "2,4",
            "--requests",
            "4",
            "--output-json",
            str(out_json),
        ]
    )
    assert code == 0
    assert out_json.exists()
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["metadata"]["dry_run"] is True
    assert len(data["results"]) == 2
    assert data["results"][0]["success_rate"] == 1.0

    missing_auth_code = load_test.main(
        ["--scenario", "qa_sync", "--concurrency", "1", "--requests", "1"]
    )
    assert missing_auth_code == 1


def _write_review_csv(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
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
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            base = {name: "" for name in fieldnames}
            base.update(row)
            writer.writerow(base)


def test_calc_kappa_supports_columns_modes_and_skips_empty_report(
    tmp_path: Path,
) -> None:
    unreviewed_csv = tmp_path / "empty_review.csv"
    _write_review_csv(
        unreviewed_csv,
        [
            {
                "id": "holdout_001",
                "mode": "G2",
                "auto_label": "完全正确",
                "rule_label": "完全正确",
                "judge_label": "完全正确",
                "human_label": "",
            }
        ],
    )
    assert calc_kappa.main([str(unreviewed_csv)]) == 1
    assert not unreviewed_csv.with_name("kappa_report.json").exists()

    reviewed_csv = tmp_path / "human_review_sample.csv"
    _write_review_csv(
        reviewed_csv,
        [
            {
                "id": "h1",
                "mode": "G2",
                "auto_label": "完全正确",
                "rule_label": "错误",
                "judge_label": "完全正确",
                "human_label": "正确",
            },
            {
                "id": "h2",
                "mode": "G3",
                "auto_label": "错误",
                "rule_label": "错误",
                "judge_label": "错误",
                "human_label": "0",
            },
            {
                "id": "h3",
                "mode": "G0",
                "auto_label": "部分正确",
                "rule_label": "错误",
                "judge_label": "部分正确",
                "human_label": "partial",
            },
        ],
    )
    assert calc_kappa.main([str(reviewed_csv), "--modes", "G2,G3"]) == 0
    default_json = json.loads(
        reviewed_csv.with_name("kappa_report.json").read_text(encoding="utf-8")
    )
    assert default_json["reviewed_rows"] == 2
    assert default_json["modes_filter"] == ["G2", "G3"]
    assert default_json["kappa"] == pytest.approx(1.0)

    assert (
        calc_kappa.main(
            [str(reviewed_csv), "--column", "rule_label", "--modes", "G2,G3"]
        )
        == 0
    )
    rule_json = json.loads(
        reviewed_csv.with_name("kappa_report_rule_label.json").read_text(
            encoding="utf-8"
        )
    )
    assert rule_json["auto_column"] == "rule_label"
    assert rule_json["reviewed_rows"] == 2
    assert rule_json["kappa"] == pytest.approx(0.0)
