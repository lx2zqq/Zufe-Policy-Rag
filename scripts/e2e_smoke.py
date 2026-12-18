"""只读 E2E 冒烟脚本：访问核心页面并检查控制台报错与 >=400 响应。

用法：
    python scripts/e2e_smoke.py --base-url http://127.0.0.1:5173
    E2E_USERNAME=admin E2E_PASSWORD=*** python scripts/e2e_smoke.py
    python scripts/e2e_smoke.py --username admin --password *** --report report.json

仅执行页面浏览与登录校验，不点击任何保存、删除、同步或重建按钮。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TOKEN_STORAGE_KEY = "zufe_policy_access_token"
PUBLIC_ROUTES = ("/welcome", "/notices", "/versions", "/processes")
AUTH_ROUTES = ("/chat", "/tasks")
ADMIN_TABS = ("文档", "版本关系", "通知", "反馈", "办事清单", "核对规则", "用户")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="只读 E2E 冒烟检查")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("E2E_BASE_URL", "http://127.0.0.1:5173"),
        help="前端访问地址，默认读取 E2E_BASE_URL 或 http://127.0.0.1:5173",
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("E2E_USERNAME", ""),
        help="可选登录用户名，默认读取 E2E_USERNAME",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("E2E_PASSWORD", ""),
        help="可选登录密码，默认读取 E2E_PASSWORD",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=15000,
        help="单页加载超时毫秒数，默认 15000",
    )
    parser.add_argument(
        "--settle-ms",
        type=int,
        default=900,
        help="页面加载后静置等待毫秒数，默认 900",
    )
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--report", type=Path, default=None, help="可选 JSON 报告输出路径")
    return parser.parse_args()


def _normalize_base_url(raw: str) -> str:
    return raw.strip().rstrip("/")


class _SmokeRecorder:
    def __init__(self) -> None:
        self.console_errors: list[dict[str, str]] = []
        self.page_errors: list[str] = []
        self.http_errors: list[dict[str, Any]] = []
        self.failed_requests: list[dict[str, str]] = []
        self.unexpected_writes: list[dict[str, str]] = []
        self.visited: list[str] = []
        self.skipped: list[str] = []
        self._login_active = False

    def start_login_capture(self) -> None:
        self._login_active = True

    def stop_login_capture(self) -> None:
        self._login_active = False

    def attach(self, page: Any) -> None:
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)
        page.on("response", self._on_response)
        page.on("request", self._on_request)
        page.on("requestfailed", self._on_request_failed)

    def _on_console(self, message: Any) -> None:
        if message.type == "error":
            location = getattr(message, "location", None) or {}
            self.console_errors.append(
                {
                    "text": str(message.text),
                    "url": str(location.get("url", "")),
                    "line": str(location.get("lineNumber", "")),
                }
            )

    def _on_page_error(self, error: Any) -> None:
        self.page_errors.append(str(error))

    def _on_response(self, response: Any) -> None:
        if response.status >= 400:
            self.http_errors.append(
                {
                    "status": int(response.status),
                    "method": response.request.method,
                    "url": str(response.url),
                }
            )

    def _on_request(self, request: Any) -> None:
        method = str(request.method).upper()
        if method in {"GET", "HEAD", "OPTIONS"}:
            return
        url = str(request.url)
        if (
            self._login_active
            and method == "POST"
            and url.rstrip("/").endswith("/api/v1/auth/login")
        ):
            return
        self.unexpected_writes.append({"method": method, "url": url})

    def _on_request_failed(self, request: Any) -> None:
        failure = getattr(request, "failure", None)
        reason = str(failure) if failure else "request failed"
        if "ERR_ABORTED" in reason:
            return
        self.failed_requests.append({"url": str(request.url), "reason": reason})

    def has_failures(self) -> bool:
        return bool(
            self.console_errors
            or self.page_errors
            or self.http_errors
            or self.failed_requests
            or self.unexpected_writes
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": not self.has_failures(),
            "visited": self.visited,
            "skipped": self.skipped,
            "console_errors": self.console_errors,
            "page_errors": self.page_errors,
            "http_errors": self.http_errors,
            "failed_requests": self.failed_requests,
            "unexpected_writes": self.unexpected_writes,
        }


def _visit(
    page: Any,
    base_url: str,
    path: str,
    recorder: _SmokeRecorder,
    *,
    timeout_ms: int,
    settle_ms: int,
) -> None:
    url = f"{base_url}{path}"
    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
    with suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 5000))
    page.wait_for_timeout(settle_ms)
    recorder.visited.append(path)


def _login(
    page: Any,
    base_url: str,
    recorder: _SmokeRecorder,
    *,
    username: str,
    password: str,
    timeout_ms: int,
    settle_ms: int,
) -> bool:
    recorder.start_login_capture()
    try:
        _visit(
            page,
            base_url,
            "/login",
            recorder,
            timeout_ms=timeout_ms,
            settle_ms=settle_ms,
        )
        page.locator("input:visible").first.fill(username)
        page.locator("input[type=password]").first.fill(password)
        page.locator("input[type=password]").first.press("Enter")
        page.wait_for_timeout(max(settle_ms, 1000))
        with suppress(Exception):
            page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 5000))
        return "/login" not in page.url
    finally:
        recorder.stop_login_capture()


def _detect_role(page: Any, base_url: str, timeout_ms: int) -> str | None:
    token = page.evaluate(
        "(key) => window.localStorage.getItem(key)",
        TOKEN_STORAGE_KEY,
    )
    if not token:
        return None
    response = page.request.get(
        f"{base_url}/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
        timeout=timeout_ms,
    )
    if not response.ok:
        return None
    payload = response.json()
    role = payload.get("role")
    return str(role) if role else None


def _visit_admin_tabs(
    page: Any,
    recorder: _SmokeRecorder,
    *,
    settle_ms: int,
) -> None:
    tabs = page.locator(".admin-tabs button")
    count = tabs.count()
    for index, label in enumerate(ADMIN_TABS):
        if index >= count:
            break
        button = tabs.nth(index)
        with suppress(Exception):
            button.click(timeout=3000)
            page.wait_for_timeout(settle_ms)
            recorder.visited.append(f"/admin#{label}")


def main() -> int:
    args = _parse_args()
    base_url = _normalize_base_url(args.base_url)
    recorder = _SmokeRecorder()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.headed)
        context = browser.new_context(viewport={"width": 1440, "height": 960}, locale="zh-CN")
        page = context.new_page()
        page.set_default_timeout(args.timeout_ms)
        recorder.attach(page)
        try:
            for route in PUBLIC_ROUTES:
                _visit(
                    page,
                    base_url,
                    route,
                    recorder,
                    timeout_ms=args.timeout_ms,
                    settle_ms=args.settle_ms,
                )

            if args.username and args.password:
                if not _login(
                    page,
                    base_url,
                    recorder,
                    username=args.username,
                    password=args.password,
                    timeout_ms=args.timeout_ms,
                    settle_ms=args.settle_ms,
                ):
                    recorder.page_errors.append("登录失败：提交凭证后仍停留在登录页")
                else:
                    for route in AUTH_ROUTES:
                        _visit(
                            page,
                            base_url,
                            route,
                            recorder,
                            timeout_ms=args.timeout_ms,
                            settle_ms=args.settle_ms,
                        )
                    role = _detect_role(page, base_url, args.timeout_ms)
                    if role == "admin":
                        _visit(
                            page,
                            base_url,
                            "/admin",
                            recorder,
                            timeout_ms=args.timeout_ms,
                            settle_ms=args.settle_ms,
                        )
                        _visit_admin_tabs(page, recorder, settle_ms=args.settle_ms)
                    else:
                        recorder.skipped.append("/admin（当前账号非管理员）")
            else:
                recorder.skipped.extend(
                    [
                        "/login（未提供 E2E_USERNAME/E2E_PASSWORD）",
                        *AUTH_ROUTES,
                        "/admin",
                    ]
                )
        finally:
            context.close()
            browser.close()

    payload = recorder.to_payload()
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    print(rendered)
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
