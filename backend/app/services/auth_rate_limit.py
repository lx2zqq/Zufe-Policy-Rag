"""登录与注册接口的进程内滑动窗口限流。"""

from __future__ import annotations

import asyncio
import time
from collections import deque

from app.core.config import settings
from app.core.errors import AppError

WINDOW_SECONDS = 60.0


class AuthRateLimiter:
    """按 (scope, key) 记录请求时间戳；仅对单进程部署生效。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._requests: dict[tuple[str, str], deque[float]] = {}

    async def check(self, scope: str, key: str) -> None:
        limit = _limit_for(scope)
        now = time.monotonic()
        async with self._lock:
            bucket_key = (scope, key)
            timestamps = self._requests.setdefault(bucket_key, deque())
            _prune(timestamps, now - WINDOW_SECONDS)
            if len(timestamps) >= limit:
                raise AppError(
                    status_code=429,
                    code="AUTH_RATE_LIMITED",
                    message="认证请求过于频繁，请稍后再试",
                )
            timestamps.append(now)


def _limit_for(scope: str) -> int:
    if scope == "login_account":
        return settings.auth_login_account_rate_limit_per_minute
    if scope == "register":
        return settings.auth_register_rate_limit_per_minute
    return settings.auth_login_rate_limit_per_minute


def _prune(timestamps: deque[float], floor: float) -> None:
    while timestamps and timestamps[0] < floor:
        timestamps.popleft()
