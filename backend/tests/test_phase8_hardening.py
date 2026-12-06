"""Phase 8.1 部署安全与并发刷新回归测试。"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import pytest
from pydantic import ValidationError

from app import main as main_module
from app.core.config import Settings
from app.core.errors import AppError
from app.schemas.qa import AskRequest
from app.services.admin import notice_refresh as notice_refresh_module
from app.services.admin.notice_refresh import NoticeRefreshService


def test_ask_request_defaults_to_auto() -> None:
    assert AskRequest(question="勤工助学怎么申请？").mode == "AUTO"


def test_non_development_rejects_placeholder_jwt_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret="development-only-change-me",
        )

    configured = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret="unit-test-production-secret",
    )
    assert configured.environment == "production"


def test_create_app_refuses_placeholder_jwt_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module.settings, "app_env", "production")
    monkeypatch.setattr(
        main_module.settings,
        "jwt_secret",
        "请替换为随机长字符串",
    )

    with pytest.raises(RuntimeError):
        main_module.create_app()


def test_notice_refresh_paths_follow_app_data_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))

    assert notice_refresh_module._data_dir() == tmp_path.resolve()  # noqa: SLF001
    assert notice_refresh_module._project_root() == tmp_path.parent.resolve()  # noqa: SLF001
    assert notice_refresh_module._notice_manifest() == (  # noqa: SLF001
        tmp_path.resolve() / "manifests" / "notices_manifest.json"
    )
    assert notice_refresh_module._active_notice_manifest() == (  # noqa: SLF001
        tmp_path.resolve() / "manifests" / "notices_manifest.json"
    )


@pytest.mark.asyncio
async def test_notice_refresh_concurrent_requests_return_409() -> None:
    started = asyncio.Event()

    async def blocking_runner(mode: str) -> str:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    service = NoticeRefreshService(blocking_runner)
    task = asyncio.create_task(service.refresh(None, mode="smoke"))  # type: ignore[arg-type]
    await started.wait()

    with pytest.raises(AppError) as exc_info:
        await service.refresh(None, mode="smoke")  # type: ignore[arg-type]

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "NOTICE_REFRESH_IN_PROGRESS"

    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_notice_refresh_hides_runner_exception_details() -> None:
    async def broken_runner(mode: str) -> str:
        raise RuntimeError("postgresql://admin:secret@db/internal")

    service = NoticeRefreshService(broken_runner)
    with pytest.raises(AppError) as exc_info:
        await service.refresh(None, mode="smoke")  # type: ignore[arg-type]

    assert exc_info.value.status_code == 502
    assert "secret" not in exc_info.value.message
    assert "postgresql" not in exc_info.value.message
