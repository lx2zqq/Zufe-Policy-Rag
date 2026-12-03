"""批量向量化服务：幂等补齐政策切片与通知快照。"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeSnapshot
from app.models.policy import PolicyChunk
from app.services.llm.client import LLMError
from app.services.llm.zhipu import ZhipuEmbeddingClient

DEFAULT_BATCH_SIZE = 16


@dataclass(slots=True)
class _EmbeddingTask:
    kind: Literal["policy", "notice"]
    record: PolicyChunk | NoticeSnapshot
    text: str


@dataclass(slots=True)
class EmbeddingStats:
    """向量化统计，供 CLI 与测试复用。"""

    policy_candidates: int = 0
    notice_candidates: int = 0
    embedded: int = 0
    policy_embedded: int = 0
    notice_embedded: int = 0
    skipped_empty: int = 0
    failed: int = 0
    prompt_tokens: int = 0
    request_count: int = 0
    elapsed_seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    def render_report(self) -> str:
        lines = [
            "向量化完成",
            f"- 政策切片候选：{self.policy_candidates}",
            f"- 通知快照候选：{self.notice_candidates}",
            f"- 成功写入：{self.embedded}",
            f"- 空正文跳过：{self.skipped_empty}",
            f"- 失败：{self.failed}",
            f"- Embedding 请求次数：{self.request_count}",
            f"- 消耗 Token：{self.prompt_tokens}",
            f"- 总耗时：{self.elapsed_seconds:.2f}s",
        ]
        if self.errors:
            lines.append("- 失败原因：")
            lines.extend(f"  - {message}" for message in self.errors)
        return "\n".join(lines)


async def embed_missing(
    session: AsyncSession,
    *,
    client: ZhipuEmbeddingClient,
    batch_size: int = DEFAULT_BATCH_SIZE,
    force: bool = False,
) -> EmbeddingStats:
    """为缺少向量的记录补齐 Embedding；调用方负责传入可用客户端。"""

    if batch_size < 1:
        raise ValueError("batch_size 必须大于 0")
    if not client.is_configured:
        raise LLMError("智谱 Embedding 未配置 API Key", provider="zhipu")

    started = time.perf_counter()
    stats = EmbeddingStats()

    policy_stmt = select(PolicyChunk).order_by(PolicyChunk.id)
    if not force:
        policy_stmt = policy_stmt.where(PolicyChunk.embedding.is_(None))
    policy_chunks = list(await session.scalars(policy_stmt))
    stats.policy_candidates = len(policy_chunks)

    notice_stmt = select(NoticeSnapshot).order_by(NoticeSnapshot.id)
    if not force:
        notice_stmt = notice_stmt.where(NoticeSnapshot.embedding.is_(None))
    notices = list(await session.scalars(notice_stmt))
    stats.notice_candidates = len(notices)

    tasks: list[_EmbeddingTask] = []
    for chunk in policy_chunks:
        content = (chunk.content or "").strip()
        if not content:
            stats.skipped_empty += 1
            continue
        tasks.append(_EmbeddingTask(kind="policy", record=chunk, text=content))

    for notice in notices:
        text = _notice_embedding_text(notice)
        if not text:
            stats.skipped_empty += 1
            continue
        tasks.append(_EmbeddingTask(kind="notice", record=notice, text=text))

    for start in range(0, len(tasks), batch_size):
        batch = tasks[start : start + batch_size]
        try:
            outcome = await client.embed_texts(
                [task.text for task in batch],
                batch_size=len(batch),
            )
            if len(outcome.vectors) != len(batch):
                raise LLMError("Embedding 返回数量与批次不一致", provider="zhipu")
            for task, vector in zip(batch, outcome.vectors, strict=True):
                _store_embedding(session, task.record, vector)
            await session.commit()
            stats.embedded += len(batch)
            stats.policy_embedded += sum(
                1 for task in batch if task.kind == "policy"
            )
            stats.notice_embedded += sum(
                1 for task in batch if task.kind == "notice"
            )
            stats.prompt_tokens += outcome.metadata.prompt_tokens
            stats.request_count += outcome.request_count
        except Exception as exc:  # 单批失败不应清空已写入的向量
            await session.rollback()
            stats.failed += len(batch)
            message = f"第 {start // batch_size + 1} 批失败：{exc}"
            if len(stats.errors) < 5:
                stats.errors.append(message)

    stats.elapsed_seconds = time.perf_counter() - started
    return stats


async def embed_document_chunks(
    session: AsyncSession,
    *,
    client: ZhipuEmbeddingClient,
    document_id: int,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingStats:
    """仅补齐指定政策文档的缺失向量，供上传后的自动向量化使用。"""

    if batch_size < 1:
        raise ValueError("batch_size 必须大于 0")
    if not client.is_configured:
        raise LLMError("智谱 Embedding 未配置 API Key", provider="zhipu")

    started = time.perf_counter()
    stats = EmbeddingStats()
    chunks = list(
        await session.scalars(
            select(PolicyChunk)
            .where(
                PolicyChunk.document_id == document_id,
                PolicyChunk.embedding.is_(None),
            )
            .order_by(PolicyChunk.id)
        )
    )
    tasks = [
        (chunk, (chunk.content or "").strip())
        for chunk in chunks
    ]
    stats.policy_candidates = len(tasks)
    tasks = [(chunk, text) for chunk, text in tasks if text]
    stats.skipped_empty = stats.policy_candidates - len(tasks)

    for start in range(0, len(tasks), batch_size):
        batch = tasks[start : start + batch_size]
        try:
            outcome = await client.embed_texts(
                [text for _, text in batch],
                batch_size=len(batch),
            )
            if len(outcome.vectors) != len(batch):
                raise LLMError("Embedding 返回数量与批次不一致", provider="zhipu")
            for (chunk, _), vector in zip(batch, outcome.vectors, strict=True):
                _store_embedding(session, chunk, vector)
            await session.commit()
            stats.embedded += len(batch)
            stats.policy_embedded += len(batch)
            stats.prompt_tokens += outcome.metadata.prompt_tokens
            stats.request_count += outcome.request_count
        except Exception as exc:  # 单批失败不影响已提交的其余向量
            await session.rollback()
            stats.failed += len(batch)
            message = f"第 {start // batch_size + 1} 批失败：{exc}"
            if len(stats.errors) < 5:
                stats.errors.append(message)

    stats.elapsed_seconds = time.perf_counter() - started
    return stats


async def embed_notice_snapshots(
    session: AsyncSession,
    *,
    client: ZhipuEmbeddingClient,
    notice_ids: Sequence[int] | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> EmbeddingStats:
    """仅重算指定通知快照的向量，供图片通知补解析后立即使用。"""

    if batch_size < 1:
        raise ValueError("batch_size 必须大于 0")
    if not client.is_configured:
        raise LLMError("智谱 Embedding 未配置 API Key", provider="zhipu")

    started = time.perf_counter()
    stats = EmbeddingStats()
    statement = select(NoticeSnapshot).order_by(NoticeSnapshot.id)
    if notice_ids is not None:
        if not notice_ids:
            return stats
        statement = statement.where(NoticeSnapshot.id.in_(list(notice_ids)))
    notices = list(await session.scalars(statement))
    stats.notice_candidates = len(notices)

    tasks: list[tuple[NoticeSnapshot, str]] = []
    for notice in notices:
        text = _notice_embedding_text(notice)
        if not text:
            stats.skipped_empty += 1
            continue
        tasks.append((notice, text))

    for start in range(0, len(tasks), batch_size):
        batch = tasks[start : start + batch_size]
        try:
            outcome = await client.embed_texts(
                [text for _, text in batch],
                batch_size=len(batch),
            )
            if len(outcome.vectors) != len(batch):
                raise LLMError("Embedding 返回数量与批次不一致", provider="zhipu")
            for (notice, _), vector in zip(batch, outcome.vectors, strict=True):
                _store_embedding(session, notice, vector)
            await session.commit()
            stats.embedded += len(batch)
            stats.notice_embedded += len(batch)
            stats.prompt_tokens += outcome.metadata.prompt_tokens
            stats.request_count += outcome.request_count
        except Exception as exc:
            await session.rollback()
            stats.failed += len(batch)
            if len(stats.errors) < 5:
                stats.errors.append(f"通知向量第 {start // batch_size + 1} 批失败：{exc}")

    stats.elapsed_seconds = time.perf_counter() - started
    return stats


def _store_embedding(session: AsyncSession, record: Any, vector: list[float]) -> None:
    """SQLite 离线测试使用 Text 变体，写入 JSON 字符串；生产环境写入向量列表。"""

    if session.get_bind().dialect.name == "sqlite":
        record.embedding = json.dumps(vector)
    else:
        record.embedding = vector


def _notice_embedding_text(notice: NoticeSnapshot) -> str:
    """正文为空时用标题与附件链接兜底，明确保留可用信息。"""

    content = (notice.content or "").strip()
    if content:
        return content

    parts = [notice.title.strip()]
    attachment_labels: list[str] = []
    for link in notice.attachment_links or []:
        if isinstance(link, str):
            attachment_labels.append(link)
        elif isinstance(link, dict):
            url = str(link.get("url") or "").strip()
            name = str(link.get("name") or "").strip()
            if name:
                attachment_labels.append(name)
            elif url:
                attachment_labels.append(url)
    if attachment_labels:
        parts.append("附件：" + " ".join(attachment_labels))
    return "\n".join(part for part in parts if part)
