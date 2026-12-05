"""问答会话归属校验、历史消息读取与问答记录落库。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.core.errors import AppError
from app.models.qa import QaRecord, QaSession

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.qa.pipelines import PipelineOutcome
    from app.services.retrieval.types import QuerySlots

logger = logging.getLogger(__name__)

DEFAULT_SESSION_TITLE = "新会话"
RULE_TITLE_MAX_LEN = 24
LLM_TITLE_TIMEOUT_SECONDS = 4.0
LLM_TITLE_MAX_TOKENS = 128
LLM_TITLE_MIN_QUESTION_LEN = 20

_CONVERSATIONAL_PREFIX_RE = re.compile(
    r"^(?:我想请问一下|请问一下|想问一下|想咨询一下|咨询一下|麻烦问一下|"
    r"请问|想问|问一下|关于)\s*[，,：:]?\s*"
)
_DOC_NUMBER_PAREN_RE = re.compile(
    r"[（(【\[]\s*[^（）()【】\[\]]{0,40}?〔\s*\d{4}\s*〕\s*\d+\s*号"
    r"\s*[）)】\]]"
)
_DOC_NUMBER_RE = re.compile(r"〔\s*\d{4}\s*〕\s*\d+\s*号")
_SCHOOL_PREFIX_RE = re.compile(r"^(?:浙江财经大学|浙财大|浙财院|浙财)")
_BOOK_TITLE_RE = re.compile(r"^《([^》]{1,60})》(.*)$", re.S)
_LEADING_CONNECTOR_RE = re.compile(r"^[中里的，,：:\s]+")
_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_TITLE_PUNCT = "。．，,；;！!？?：:、 \t"
_CLEAN_TITLE_CHARS = " \t\"'“”‘’《》【】[]（）()" + _TRAILING_TITLE_PUNCT
_UNSAFE_TAIL = "（(【[《〈“‘'\"·、，,：:；;-—/〔〕】）)]"
_BREAK_PUNCT = "，。；！？、：,;!?"

SESSION_TITLE_SYSTEM_PROMPT = """你是高校政策问答系统的会话标题生成器。
请根据用户问题生成 10–18 个汉字的精炼标题，突出政策主题与核心问法。
只输出标题本身，不要引号、书名号、标点或解释。"""


def build_rule_session_title(
    question: str,
    max_len: int = RULE_TITLE_MAX_LEN,
) -> str:
    """零延迟规则标题：去口语前缀、文号噪音，并在安全边界截断。"""

    text = _WHITESPACE_RE.sub(" ", question).strip()
    while True:
        stripped = _CONVERSATIONAL_PREFIX_RE.sub("", text, count=1).strip()
        if stripped == text:
            break
        text = stripped
    text = _DOC_NUMBER_PAREN_RE.sub("", text)
    text = _DOC_NUMBER_RE.sub("", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    text = text.strip(_TRAILING_TITLE_PUNCT)
    if not text or max_len <= 0:
        return DEFAULT_SESSION_TITLE

    book = _BOOK_TITLE_RE.match(text)
    if book:
        raw_topic = book.group(1).strip()
        topic = _SCHOOL_PREFIX_RE.sub("", raw_topic).strip() or raw_topic
        ask = _LEADING_CONNECTOR_RE.sub("", book.group(2)).strip()
        ask = ask.strip(_TRAILING_TITLE_PUNCT)
        if not ask:
            return _truncate_title(topic, max_len)
        ask_budget = max_len - len(topic) - 1
        if ask_budget >= 4:
            if len(ask) > ask_budget:
                ask = f"{_truncate_plain(ask, ask_budget - 1)}…"
            candidate = f"{topic}：{ask}"
            if len(candidate) <= max_len:
                return candidate
        candidate = f"{topic}{ask}"
        if len(candidate) <= max_len:
            return candidate
        # 去校名后的主题仍超长时直接截断主题，避免退回带校名的原串。
        return _truncate_title(topic, max_len)

    return _truncate_title(text, max_len)


def clean_llm_session_title(
    raw: str,
    max_len: int = RULE_TITLE_MAX_LEN,
) -> str | None:
    """清洗模型标题输出；空结果或过短标题返回 None 由规则标题兜底。"""

    text = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    text = re.sub(r"^(?:会话)?标题\s*[：:]\s*", "", text).strip()
    text = text.strip(_CLEAN_TITLE_CHARS)
    text = _WHITESPACE_RE.sub(" ", text)
    if len(text) < 2:
        return None
    return _truncate_title(text, max_len)


async def generate_llm_session_title(
    deepseek: Any,
    question: str,
    *,
    timeout_seconds: float = LLM_TITLE_TIMEOUT_SECONDS,
    max_tokens: int = LLM_TITLE_MAX_TOKENS,
) -> str | None:
    """轻量生成会话标题；任何失败或超时都静默返回 None。"""

    if deepseek is None or not getattr(deepseek, "is_configured", False):
        return None
    messages = [
        {"role": "system", "content": SESSION_TITLE_SYSTEM_PROMPT},
        {"role": "user", "content": f"用户问题：{question.strip()}"},
    ]
    try:
        result = await asyncio.wait_for(
            deepseek.chat(messages, temperature=0.2, max_tokens=max_tokens),
            timeout=timeout_seconds,
        )
    except TimeoutError:
        logger.info("会话标题生成超时，保留规则标题")
        return None
    except Exception as exc:
        logger.warning("会话标题生成失败，保留规则标题：%s", exc)
        return None
    content = getattr(result, "content", None)
    if not isinstance(content, str):
        return None
    return clean_llm_session_title(content)


async def maybe_refine_session_title(
    db: AsyncSession,
    *,
    deepseek: Any,
    qa_session: QaSession,
    question: str,
    timeout_seconds: float = LLM_TITLE_TIMEOUT_SECONDS,
) -> str | None:
    """首轮问答落库后尝试用 LLM 精炼标题；失败时保留规则标题。"""

    try:
        return await _refine_session_title(
            db,
            deepseek=deepseek,
            qa_session=qa_session,
            question=question,
            timeout_seconds=timeout_seconds,
        )
    except Exception:
        logger.warning("会话标题精炼失败，保留规则标题", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()
        return None


async def _refine_session_title(
    db: AsyncSession,
    *,
    deepseek: Any,
    qa_session: QaSession,
    question: str,
    timeout_seconds: float,
) -> str | None:
    normalized = question.strip()
    if len(normalized) <= LLM_TITLE_MIN_QUESTION_LEN:
        return None
    if qa_session.title != build_rule_session_title(normalized):
        return None
    record_count = await db.scalar(
        select(func.count(QaRecord.id)).where(QaRecord.session_id == qa_session.id)
    )
    if int(record_count or 0) != 1:
        return None
    refined = await generate_llm_session_title(
        deepseek,
        normalized,
        timeout_seconds=timeout_seconds,
    )
    if not refined or refined == qa_session.title:
        return None
    qa_session.title = refined
    await db.commit()
    return refined


def _cut_at_safe_boundary(text: str, limit: int) -> str:
    """避免在数字或英文单词中间截断。"""

    cut = text[:limit]
    while cut:
        next_char = text[len(cut)] if len(cut) < len(text) else ""
        if cut[-1].isdigit() and next_char.isdigit():
            cut = cut[:-1]
            continue
        if (
            cut[-1].isascii()
            and cut[-1].isalnum()
            and next_char.isascii()
            and next_char.isalnum()
        ):
            cut = cut[:-1]
            continue
        break
    return cut


def _truncate_plain(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = _cut_at_safe_boundary(text, limit)
    cut = cut.rstrip(_UNSAFE_TAIL + " ")
    return cut or text[:limit]


def _truncate_title(text: str, max_len: int) -> str:
    text = text.strip()
    if len(text) <= max_len:
        return text
    if max_len <= 1:
        return "…"
    cut = _cut_at_safe_boundary(text, max_len - 1)
    cut = cut.rstrip(_UNSAFE_TAIL + " ")
    boundary = max((cut.rfind(char) for char in _BREAK_PUNCT), default=-1)
    if boundary >= max(4, (max_len - 1) // 2):
        cut = cut[:boundary].rstrip(_UNSAFE_TAIL + " ")
    if not cut:
        cut = text[: max_len - 1]
    return f"{cut}…"


async def resolve_qa_session(
    db: AsyncSession,
    *,
    session_id: int | None,
    user_id: int | None,
    question: str,
) -> QaSession:
    if session_id is not None:
        qa_session = await db.get(QaSession, session_id)
        if qa_session is None:
            raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
        if qa_session.user_id != user_id:
            raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")
        return qa_session

    qa_session = QaSession(
        user_id=user_id,
        title=build_rule_session_title(question),
    )
    db.add(qa_session)
    await db.flush()
    return qa_session


async def check_session_access(
    db: AsyncSession,
    *,
    session_id: int | None,
    user_id: int | None,
) -> None:
    """流式响应开始前完成会话归属校验，保证错误可按统一 JSON 返回。"""

    if session_id is None:
        return
    qa_session = await db.get(QaSession, session_id)
    if qa_session is None:
        raise AppError(404, "SESSION_NOT_FOUND", "问答会话不存在")
    if qa_session.user_id != user_id:
        raise AppError(403, "SESSION_FORBIDDEN", "无权访问该问答会话")


async def read_prior_context(
    db: AsyncSession,
    session_id: int,
) -> list[dict[str, str]]:
    records = list(
        await db.scalars(
            select(QaRecord)
            .where(QaRecord.session_id == session_id)
            .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
            .limit(2)
        )
    )
    return [
        {
            "question": record.question,
            "answer": record.answer[:800],
            "mode": record.mode,
        }
        for record in reversed(records)
    ]


async def check_prior_clarification(
    db: AsyncSession,
    session_id: int,
) -> bool:
    latest = await db.scalar(
        select(QaRecord)
        .where(QaRecord.session_id == session_id)
        .order_by(QaRecord.created_at.desc(), QaRecord.id.desc())
        .limit(1)
    )
    if latest is None:
        return False
    return bool((latest.trace_json or {}).get("clarification"))


async def persist_qa_record(
    db: AsyncSession,
    *,
    qa_session: QaSession,
    question: str,
    mode: str,
    slots: QuerySlots,
    outcome: PipelineOutcome,
    trace: dict,
    latency_ms: int,
    prompt_tokens: int,
    completion_tokens: int,
) -> QaRecord:
    record = QaRecord(
        session_id=qa_session.id,
        question=question,
        answer=outcome.answer,
        mode=mode,
        slots_json=slots.to_dict(),
        citations_json=outcome.citations,
        trace_json=trace,
        has_version_conflict=outcome.has_version_conflict,
        is_abstained=outcome.is_abstained,
        latency_ms=latency_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )
    db.add(record)
    qa_session.updated_at = datetime.now(UTC)
    if qa_session.title in ("", DEFAULT_SESSION_TITLE):
        # 兼容旧版本落库的占位标题。
        qa_session.title = build_rule_session_title(question)
    await db.commit()
    await db.refresh(record)
    return record
