"""轻量异步并发压测脚本（基于标准库 + httpx + asyncio）。

支持场景：
- read_mix：轮询请求 /api/v1/health、/api/v1/policies、/api/v1/notices（免登录）；
- qa_sync：并发调用 POST /api/v1/qa/ask（需显式提供 --token 或 --username/--password）；
- qa_stream：并发消费 POST /api/v1/qa/stream SSE 流直至结束（需显式提供凭据）。

使用 --dry-run 可在无网络/无服务状态下通过 MockTransport 验证脚本链路与统计输出。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

DEFAULT_QUESTION = "本科生优秀学生奖学金的评选比例和金额是多少？"
READ_MIX_PATHS = (
    "/api/v1/health",
    "/api/v1/policies?page=1&page_size=20",
    "/api/v1/notices?page=1&page_size=20",
)


@dataclass(slots=True)
class RequestSample:
    ok: bool
    latency_ms: float
    status_code: int | None
    error: str | None = None


@dataclass(slots=True)
class LevelResult:
    concurrency: int
    total_requests: int
    success_count: int
    error_count: int
    success_rate: float
    error_rate: float
    total_duration_s: float
    rps: float
    mean_ms: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    status_counts: dict[str, int]
    error_samples: list[str]


def percentile(values: list[float], pct: float) -> float:
    """线性插值百分位（0–100），输入为空时返回 0.0。"""

    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 2)
    interpolated = ordered[low] + (ordered[high] - ordered[low]) * (rank - low)
    return round(interpolated, 2)


def parse_concurrency_levels(raw: str) -> list[int]:
    levels: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        value = int(token)
        if value <= 0:
            raise ValueError(f"并发数必须为正整数，收到：{value}")
        levels.append(value)
    if not levels:
        raise ValueError("至少需要一个有效并发数")
    return levels


def summarize_samples(
    *,
    concurrency: int,
    samples: list[RequestSample],
    total_duration_s: float,
) -> LevelResult:
    total = len(samples)
    latencies = [sample.latency_ms for sample in samples]
    success_count = sum(1 for sample in samples if sample.ok)
    error_count = total - success_count
    status_counts = Counter(
        str(sample.status_code) if sample.status_code is not None else "ERR"
        for sample in samples
    )
    error_samples: list[str] = []
    for sample in samples:
        if not sample.ok and sample.error and len(error_samples) < 5:
            error_samples.append(sample.error)
    duration = max(total_duration_s, 1e-6)
    return LevelResult(
        concurrency=concurrency,
        total_requests=total,
        success_count=success_count,
        error_count=error_count,
        success_rate=round(success_count / total, 4) if total else 0.0,
        error_rate=round(error_count / total, 4) if total else 0.0,
        total_duration_s=round(total_duration_s, 4),
        rps=round(total / duration, 2) if total else 0.0,
        mean_ms=round(sum(latencies) / total, 2) if total else 0.0,
        p50_ms=percentile(latencies, 50),
        p95_ms=percentile(latencies, 95),
        p99_ms=percentile(latencies, 99),
        max_ms=round(max(latencies), 2) if latencies else 0.0,
        status_counts=dict(sorted(status_counts.items())),
        error_samples=error_samples,
    )


def _build_dry_run_transport() -> httpx.MockTransport:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.005)
        path = request.url.path
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "dry-run-token"})
        if path == "/api/v1/qa/stream":
            sse_body = (
                'event: trace\ndata: {"mode":"AUTO"}\n\n'
                'event: token\ndata: {"delta":"模拟"}\n\n'
                'event: done\ndata: {"status":"completed"}\n\n'
            )
            return httpx.Response(
                200,
                content=sse_body.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )
        if path == "/api/v1/qa/ask":
            return httpx.Response(200, json={"answer": "模拟回答", "mode": "AUTO"})
        return httpx.Response(200, json={"status": "ok", "path": path})

    return httpx.MockTransport(handler)


async def _acquire_token(
    client: httpx.AsyncClient,
    *,
    scenario: str,
    token: str | None,
    username: str | None,
    password: str | None,
    dry_run: bool,
) -> str | None:
    if scenario == "read_mix":
        return None
    if token:
        return token
    if username and password:
        resp = await client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"登录失败（HTTP {resp.status_code}）：{resp.text[:200]}")
        access_token = resp.json().get("access_token")
        if not access_token:
            raise RuntimeError("登录响应缺少 access_token")
        return str(access_token)
    if dry_run:
        return "dry-run-token"
    raise ValueError(
        f"场景 {scenario} 需要认证，请通过 --token 或 --username/--password 提供凭据"
    )


async def _execute_one(
    client: httpx.AsyncClient,
    *,
    index: int,
    scenario: str,
    headers: dict[str, str],
    question: str,
    mode: str,
) -> RequestSample:
    started = time.perf_counter()
    try:
        if scenario == "read_mix":
            path = READ_MIX_PATHS[index % len(READ_MIX_PATHS)]
            resp = await client.get(path, headers=headers)
            ok = 200 <= resp.status_code < 300
            err = None if ok else f"HTTP {resp.status_code} on {path}"
            return RequestSample(
                ok=ok,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                status_code=resp.status_code,
                error=err,
            )
        if scenario == "qa_sync":
            resp = await client.post(
                "/api/v1/qa/ask",
                headers=headers,
                json={"question": question, "mode": mode},
            )
            ok = 200 <= resp.status_code < 300
            err = None if ok else f"HTTP {resp.status_code}: {resp.text[:120]}"
            return RequestSample(
                ok=ok,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                status_code=resp.status_code,
                error=err,
            )
        # qa_stream: 完整消费 SSE 事件流直至 done/结束
        saw_done = False
        async with client.stream(
            "POST",
            "/api/v1/qa/stream",
            headers=headers,
            json={"question": question, "mode": mode},
        ) as resp:
            status_code = resp.status_code
            if not (200 <= status_code < 300):
                body = (await resp.aread()).decode("utf-8", errors="replace")
                return RequestSample(
                    ok=False,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    status_code=status_code,
                    error=f"HTTP {status_code}: {body[:120]}",
                )
            async for line in resp.aiter_lines():
                if line.startswith("event:") and line.split(":", 1)[1].strip() == "done":
                    saw_done = True
            return RequestSample(
                ok=saw_done,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                status_code=status_code,
                error=None if saw_done else "SSE 流未收到 done 事件即结束",
            )
    except httpx.HTTPError as exc:
        return RequestSample(
            ok=False,
            latency_ms=(time.perf_counter() - started) * 1000.0,
            status_code=None,
            error=f"{type(exc).__name__}: {exc}",
        )


async def run_load_test(
    *,
    base_url: str,
    concurrency_levels: list[int],
    requests_per_level: int,
    scenario: str,
    token: str | None = None,
    username: str | None = None,
    password: str | None = None,
    question: str = DEFAULT_QUESTION,
    mode: str = "AUTO",
    timeout: float = 30.0,
    warmup: int = 0,
    dry_run: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    if requests_per_level <= 0:
        raise ValueError("--requests 必须为正整数")
    effective_transport = transport if transport is not None else (
        _build_dry_run_transport() if dry_run else None
    )
    limits = httpx.Limits(
        max_connections=max(concurrency_levels) * 2,
        max_keepalive_connections=max(concurrency_levels),
    )
    results: list[LevelResult] = []
    async with httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        timeout=timeout,
        limits=limits,
        transport=effective_transport,
    ) as client:
        access_token = await _acquire_token(
            client,
            scenario=scenario,
            token=token,
            username=username,
            password=password,
            dry_run=dry_run,
        )
        headers = (
            {"Authorization": f"Bearer {access_token}"} if access_token else {}
        )

        if warmup > 0:
            for idx in range(warmup):
                await _execute_one(
                    client,
                    index=idx,
                    scenario=scenario,
                    headers=headers,
                    question=question,
                    mode=mode,
                )

        for level in concurrency_levels:
            semaphore = asyncio.Semaphore(level)

            async def _worker(idx: int, sem: asyncio.Semaphore = semaphore) -> RequestSample:
                async with sem:
                    return await _execute_one(
                        client,
                        index=idx,
                        scenario=scenario,
                        headers=headers,
                        question=question,
                        mode=mode,
                    )

            started = time.perf_counter()
            samples = await asyncio.gather(
                *(_worker(idx) for idx in range(requests_per_level))
            )
            elapsed = time.perf_counter() - started
            results.append(
                summarize_samples(
                    concurrency=level,
                    samples=list(samples),
                    total_duration_s=elapsed,
                )
            )

    return {
        "metadata": {
            "base_url": base_url,
            "scenario": scenario,
            "requests_per_level": requests_per_level,
            "concurrency_levels": concurrency_levels,
            "mode": mode if scenario != "read_mix" else None,
            "timeout_s": timeout,
            "warmup": warmup,
            "dry_run": dry_run,
            "executed_at": datetime.now(UTC).isoformat(),
        },
        "results": [asdict(item) for item in results],
    }


def render_report(payload: dict[str, Any]) -> str:
    meta = payload["metadata"]
    tag = " [DRY-RUN 模拟]" if meta.get("dry_run") else ""
    lines = [
        f"# 并发压测汇总报告{tag}",
        "",
        f"- 目标地址：`{meta['base_url']}`",
        f"- 压测场景：`{meta['scenario']}`"
        + (f"（模式 `{meta['mode']}`）" if meta.get("mode") else ""),
        f"- 每梯度请求数：{meta['requests_per_level']}",
        f"- 执行时间：{meta['executed_at']}",
        "",
        "| 并发数 | 总请求 | 成功 | 失败 | 成功率 | 错误率 | 总耗时(s) | RPS | "
        "P50(ms) | P95(ms) | P99(ms) | Max(ms) |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in payload["results"]:
        lines.append(
            f"| {item['concurrency']} | {item['total_requests']} | "
            f"{item['success_count']} | {item['error_count']} | "
            f"{item['success_rate'] * 100:.1f}% | {item['error_rate'] * 100:.1f}% | "
            f"{item['total_duration_s']:.3f} | {item['rps']:.2f} | "
            f"{item['p50_ms']:.2f} | {item['p95_ms']:.2f} | "
            f"{item['p99_ms']:.2f} | {item['max_ms']:.2f} |"
        )
    if meta.get("dry_run"):
        lines.append(
            "\n> 注：当前为 `--dry-run` 进程内模拟结果，仅用于校验压测脚本，严禁作为正式性能数据。"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="ZUFE Policy RAG 轻量异步并发压测脚本（httpx + asyncio）"
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="后端服务基地址，默认 http://127.0.0.1:8000",
    )
    parser.add_argument(
        "--concurrency",
        default="10",
        help="并发数（支持单值如 10 或逗号分隔梯度如 5,10,20）",
    )
    parser.add_argument(
        "--requests",
        type=int,
        default=50,
        help="每个并发梯度的总请求数，默认 50",
    )
    parser.add_argument(
        "--scenario",
        choices=("read_mix", "qa_sync", "qa_stream"),
        default="read_mix",
        help="压测场景：read_mix（默认）/ qa_sync / qa_stream",
    )
    parser.add_argument("--token", default=None, help="可选：Bearer Token（问答场景）")
    parser.add_argument("--username", default=None, help="可选：登录用户名（问答场景）")
    parser.add_argument("--password", default=None, help="可选：登录密码（问答场景）")
    parser.add_argument(
        "--question",
        default=DEFAULT_QUESTION,
        help="qa_sync / qa_stream 场景的测试问题",
    )
    parser.add_argument(
        "--mode",
        default="AUTO",
        help="qa_sync / qa_stream 场景的问答模式，默认 AUTO",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="单请求超时时间（秒），默认 30.0",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help="正式计时前的预热请求数，默认 0",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="可选：将完整 JSON 结果写入指定路径",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="离线自检模式：使用 MockTransport 模拟响应，不访问网络",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        concurrency_levels = parse_concurrency_levels(args.concurrency)
        payload = asyncio.run(
            run_load_test(
                base_url=args.base_url,
                concurrency_levels=concurrency_levels,
                requests_per_level=args.requests,
                scenario=args.scenario,
                token=args.token,
                username=args.username,
                password=args.password,
                question=args.question,
                mode=args.mode,
                timeout=args.timeout,
                warmup=args.warmup,
                dry_run=args.dry_run,
            )
        )
    except (ValueError, RuntimeError) as exc:
        print(f"压测参数或初始化失败：{exc}", file=sys.stderr)
        return 1

    print(render_report(payload))
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nJSON 报告已写入：{args.output_json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
