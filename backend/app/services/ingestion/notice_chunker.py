"""通知正文切片与 notice_chunks 幂等重建。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeChunk, NoticeSnapshot
from app.services.ingestion.chunker import chunk_document, estimate_token_count

# 短通知保持单片，避免为几行正文生成无意义切片。
MAX_NOTICE_SINGLE_CHUNK_CHARS = 800


@dataclass(slots=True)
class NoticeChunkData:
    content: str
    section_title: str | None
    token_count: int
    chunk_index: int


def _attachment_labels(attachment_links: Any) -> list[str]:
    """兼容旧 ``list[str]`` 与新 ``[{name, url}]``，优先展示附件名称。"""

    if not isinstance(attachment_links, list):
        return []
    labels: list[str] = []
    for link in attachment_links:
        if isinstance(link, str):
            value = link.strip()
        elif isinstance(link, dict):
            value = str(link.get("name") or link.get("url") or "").strip()
        else:
            value = ""
        if value:
            labels.append(value)
    return labels


def _fallback_text(title: str, attachment_links: Any) -> str:
    """正文为空时用标题与附件标签兜底，保证通知仍有可检索切片。"""

    parts = [title.strip()]
    labels = _attachment_labels(attachment_links)
    if labels:
        parts.append("附件：" + " ".join(labels))
    return "\n".join(part for part in parts if part)


def build_notice_chunks(
    *,
    title: str,
    content: str | None,
    attachment_links: Any,
) -> list[NoticeChunkData]:
    """短通知单片；长通知复用政策切分器按段/表切片；空正文走兜底。"""

    stripped = (content or "").strip()
    if not stripped:
        fallback = _fallback_text(title, attachment_links)
        if not fallback:
            return []
        return [
            NoticeChunkData(
                content=fallback,
                section_title=None,
                token_count=estimate_token_count(fallback),
                chunk_index=0,
            )
        ]

    if len(stripped) <= MAX_NOTICE_SINGLE_CHUNK_CHARS:
        return [
            NoticeChunkData(
                content=stripped,
                section_title=None,
                token_count=estimate_token_count(stripped),
                chunk_index=0,
            )
        ]

    pieces = chunk_document(stripped)
    if not pieces:
        # 切分器把纯分页符等噪声清理后为空时，保留原始正文避免丢内容。
        return [
            NoticeChunkData(
                content=stripped,
                section_title=None,
                token_count=estimate_token_count(stripped),
                chunk_index=0,
            )
        ]
    return [
        NoticeChunkData(
            content=piece.content,
            section_title=piece.section_title,
            token_count=piece.token_count,
            chunk_index=index,
        )
        for index, piece in enumerate(pieces)
    ]


def chunk_notice(notice: NoticeSnapshot) -> list[NoticeChunkData]:
    return build_notice_chunks(
        title=notice.title,
        content=notice.content,
        attachment_links=notice.attachment_links,
    )


async def replace_notice_chunks(
    session: AsyncSession,
    notice: NoticeSnapshot,
) -> int:
    """先删旧片再插新片；新片向量置空，等待后续批量补齐。"""

    await session.execute(
        delete(NoticeChunk).where(NoticeChunk.notice_id == notice.id)
    )
    chunks = chunk_notice(notice)
    session.add_all(
        [
            NoticeChunk(
                notice_id=notice.id,
                chunk_index=chunk.chunk_index,
                section_title=chunk.section_title,
                content=chunk.content,
                token_count=chunk.token_count,
                embedding=None,
            )
            for chunk in chunks
        ]
    )
    await session.flush()
    return len(chunks)


async def ensure_notice_chunks(
    session: AsyncSession,
    notice_ids: Sequence[int] | None = None,
) -> int:
    """为尚无任何切片的存量通知幂等补切，返回补切通知数。"""

    statement = (
        select(NoticeSnapshot)
        .outerjoin(NoticeChunk, NoticeChunk.notice_id == NoticeSnapshot.id)
        .where(NoticeChunk.id.is_(None))
        .order_by(NoticeSnapshot.id)
    )
    if notice_ids is not None:
        ids = list(dict.fromkeys(int(value) for value in notice_ids))
        if not ids:
            return 0
        statement = statement.where(NoticeSnapshot.id.in_(ids))

    notices = list(await session.scalars(statement))
    for notice in notices:
        session.add_all(
            [
                NoticeChunk(
                    notice_id=notice.id,
                    chunk_index=chunk.chunk_index,
                    section_title=chunk.section_title,
                    content=chunk.content,
                    token_count=chunk.token_count,
                    embedding=None,
                )
                for chunk in chunk_notice(notice)
            ]
        )
    if notices:
        await session.flush()
    return len(notices)
