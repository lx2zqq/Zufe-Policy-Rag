"""内存级 jieba + rank-bm25 索引管理器。"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import jieba
from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeChunk, NoticeSnapshot
from app.models.policy import STUDENT_QA_EXCLUDED_CATEGORY, PolicyChunk, PolicyDocument

logger = logging.getLogger(__name__)

POLICY_CUSTOM_WORDS = (
    "浙财大",
    "浙江财经大学",
    "勤工助学",
    "学分绩点",
    "缓考",
    "综合测评",
    "荣誉称号",
    "奖助学金",
    "学籍异动",
    "休学",
    "复学",
    "家庭经济困难",
    "国家奖学金",
    "省政府奖学金",
    "优秀学生奖学金",
    "违纪处分",
    "学生申诉",
    "大类分流",
    "课程替代",
    "免修",
    "校历",
)
for _word in POLICY_CUSTOM_WORDS:
    jieba.add_word(_word)

STOPWORDS = {
    "的",
    "了",
    "吗",
    "呢",
    "啊",
    "是",
    "在",
    "和",
    "与",
    "及",
    "或",
    "请问",
    "一下",
    "怎么",
    "如何",
    "什么",
    "哪些",
    "可以",
    "能否",
    "还能",
    "是否",
}
TOKEN_RE = re.compile(r"[一-鿿A-Za-z0-9]+")


@dataclass(slots=True)
class Bm25PolicyEntry:
    chunk_id: int
    document_id: int
    title: str
    doc_number: str | None
    clause_number: str | None
    section_title: str | None
    content: str
    status: str
    source_url: str | None
    source_portal: str
    excluded_from_student_qa: bool = False


@dataclass(slots=True)
class Bm25NoticeEntry:
    chunk_id: int
    notice_id: int
    title: str
    section_title: str | None
    source_portal: str
    notice_type: str
    content: str
    source_url: str
    publish_date: str | None
    fetched_at: str | None
    is_expired: bool
    keep_forever: bool = False


@dataclass(slots=True)
class Bm25Hit:
    entry: Bm25PolicyEntry | Bm25NoticeEntry
    score: float


def tokenize(text: str) -> list[str]:
    """中文分词并过滤空白、标点与高频无意义词。"""

    tokens: list[str] = []
    for raw in jieba.lcut_for_search(text):
        token = raw.strip().lower()
        if not token or token in STOPWORDS or not TOKEN_RE.fullmatch(token):
            continue
        if len(token) == 1 and not token.isdigit() and not token.isascii():
            continue
        tokens.append(token)
    return tokens


class BM25Index:
    """线程安全、可原子热替换的政策与通知双索引。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rebuild_lock: asyncio.Lock | None = None
        self._rebuild_lock_loop: asyncio.AbstractEventLoop | None = None
        self._policy_entries: list[Bm25PolicyEntry] = []
        self._notice_entries: list[Bm25NoticeEntry] = []
        self._policy_bm25: BM25Okapi | None = None
        self._notice_bm25: BM25Okapi | None = None
        self._loaded = False
        self._rebuilt_at: str | None = None

    @property
    def is_ready(self) -> bool:
        with self._lock:
            return self._loaded

    @property
    def policy_count(self) -> int:
        with self._lock:
            return len(self._policy_entries)

    @property
    def notice_count(self) -> int:
        with self._lock:
            return len(self._notice_entries)

    def _get_rebuild_lock(self) -> asyncio.Lock:
        """按当前 running loop 懒创建锁，避免跨事件循环复用报错。"""

        loop = asyncio.get_running_loop()
        with self._lock:
            if self._rebuild_lock is None or self._rebuild_lock_loop is not loop:
                self._rebuild_lock = asyncio.Lock()
                self._rebuild_lock_loop = loop
            return self._rebuild_lock

    async def rebuild_from_db(self, session: AsyncSession) -> None:
        """从 PostgreSQL 读取全部片段并在线程中构建，成功后原子替换。"""

        async with self._get_rebuild_lock():
            statement = select(
                PolicyChunk.id,
                PolicyChunk.document_id,
                PolicyDocument.title,
                PolicyDocument.doc_number,
                PolicyChunk.clause_number,
                PolicyChunk.section_title,
                PolicyChunk.content,
                PolicyDocument.status,
                PolicyDocument.source_url,
                PolicyDocument.source_portal,
                PolicyDocument.category,
            ).join(
                PolicyDocument,
                PolicyChunk.document_id == PolicyDocument.id,
            )
            rows = (await session.execute(statement)).all()
            policy_entries = [
                Bm25PolicyEntry(
                    chunk_id=chunk_id,
                    document_id=document_id,
                    title=title,
                    doc_number=doc_number,
                    clause_number=clause_number,
                    section_title=section_title,
                    content=content,
                    status=status,
                    source_url=source_url,
                    source_portal=source_portal,
                    excluded_from_student_qa=category == STUDENT_QA_EXCLUDED_CATEGORY,
                )
                for (
                    chunk_id,
                    document_id,
                    title,
                    doc_number,
                    clause_number,
                    section_title,
                    content,
                    status,
                    source_url,
                    source_portal,
                    category,
                ) in rows
            ]
            notice_statement = select(
                NoticeChunk.id,
                NoticeChunk.notice_id,
                NoticeChunk.section_title,
                NoticeChunk.content,
                NoticeSnapshot.title,
                NoticeSnapshot.source_portal,
                NoticeSnapshot.notice_type,
                NoticeSnapshot.source_url,
                NoticeSnapshot.publish_date,
                NoticeSnapshot.fetched_at,
                NoticeSnapshot.is_expired,
                NoticeSnapshot.keep_forever,
            ).join(
                NoticeSnapshot,
                NoticeChunk.notice_id == NoticeSnapshot.id,
            )
            notices = (await session.execute(notice_statement)).all()
            notice_entries = [
                Bm25NoticeEntry(
                    chunk_id=chunk_id,
                    notice_id=notice_id,
                    title=title,
                    section_title=section_title,
                    source_portal=source_portal,
                    notice_type=notice_type,
                    content=(content or title).strip(),
                    source_url=source_url,
                    publish_date=publish_date.isoformat() if publish_date else None,
                    fetched_at=fetched_at.isoformat() if fetched_at else None,
                    is_expired=is_expired,
                    keep_forever=bool(keep_forever),
                )
                for (
                    chunk_id,
                    notice_id,
                    section_title,
                    content,
                    title,
                    source_portal,
                    notice_type,
                    source_url,
                    publish_date,
                    fetched_at,
                    is_expired,
                    keep_forever,
                ) in notices
            ]

            await asyncio.to_thread(self.load_entries, policy_entries, notice_entries)
            logger.info(
                "BM25 索引已加载：政策片段 %s 条，通知快照 %s 条",
                len(policy_entries),
                len(notice_entries),
            )

    def load_entries(
        self,
        policy_entries: list[Bm25PolicyEntry],
        notice_entries: list[Bm25NoticeEntry],
    ) -> None:
        """同步构建索引后一次性替换；供启动加载和测试使用。"""

        policy_corpus = [
            tokenize(
                " ".join(
                    part
                    for part in (
                        entry.title,
                        entry.section_title,
                        entry.clause_number,
                        entry.content,
                    )
                    if part
                )
            )
            for entry in policy_entries
        ]
        notice_corpus = [
            tokenize(
                " ".join(
                    part
                    for part in (entry.title, entry.section_title, entry.content)
                    if part
                )
            )
            for entry in notice_entries
        ]
        policy_bm25 = BM25Okapi(policy_corpus) if policy_corpus else None
        notice_bm25 = BM25Okapi(notice_corpus) if notice_corpus else None

        with self._lock:
            self._policy_entries = policy_entries
            self._notice_entries = notice_entries
            self._policy_bm25 = policy_bm25
            self._notice_bm25 = notice_bm25
            self._loaded = True
            self._rebuilt_at = datetime.now(UTC).isoformat(timespec="seconds")

    def search_policy(
        self,
        query: str,
        *,
        valid_doc_ids: set[int] | None,
        top_k: int = 20,
    ) -> list[Bm25Hit]:
        tokens = tokenize(query)
        if not tokens:
            return []
        with self._lock:
            bm25 = self._policy_bm25
            entries = list(self._policy_entries)
        if bm25 is None:
            return []

        scores = bm25.get_scores(tokens)
        hits: list[Bm25Hit] = []
        for index, entry in enumerate(entries):
            if entry.excluded_from_student_qa:
                continue
            if valid_doc_ids is not None and entry.document_id not in valid_doc_ids:
                continue
            score = float(scores[index])
            if score > 0:
                hits.append(Bm25Hit(entry=entry, score=score))
        hits.sort(key=lambda hit: (-hit.score, _entry_identity(hit.entry)))
        return hits[:top_k]

    def search_notices(
        self,
        query: str,
        *,
        top_k: int = 20,
        include_expired: bool = False,
        only_expired: bool = False,
        notice_type: str | None = None,
    ) -> list[Bm25Hit]:
        tokens = tokenize(query)
        if not tokens:
            return []
        with self._lock:
            bm25 = self._notice_bm25
            entries = list(self._notice_entries)
        if bm25 is None:
            return []

        scores = bm25.get_scores(tokens)
        hits: list[Bm25Hit] = []
        for index, entry in enumerate(entries):
            archived = entry.is_expired and not entry.keep_forever
            if only_expired:
                if not archived:
                    continue
            elif archived and not include_expired:
                continue
            if notice_type is not None and entry.notice_type != notice_type:
                continue
            score = float(scores[index])
            if score > 0:
                hits.append(Bm25Hit(entry=entry, score=score))
        hits.sort(key=lambda hit: (-hit.score, _entry_identity(hit.entry)))
        return hits[:top_k]

    def health(self) -> dict[str, Any]:
        with self._lock:
            if not self._loaded:
                return {
                    "status": "not_initialized",
                    "detail": "内存 BM25 索引尚未加载",
                }
            detail = (
                f"BM25 索引就绪：政策片段 {len(self._policy_entries)} 条，"
                f"通知切片 {len(self._notice_entries)} 条"
            )
            return {
                "status": "ready",
                "detail": detail,
                "policy_chunks": len(self._policy_entries),
                "notices": len(self._notice_entries),
                "rebuilt_at": self._rebuilt_at,
            }


def _entry_identity(entry: Bm25PolicyEntry | Bm25NoticeEntry) -> int:
    return entry.chunk_id


bm25_index = BM25Index()
