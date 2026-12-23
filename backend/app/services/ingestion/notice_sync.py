"""通知增量同步：抓取、入库、图片解析、向量化、BM25 与状态持久化。"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import PROJECT_ROOT, normalize_notice_portals, settings
from app.models.notice import NoticeSnapshot
from app.services.embedding.service import EmbeddingStats, embed_notice_snapshots
from app.services.ingestion import notice_blocklist
from app.services.ingestion.image_notices import ImageNoticeStats, parse_image_notices
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.notice_lock import (
    notice_operation_running,
    release_notice_operation,
    try_acquire_notice_operation,
)
from app.services.ingestion.types import IngestionStats
from app.services.ingestion.zufe_auth import resolve_auth_state_path
from app.services.llm.deepseek import DeepSeekClient
from app.services.llm.zhipu import ZhipuEmbeddingClient
from app.services.retrieval.bm25_index import bm25_index

logger = logging.getLogger(__name__)

SyncMode = Literal["incremental", "full_semester"]
SyncTrigger = Literal["scheduled", "startup", "manual"]
NOTICE_SYNC_TRIGGERS = ("scheduled", "startup", "manual")
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
RECENT_RUN_LIMIT = 10
# 每条同步记录最多保留 30 条变更明细，避免状态文件无上限膨胀。
NOTICE_CHANGE_ITEM_LIMIT = 30
VALID_SOURCE_PORTALS = {"open", "zufe", "xsgl", "jwc"}
VALID_NOTICE_TYPES = {"notice", "guide", "calendar"}
CRAWL_STATUS_FILENAME = "crawl_notices_status.json"
SYNC_STATE_FILENAME = "notice_sync_state.json"
DEFAULT_SINCE_DAYS = 2
# 认证水位线缺失但会话曾过期时，至少回溯 7 天补抓漏掉的校内通知。
AUTH_WATERMARK_FALLBACK_DAYS = 7
CRAWL_TIMEOUT_SECONDS = 900

# 新 runner 接收 (mode, since_days, since_date)；_invoke_runner 兼容两参数旧 runner。
CrawlerRunner = Callable[..., Awaitable[str | None]]


class NoticeSyncError(RuntimeError):
    """通知同步过程中的可读错误。"""


class NoticeSyncInProgressError(NoticeSyncError):
    """同一进程已有同步任务在执行。"""


def _configured_enabled_portals() -> list[str]:
    try:
        return normalize_notice_portals(settings.notice_sync_enabled_portals)
    except ValueError:
        logger.warning("NOTICE_SYNC_ENABLED_PORTALS 配置非法，已回退为仅同步教务处")
        return ["jwc"]


def _enabled_portals(value: Any) -> list[str]:
    """兼容旧状态文件缺失或畸形字段：回退到当前配置的同步来源。"""

    if value is None:
        return _configured_enabled_portals()
    if isinstance(value, str):
        raw: str | list[str] = value
    elif isinstance(value, (list, tuple)):
        raw = [str(item) for item in value]
    else:
        return _configured_enabled_portals()
    try:
        return normalize_notice_portals(raw)
    except ValueError:
        return _configured_enabled_portals()


@dataclass(slots=True)
class NoticeSyncState:
    last_sync_at: str | None = None
    last_success_date: str | None = None
    # 仅当教务处认证栏目实际参与同步时才推进，避免会话过期期间跳过抓取却抬高水位线。
    last_auth_success_date: str | None = None
    added_count: int = 0
    updated_count: int = 0
    auth_expired: bool = False
    last_error: str | None = None
    last_mode: str | None = None
    last_elapsed_seconds: float = 0.0
    auth_message: str | None = None
    last_trigger: str | None = None
    last_scheduled_at: str | None = None
    last_scheduled_status: str | None = None
    last_scheduled_error: str | None = None
    enabled_portals: list[str] = field(default_factory=_configured_enabled_portals)
    # 最近执行记录按时间倒序保存，最多 RECENT_RUN_LIMIT 条。
    recent_runs: list[dict[str, Any]] = field(default_factory=list)

    def to_payload(self) -> dict[str, Any]:
        return {
            "last_sync_at": self.last_sync_at,
            "last_success_date": self.last_success_date,
            "last_auth_success_date": self.last_auth_success_date,
            "added_count": self.added_count,
            "updated_count": self.updated_count,
            "auth_expired": self.auth_expired,
            "last_error": self.last_error,
            "last_mode": self.last_mode,
            "last_elapsed_seconds": self.last_elapsed_seconds,
            "auth_message": self.auth_message,
            "last_trigger": self.last_trigger,
            "last_scheduled_at": self.last_scheduled_at,
            "last_scheduled_status": self.last_scheduled_status,
            "last_scheduled_error": self.last_scheduled_error,
            "enabled_portals": list(self.enabled_portals),
            "recent_runs": list(self.recent_runs),
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> NoticeSyncState:
        return cls(
            last_sync_at=_text(payload.get("last_sync_at")),
            last_success_date=_text(payload.get("last_success_date")),
            # 旧状态文件没有该字段时兼容为 None，下次同步再补记认证水位线。
            last_auth_success_date=_text(payload.get("last_auth_success_date")),
            added_count=_int(payload.get("added_count")),
            updated_count=_int(payload.get("updated_count")),
            auth_expired=bool(payload.get("auth_expired", False)),
            last_error=_text(payload.get("last_error")),
            last_mode=_text(payload.get("last_mode")),
            last_elapsed_seconds=_float(payload.get("last_elapsed_seconds")),
            auth_message=_text(payload.get("auth_message")),
            last_trigger=_trigger(payload.get("last_trigger")),
            last_scheduled_at=_text(payload.get("last_scheduled_at")),
            last_scheduled_status=_status(payload.get("last_scheduled_status")),
            last_scheduled_error=_text(payload.get("last_scheduled_error")),
            enabled_portals=_enabled_portals(payload.get("enabled_portals")),
            recent_runs=_recent_runs(payload.get("recent_runs")),
        )


@dataclass(slots=True)
class NoticeSyncResult:
    state: NoticeSyncState
    mode: SyncMode
    added_count: int
    updated_count: int
    embedded_count: int
    image_updated_count: int
    elapsed_seconds: float
    log_tail: str | None = None
    warnings: list[str] = field(default_factory=list)

    def render_report(self) -> str:
        lines = [
            "通知同步完成",
            f"- 模式：{self.mode}",
            f"- 上次同步：{self.state.last_sync_at or '从未'}",
            f"- 成功日期：{self.state.last_success_date or '未成功'}",
            f"- 认证栏目成功日期：{self.state.last_auth_success_date or '未成功'}",
            f"- 新增通知：{self.added_count}",
            f"- 更新通知：{self.updated_count}",
            f"- 图片补解析：{self.image_updated_count}",
            f"- 重算向量：{self.embedded_count}",
            f"- 耗时：{self.elapsed_seconds:.2f}s",
        ]
        if self.state.auth_expired:
            lines.append(
                f"- 教务处会话：已过期/缺失（{self.state.auth_message or '请重新登录'}）"
            )
        if self.state.last_error:
            lines.append(f"- 错误：{self.state.last_error}")
        return "\n".join(lines)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _trigger(value: Any) -> str | None:
    text = _text(value)
    return text if text in NOTICE_SYNC_TRIGGERS else None


def _status(value: Any) -> str | None:
    text = _text(value)
    return text if text in {"success", "failed"} else None


def _date_text(value: Any) -> str | None:
    """规范化 ISO 日期；非法值降级为 None，避免拖垮管理端响应校验。"""

    text = _text(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _state_date(value: Any) -> date | None:
    text = _date_text(value)
    return date.fromisoformat(text) if text else None


def _coerce_since_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise NoticeSyncError("since_date 必须为 YYYY-MM-DD") from exc


def _changed_urls(value: Any) -> set[str]:
    """解析爬虫写入的 changed_urls；缺失或畸形时返回空集合。"""

    if not isinstance(value, list):
        return set()
    urls: set[str] = set()
    for item in value:
        url = _text(item)
        if url and url.startswith(("http://", "https://")):
            urls.add(url)
    return urls


def _change_items(value: Any) -> list[dict[str, Any]]:
    """反序列化变更明细；旧状态文件缺少该字段时默认返回空列表。"""

    if not isinstance(value, list):
        return []
    items: list[dict[str, Any]] = []
    for item in value[:NOTICE_CHANGE_ITEM_LIMIT]:
        if not isinstance(item, dict):
            continue
        notice_id = _int(item.get("id"))
        title = _text(item.get("title"))
        source_portal = _text(item.get("source_portal"))
        notice_type = _text(item.get("notice_type"))
        source_url = _text(item.get("source_url"))
        if (
            notice_id <= 0
            or not title
            or source_portal not in VALID_SOURCE_PORTALS
            or notice_type not in VALID_NOTICE_TYPES
            or not source_url
        ):
            continue
        items.append(
            {
                "id": notice_id,
                "title": title,
                "source_portal": source_portal,
                "notice_type": notice_type,
                "publish_date": _date_text(item.get("publish_date")),
                "is_expired": bool(item.get("is_expired", False)),
                "source_url": source_url,
            }
        )
    return items


async def _notice_change_items(
    session: AsyncSession,
    notice_ids: list[int],
) -> list[dict[str, Any]]:
    """批量查询变更通知并生成轻量摘要，供同步历史展示。"""

    selected_ids = list(dict.fromkeys(notice_ids))[:NOTICE_CHANGE_ITEM_LIMIT]
    if not selected_ids:
        return []
    notices = list(
        await session.scalars(
            select(NoticeSnapshot).where(NoticeSnapshot.id.in_(selected_ids))
        )
    )
    notice_map = {notice.id: notice for notice in notices}
    items: list[dict[str, Any]] = []
    for notice_id in selected_ids:
        notice = notice_map.get(notice_id)
        if notice is None:
            continue
        items.append(
            {
                "id": notice.id,
                "title": notice.title,
                "source_portal": notice.source_portal,
                "notice_type": notice.notice_type,
                "publish_date": (
                    notice.publish_date.isoformat() if notice.publish_date else None
                ),
                "is_expired": bool(notice.is_expired),
                "source_url": notice.source_url,
            }
        )
    return items


def _recent_runs(value: Any) -> list[dict[str, Any]]:
    """兼容旧状态文件：缺失或畸形记录直接丢弃，避免管理端响应校验失败。"""

    if not isinstance(value, list):
        return []
    runs: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        ran_at = _text(item.get("ran_at"))
        trigger = _trigger(item.get("trigger"))
        status = _status(item.get("status"))
        if not ran_at or trigger is None or status is None:
            continue
        runs.append(
            {
                "ran_at": ran_at,
                "trigger": trigger,
                "mode": _text(item.get("mode")) or "incremental",
                "added_count": _int(item.get("added_count")),
                "updated_count": _int(item.get("updated_count")),
                "image_updated_count": _int(item.get("image_updated_count")),
                "elapsed_seconds": _float(item.get("elapsed_seconds")),
                "status": status,
                "error": _text(item.get("error")),
                "added_items": _change_items(item.get("added_items")),
                "updated_items": _change_items(item.get("updated_items")),
            }
        )
    return runs[:RECENT_RUN_LIMIT]


def next_scheduled_at(now: datetime | None = None) -> datetime:
    """按北京时间计算下一次 NOTICE_SYNC_HOUR 调度时刻。"""

    current = now or datetime.now(SHANGHAI_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    scheduled = current.replace(
        hour=settings.notice_sync_hour,
        minute=0,
        second=0,
        microsecond=0,
    )
    if scheduled <= current:
        scheduled += timedelta(days=1)
    return scheduled


def _configured_data_dir() -> Path:
    configured = os.environ.get("APP_DATA_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return PROJECT_ROOT / "data"


def _configured_project_root() -> Path:
    configured = os.environ.get("APP_PROJECT_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    data_dir = os.environ.get("APP_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir).expanduser().resolve().parent
    return PROJECT_ROOT


class NoticeSyncService:
    """串联抓取、入库与索引刷新；runner 可注入以便离线测试。"""

    def __init__(
        self,
        *,
        runner: CrawlerRunner | None = None,
        state_path: str | Path | None = None,
        manifest_path: str | Path | None = None,
        crawl_status_path: str | Path | None = None,
        project_root: str | Path | None = None,
        blocklist_path: str | Path | None = None,
    ) -> None:
        self.project_root = Path(project_root).expanduser().resolve() if project_root else (
            _configured_project_root()
        )
        data_dir = _configured_data_dir()
        self.state_path = (
            Path(state_path).expanduser().resolve()
            if state_path is not None
            else data_dir / "logs" / SYNC_STATE_FILENAME
        )
        self.manifest_path = (
            Path(manifest_path).expanduser().resolve()
            if manifest_path is not None
            else notice_blocklist.resolve_notice_manifest_path()
        )
        self.crawl_status_path = (
            Path(crawl_status_path).expanduser().resolve()
            if crawl_status_path is not None
            else data_dir / "logs" / CRAWL_STATUS_FILENAME
        )
        self.blocklist_path = (
            Path(blocklist_path).expanduser().resolve()
            if blocklist_path is not None
            else None
        )
        self.runner: CrawlerRunner = runner or self._run_default_crawler

    @property
    def is_running(self) -> bool:
        return notice_operation_running()

    def auth_state_exists(self) -> bool:
        return resolve_auth_state_path().exists()

    def read_state(self) -> NoticeSyncState:
        if not self.state_path.exists():
            return NoticeSyncState()
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("通知同步状态文件无法读取，将重新初始化：%s", self.state_path)
            return NoticeSyncState()
        if not isinstance(payload, dict):
            return NoticeSyncState()
        return NoticeSyncState.from_payload(payload)

    def mark_auth_session_refreshed(
        self,
        message: str = "教务处登录凭证已保存",
    ) -> NoticeSyncState:
        """人工更新会话成功后同步清理状态文件中的过期提醒。"""

        state = self.read_state()
        state.auth_expired = False
        state.auth_message = message
        self._write_state(state)
        return state

    def update_sync_sources(self, *, enabled_portals: list[str]) -> NoticeSyncState:
        """持久化通知同步来源；允许为空列表表示暂停全部来源。"""

        state = self.read_state()
        state.enabled_portals = normalize_notice_portals(enabled_portals)
        self._write_state(state)
        return state

    def _write_state(self, state: NoticeSyncState) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(f"{self.state_path.name}.tmp")
        temporary.write_text(
            json.dumps(state.to_payload(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.state_path)

    def _read_crawl_status(self) -> dict[str, Any]:
        if not self.crawl_status_path.exists():
            return {}
        try:
            payload = json.loads(self.crawl_status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("通知抓取状态文件无法读取：%s", self.crawl_status_path)
            return {}
        return payload if isinstance(payload, dict) else {}

    def _require_manifest(self) -> None:
        if not self.manifest_path.exists():
            raise NoticeSyncError(
                "通知采集完成但未生成核验清单，请检查 crawl_notices.log"
            )

    async def _invoke_runner(
        self,
        mode: SyncMode,
        since_days: int | None,
        since_date: date | None,
    ) -> str | None:
        """兼容两参数旧 runner；新 runner 额外接收 since_date。"""

        try:
            parameters = inspect.signature(self.runner).parameters
        except (TypeError, ValueError):
            parameters = {}
        positional = [
            parameter
            for parameter in parameters.values()
            if parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        accepts_varargs = any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL
            for parameter in parameters.values()
        )
        if "since_date" in parameters and parameters["since_date"].kind in {
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        }:
            # 关键字专用 runner 也能收到 since_date。
            return await self.runner(mode, since_days, since_date=since_date)
        if len(positional) >= 3 or accepts_varargs:
            return await self.runner(mode, since_days, since_date)
        return await self.runner(mode, since_days)

    async def run(
        self,
        session: AsyncSession,
        *,
        mode: SyncMode = "incremental",
        since_days: int | None = DEFAULT_SINCE_DAYS,
        since_date: str | date | None = None,
        trigger: SyncTrigger = "manual",
    ) -> NoticeSyncResult:
        if mode not in {"incremental", "full_semester"}:
            raise NoticeSyncError("同步模式仅支持 incremental 或 full_semester")
        if trigger not in NOTICE_SYNC_TRIGGERS:
            raise NoticeSyncError("触发来源仅支持 scheduled/startup/manual")
        if since_days is not None and since_days < 1:
            raise NoticeSyncError("since_days 必须大于 0")
        explicit_since_date = _coerce_since_date(since_date)
        if not self.read_state().enabled_portals:
            raise NoticeSyncError("未启用任何通知同步来源，请先开启至少一个同步源")
        if not try_acquire_notice_operation():
            raise NoticeSyncInProgressError("已有通知同步任务正在执行，请稍后重试")
        try:
            return await self._run_locked(
                session,
                mode=mode,
                since_days=since_days,
                since_date=explicit_since_date,
                trigger=trigger,
            )
        finally:
            release_notice_operation()

    async def _run_locked(
        self,
        session: AsyncSession,
        *,
        mode: SyncMode,
        since_days: int | None,
        since_date: date | None,
        trigger: SyncTrigger,
    ) -> NoticeSyncResult:
        previous = self.read_state()
        if not previous.enabled_portals:
            raise NoticeSyncError("未启用任何通知同步来源，请先开启至少一个同步源")
        started = time.perf_counter()
        auth_expired = previous.auth_expired
        auth_message = previous.auth_message
        warnings: list[str] = []
        log_tail: str | None = None

        try:
            effective_since_date = since_date
            if mode == "incremental" and effective_since_date is None:
                today = datetime.now(SHANGHAI_TZ).date()
                public_anchor = _state_date(previous.last_success_date)
                auth_anchor = _state_date(previous.last_auth_success_date)
                # 公开栏目每个成功日都会推进水位线；认证栏目会话过期期间不会推进。
                watermark = public_anchor
                if self.auth_state_exists():
                    if auth_anchor is not None:
                        if public_anchor is None or auth_anchor < public_anchor:
                            watermark = auth_anchor
                    else:
                        # 状态文件尚无认证水位线（含旧文件手动刷新会话后 auth_expired
                        # 被清除的场景）：回溯 7 天补抓，但不得覆盖更早的公开水位线。
                        fallback_days = max(
                            since_days or DEFAULT_SINCE_DAYS,
                            AUTH_WATERMARK_FALLBACK_DAYS,
                        )
                        fallback_anchor = today - timedelta(days=fallback_days)
                        watermark = (
                            fallback_anchor
                            if public_anchor is None
                            else min(public_anchor, fallback_anchor)
                        )
                watermark_since = (
                    watermark - timedelta(days=1) if watermark is not None else None
                )
                days_since = (
                    today - timedelta(days=since_days)
                    if since_days is not None
                    else None
                )
                # 取更早者，避免显式 --since-days 被更近的水位线覆盖而失效。
                candidates = [
                    value
                    for value in (watermark_since, days_since)
                    if value is not None
                ]
                if candidates:
                    effective_since_date = min(candidates)
            log_tail = await self._invoke_runner(
                mode,
                since_days,
                effective_since_date,
            )
            crawl_status = self._read_crawl_status()
            auth_expired = bool(crawl_status.get("auth_expired", auth_expired))
            auth_message = _text(crawl_status.get("auth_message")) or auth_message

            has_changed_urls = "changed_urls" in crawl_status
            if mode == "incremental" and has_changed_urls:
                changed_urls = _changed_urls(crawl_status.get("changed_urls"))
                if changed_urls:
                    self._require_manifest()
                    stats = await ingest_corpus(
                        session,
                        notices_manifest=self.manifest_path,
                        project_root=self.project_root,
                        notice_source_urls=changed_urls,
                        notice_blocklist_path=self.blocklist_path,
                    )
                    await session.commit()
                else:
                    stats = IngestionStats()
                    warnings.append("增量抓取未产生变更 URL，已跳过入库与清单重放")
                    logger.info("增量抓取未产生变更 URL，跳过入库与清单重放")
            else:
                if not has_changed_urls:
                    logger.info("抓取状态缺少 changed_urls，回退为整份清单入库")
                self._require_manifest()
                stats = await ingest_corpus(
                    session,
                    notices_manifest=self.manifest_path,
                    project_root=self.project_root,
                    notice_blocklist_path=self.blocklist_path,
                )
                await session.commit()

            added_items = await _notice_change_items(session, stats.notice_added_ids)
            updated_items = await _notice_change_items(session, stats.notice_updated_ids)
            changed_ids = list(dict.fromkeys(stats.notice_changed_ids))
            image_stats = ImageNoticeStats()
            if changed_ids and settings.deepseek_api_key:
                image_stats = await self._parse_images(session, changed_ids)
            elif changed_ids:
                warnings.append("未配置 DEEPSEEK_API_KEY，跳过纯图片通知多模态解析")
                logger.info("未配置 DEEPSEEK_API_KEY，跳过图片通知解析")

            embed_targets = list(
                dict.fromkeys([*changed_ids, *image_stats.updated_ids])
            )
            embed_stats = EmbeddingStats()
            if embed_targets and settings.zhipu_api_key:
                embed_stats = await self._embed_notices(session, embed_targets)
            elif embed_targets:
                warnings.append("未配置 ZHIPU_API_KEY，跳过通知 embedding 重算")
                logger.info("未配置 ZHIPU_API_KEY，跳过通知 embedding 重算")

            await bm25_index.rebuild_from_db(session)
            elapsed = time.perf_counter() - started
            last_error = None
            if stats.notices_failed:
                last_error = f"{stats.notices_failed} 条通知入库失败，详见 crawl_notices.log"
            elif embed_stats.failed:
                last_error = f"{embed_stats.failed} 条通知切片向量化失败"

            ran_at_dt = datetime.now(SHANGHAI_TZ)
            ran_at = ran_at_dt.isoformat(timespec="seconds")
            success_date = ran_at_dt.date().isoformat()
            # 认证栏目被跳过时认证水位线必须停在旧值，供恢复会话后回溯补抓。
            last_auth_success_date = previous.last_auth_success_date
            if not auth_expired:
                last_auth_success_date = success_date
            scheduled_at = previous.last_scheduled_at
            scheduled_status = previous.last_scheduled_status
            scheduled_error = previous.last_scheduled_error
            if trigger == "scheduled":
                scheduled_at = ran_at
                scheduled_status = "success"
                scheduled_error = last_error
            record = {
                "ran_at": ran_at,
                "trigger": trigger,
                "mode": mode,
                "added_count": stats.notices_new,
                "updated_count": stats.notices_updated,
                "image_updated_count": image_stats.updated,
                "elapsed_seconds": round(elapsed, 3),
                "status": "success",
                "error": last_error,
                "added_items": added_items,
                "updated_items": updated_items,
            }
            state = NoticeSyncState(
                last_sync_at=datetime.now(UTC).isoformat(timespec="seconds"),
                last_success_date=success_date,
                last_auth_success_date=last_auth_success_date,
                added_count=stats.notices_new,
                updated_count=stats.notices_updated,
                auth_expired=auth_expired,
                last_error=last_error,
                last_mode=mode,
                last_elapsed_seconds=round(elapsed, 3),
                auth_message=auth_message,
                last_trigger=trigger,
                last_scheduled_at=scheduled_at,
                last_scheduled_status=scheduled_status,
                last_scheduled_error=scheduled_error,
                # 同步期间管理员可能切换同步来源，写回前读取最新值避免覆盖并发修改。
                enabled_portals=list(self.read_state().enabled_portals),
                recent_runs=[record, *previous.recent_runs][:RECENT_RUN_LIMIT],
            )
            self._write_state(state)
            return NoticeSyncResult(
                state=state,
                mode=mode,
                added_count=stats.notices_new,
                updated_count=stats.notices_updated,
                embedded_count=embed_stats.notice_embedded,
                image_updated_count=image_stats.updated,
                elapsed_seconds=round(elapsed, 3),
                log_tail=log_tail[-1500:] if log_tail else None,
                warnings=warnings,
            )
        except Exception as exc:
            elapsed = time.perf_counter() - started
            message = str(exc) if isinstance(exc, NoticeSyncError) else f"通知同步失败：{exc}"
            ran_at = datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")
            scheduled_at = previous.last_scheduled_at
            scheduled_status = previous.last_scheduled_status
            scheduled_error = previous.last_scheduled_error
            if trigger == "scheduled":
                scheduled_at = ran_at
                scheduled_status = "failed"
                scheduled_error = message
            record = {
                "ran_at": ran_at,
                "trigger": trigger,
                "mode": mode,
                "added_count": 0,
                "updated_count": 0,
                "image_updated_count": 0,
                "elapsed_seconds": round(elapsed, 3),
                "status": "failed",
                "error": message,
                "added_items": [],
                "updated_items": [],
            }
            state = NoticeSyncState(
                last_sync_at=datetime.now(UTC).isoformat(timespec="seconds"),
                last_success_date=previous.last_success_date,
                last_auth_success_date=previous.last_auth_success_date,
                added_count=0,
                updated_count=0,
                auth_expired=auth_expired,
                last_error=message,
                last_mode=mode,
                last_elapsed_seconds=round(elapsed, 3),
                auth_message=auth_message,
                last_trigger=trigger,
                last_scheduled_at=scheduled_at,
                last_scheduled_status=scheduled_status,
                last_scheduled_error=scheduled_error,
                # 同步期间管理员可能切换同步来源，写回前读取最新值避免覆盖并发修改。
                enabled_portals=list(self.read_state().enabled_portals),
                recent_runs=[record, *previous.recent_runs][:RECENT_RUN_LIMIT],
            )
            self._write_state(state)
            logger.exception("通知同步失败")
            if isinstance(exc, NoticeSyncError):
                raise
            raise NoticeSyncError(message) from exc

    async def _parse_images(
        self,
        session: AsyncSession,
        notice_ids: list[int],
    ) -> ImageNoticeStats:
        client = DeepSeekClient()
        try:
            stats = await parse_image_notices(
                session,
                client=client,
                notice_ids=notice_ids,
                base_dir=self.project_root,
                allowed_dir=self.project_root,
            )
            await session.commit()
            return stats
        finally:
            await client.aclose()

    async def _embed_notices(
        self,
        session: AsyncSession,
        notice_ids: list[int],
    ) -> EmbeddingStats:
        client = ZhipuEmbeddingClient()
        try:
            return await embed_notice_snapshots(
                session,
                client=client,
                notice_ids=notice_ids,
            )
        finally:
            await client.aclose()

    async def _run_default_crawler(
        self,
        mode: SyncMode,
        since_days: int | None,
        since_date: date | None = None,
    ) -> str | None:
        portals = self.read_state().enabled_portals
        return await asyncio.to_thread(
            self._run_crawler_subprocess,
            mode,
            since_days,
            since_date,
            portals,
        )

    def _run_crawler_subprocess(
        self,
        mode: SyncMode,
        since_days: int | None,
        since_date: date | None = None,
        portals: list[str] | None = None,
    ) -> str:
        script = self.project_root / "scripts" / "crawl_notices.py"
        if not script.exists():
            raise NoticeSyncError(f"未找到通知采集脚本：{script}")
        active_portals = normalize_notice_portals(
            portals if portals is not None else self.read_state().enabled_portals
        )
        arguments = [sys.executable, str(script)]
        if mode == "full_semester":
            arguments.append("--semester")
        elif since_date is not None:
            arguments.extend(["--since-date", since_date.isoformat()])
        else:
            arguments.extend(["--since-days", str(since_days or DEFAULT_SINCE_DAYS)])
        arguments.extend(["--portals", ",".join(active_portals)])

        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        try:
            completed = subprocess.run(
                arguments,
                cwd=self.project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=CRAWL_TIMEOUT_SECONDS,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise NoticeSyncError("通知采集超时") from exc
        output = (completed.stdout or "") + (completed.stderr or "")
        if completed.returncode != 0:
            logger.error("通知采集失败（退出码 %s）：%s", completed.returncode, output[-1500:])
            raise NoticeSyncError(
                f"通知采集失败（退出码 {completed.returncode}），请检查 crawl_notices.log"
            )
        return output
