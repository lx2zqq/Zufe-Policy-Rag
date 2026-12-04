"""问答接口的进程内滑动窗口限流。"""

from __future__ import annotations

import asyncio
import time
from collections import deque

from app.core.config import settings
from app.core.errors import AppError

MINUTE_SECONDS = 60.0
DAY_SECONDS = 24 * 60 * 60.0


class QaRateLimiter:
    """按 user_id 记录请求时间戳；仅对单进程部署生效。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._requests: dict[int, deque[float]] = {}

    async def check(self, user_id: int, role: str) -> None:
        if role == "admin":
            return

        now = time.monotonic()
        async with self._lock:
            timestamps = self._requests.setdefault(user_id, deque())
            _prune(timestamps, now - DAY_SECONDS)
            minute_count = sum(
                1 for timestamp in timestamps if timestamp >= now - MINUTE_SECONDS
            )
            if minute_count >= settings.qa_rate_limit_per_minute:
                raise _rate_limited("每分钟")
            if len(timestamps) >= settings.qa_rate_limit_per_day:
                raise _rate_limited("每天")
            timestamps.append(now)


def _prune(timestamps: deque[float], floor: float) -> None:
    while timestamps and timestamps[0] < floor:
        timestamps.popleft()


def _rate_limited(period: str) -> AppError:
    return AppError(
        status_code=429,
        code="QA_RATE_LIMITED",
        message=f"问答请求过于频繁（{period}上限），请稍后再试",
    )
