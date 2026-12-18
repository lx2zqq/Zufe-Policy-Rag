"""通知刷新与通知同步共享的进程级互斥锁。"""

from __future__ import annotations

import threading

_OPERATION_LOCK = threading.Lock()


def try_acquire_notice_operation() -> bool:
    return _OPERATION_LOCK.acquire(blocking=False)


def release_notice_operation() -> None:
    try:
        _OPERATION_LOCK.release()
    except RuntimeError:
        pass


def notice_operation_running() -> bool:
    return _OPERATION_LOCK.locked()
