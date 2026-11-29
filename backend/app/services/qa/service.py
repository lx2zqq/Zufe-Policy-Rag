"""G0 / G1 / G2 问答服务与降级策略。"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.notice import ProcessChecklist
from app.models.qa import QaRecord, QaSession
from app.services.grounding.citation_verifier import (
    append_answer_limitations,
    build_all_citations,
    verify_citations,
)
from app.services.llm.client import CallMetadata
from app.services.qa.prompts import (
    build_g0_messages,
    build_g1_messages,
    build_g2_messages,
    format_version_context,
)
from app.services.retrieval.bm25_index import bm25_index
from app.services.retrieval.hybrid_retriever import HybridRetriever, RetrievalError
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)
from app.services.retrieval.version_resolver import VersionResolver

logger = logging.getLogger(__name__)

G0_UNAVAILABLE_ANSWER = (
    "当前生成模型暂时不可用。G0 模式未启用检索，无法在缺少证据的情况下提供可靠回答，"
    "请稍后重试，或切换到 G2 模式使用原文检索结果。"
)
NO_EVIDENCE_ANSWER = (
    "未检索到可用于确定性回答的现行有效政策证据。为避免误答，系统不生成结论。"
    "请核对政策名称、年级或学生类别，或通过学校官方渠道进一步确认。"
)
PROCESS_KEYWORDS = {
    "缓考申请": ("缓考",),
    "勤工助学申请": ("勤工助学", "勤工俭学"),
    "成绩证明开具": ("成绩证明", "成绩单"),
    "休学办理": ("休学",),
    "复学办理": ("复学",),
    "奖助学金申请": ("奖助学金", "奖学金", "助学金", "资助"),
}


@dataclass(slots=True)
class QAResult:
    """问答服务内部结果，由 API Schema 转换后返回。"""

    answer: str
    citations: list[dict[str, Any]]
    session_id: int
    record_id: int
    mode: str
    has_version_conflict: bool
    is_abstained: bool
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    trace: dict[str, Any]
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)


class QAService:
    """统一编排槽位、版本过滤、检索、生成与引用校验。"""

    def __init__(
        self,
        *,
        deepseek: Any,
        embedding: Any,
        reranker: Any,
        bm25: Any = bm25_index,
        retriever_factory: Any = HybridRetriever,
        version_resolver: VersionResolver | None = None,
    ) -> None:
        self.deepseek = deepseek
        self.embedding = embedding
        self.reranker = reranker
        self.bm25 = bm25
        self.retriever_factory = retriever_factory
        self.version_resolver = version_resolver or VersionResolver()

    async def ask(
        self,
        db: AsyncSession,
        *,
        question: str,
        mode: str,
        session_id: int | None = None,
        grade: str | None = None,
        student_type: str | None = None,
        user_id: int | None = None,
    ) -> QAResult:
        started = time.perf_counter()
        question = question.strip()
        slots = extract_slots(
            question,
            grade_hint=grade,
            student_type_hint=student_type,
        )
        qa_session = await self._resolve_session(
            db,
            session_id=session_id,
            user_id=user_id,
            question=question,
        )
        trace: dict[str, Any] = {
            "mode": mode,
            "slots": slots.to_dict(),
            "model_calls": [],
            "warnings": [],
            "degraded": False,
        }
        calls: list[CallMetadata] = []

        answer = ""
        citations: list[dict[str, Any]] = []
        has_version_conflict = False
        is_abstained = False
        degraded = False
        warnings: list[str] = []

        if mode == "G0":
            trace["retrieval"] = {"enabled": False}
            try:
                result = await self.deepseek.chat(build_g0_messages(question))
                answer = result.content
                calls.append(result.metadata)
                trace["model_calls"].append(result.metadata.model_dump())
            except Exception as exc:
                logger.warning("G0 生成服务不可用：%s", exc)
                answer = G0_UNAVAILABLE_ANSWER
                is_abstained = True
                degraded = True
                trace["degraded_mode"] = "generation_unavailable_g0"
                warnings.append("DeepSeek 生成服务不可用，G0 无法生成回答。")

        elif mode == "G1":
            trace["version"] = {"enabled": False}
            bundle = await self._vector_only_retrieval(db, question)
            trace["retrieval"] = bundle.trace
            evidence = bundle.all_evidence
            if not evidence:
                answer = NO_EVIDENCE_ANSWER
                is_abstained = True
                warnings.append("G1 纯向量检索未返回证据。")
                trace["citation_check"] = {
                    "mode": "no_evidence",
                    "has_valid_citation": False,
                }
            else:
                try:
                    result = await self.deepseek.chat(
                        build_g1_messages(question, evidence)
                    )
                    calls.append(result.metadata)
                    trace["model_calls"].append(result.metadata.model_dump())
                    verification = verify_citations(result.content, evidence)
                    answer = append_answer_limitations(
                        verification.answer,
                        warnings=verification.warnings,
                    )
                    citations = verification.citations
                    warnings.extend(verification.warnings)
                    if _looks_like_abstention(verification.answer):
                        is_abstained = True
                        trace["abstention_detected"] = True
                    trace["citation_check"] = verification.to_trace()
                except Exception as exc:
                    logger.warning("G1 生成服务不可用，返回纯检索结果：%s", exc)
                    answer = _build_degraded_answer(
                        evidence,
                        version_context=None,
                        process_context=[],
                    )
                    citations = build_all_citations(evidence)
                    degraded = True
                    trace["degraded_mode"] = "retrieval_only"
                    warnings.append("DeepSeek 生成服务不可用，已降级返回原文条款。")
                    trace["citation_check"] = {
                        "mode": "retrieval_only",
                        "has_valid_citation": bool(citations),
                    }

        else:
            retriever = self._build_retriever(db)
            version_context = await self.version_resolver.resolve(
                db,
                slots,
                question=question,
            )
            trace["version"] = version_context.to_trace()
            has_version_conflict = version_context.version_conflict
            process_context = await self._load_process_context(db, question, slots)
            if process_context:
                trace["process_checklists"] = process_context
            bundle = await retriever.retrieve(question, slots, version_context)
            trace["retrieval"] = bundle.trace
            evidence = bundle.all_evidence
            warnings.extend(version_context.warnings)
            expired_warnings = [
                f"通知「{item.doc_title}」已过期，仅可作为历史参考。"
                for item in bundle.notice_evidence
                if item.is_expired
            ]
            warnings.extend(expired_warnings)

            if not evidence:
                answer = _build_no_evidence_answer(
                    version_context=version_context,
                    process_context=process_context,
                )
                is_abstained = True
                trace["citation_check"] = {
                    "mode": "no_evidence",
                    "has_valid_citation": False,
                }
            else:
                try:
                    result = await self.deepseek.chat(
                        build_g2_messages(
                            question,
                            slots,
                            evidence,
                            version_context,
                            process_context,
                        )
                    )
                    calls.append(result.metadata)
                    trace["model_calls"].append(result.metadata.model_dump())
                    verification = verify_citations(result.content, evidence)
                    all_warnings = [*verification.warnings, *warnings]
                    answer = append_answer_limitations(
                        verification.answer,
                        warnings=all_warnings,
                    )
                    citations = verification.citations
                    warnings = all_warnings
                    if _looks_like_abstention(verification.answer):
                        is_abstained = True
                        trace["abstention_detected"] = True
                    trace["citation_check"] = verification.to_trace()
                except Exception as exc:
                    logger.warning("G2 生成服务不可用，返回纯检索结果：%s", exc)
                    answer = _build_degraded_answer(
                        evidence,
                        version_context=version_context,
                        process_context=process_context,
                    )
                    citations = build_all_citations(evidence)
                    degraded = True
                    trace["degraded_mode"] = "retrieval_only"
                    warnings.append(
                        "DeepSeek 生成服务不可用，已降级返回原文条款、版本关系与流程清单。"
                    )
                    trace["citation_check"] = {
                        "mode": "retrieval_only",
                        "has_valid_citation": bool(citations),
                    }

        warnings = list(dict.fromkeys(warning for warning in warnings if warning))
        prompt_tokens = sum(call.prompt_tokens for call in calls)
        completion_tokens = sum(call.completion_tokens for call in calls)
        latency_ms = int((time.perf_counter() - started) * 1000)
        trace["warnings"] = warnings
        trace["degraded"] = degraded
        trace["latency_ms"] = latency_ms
        trace["prompt_tokens"] = prompt_tokens
        trace["completion_tokens"] = completion_tokens
        trace["citation_count"] = len(citations)

        record = QaRecord(
            session_id=qa_session.id,
            question=question,
            answer=answer,
            mode=mode,
            slots_json=slots.to_dict(),
            citations_json=citations,
            trace_json=trace,
            has_version_conflict=has_version_conflict,
            is_abstained=is_abstained,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        db.add(record)
        qa_session.updated_at = datetime.now(UTC)
        if qa_session.title == "新会话":
            qa_session.title = question[:50] or "新会话"
        await db.commit()
        await db.refresh(record)

        return QAResult(
            answer=answer,
            citations=citations,
            session_id=qa_session.id,
            record_id=record.id,
            mode=mode,
            has_version_conflict=has_version_conflict,
            is_abstained=is_abstained,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            trace=trace,
            degraded=degraded,
            warnings=warnings,
        )

    async def _vector_only_retrieval(
        self,
        db: AsyncSession,
        question: str,
    ) -> RetrievalBundle:
        retriever = self._build_retriever(db)
        try:
            return await retriever.retrieve_vector_only(question)
        except RetrievalError as exc:
            logger.warning("G1 向量检索失败：%s", exc)
            return RetrievalBundle(trace={"mode": "G1_vector_only", "error": str(exc)})

    def _build_retriever(self, db: AsyncSession) -> Any:
        return self.retriever_factory(
            db,
            embedding_client=self.embedding,
            reranker=self.reranker,
            deepseek=self.deepseek,
            bm25=self.bm25,
        )

    async def _resolve_session(
        self,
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
            title=question[:50] or "新会话",
        )
        db.add(qa_session)
        await db.flush()
        return qa_session

    async def _load_process_context(
        self,
        db: AsyncSession,
        question: str,
        slots: QuerySlots,
    ) -> list[dict[str, Any]]:
        checklists = list(
            await db.scalars(select(ProcessChecklist).order_by(ProcessChecklist.id))
        )
        matched: list[ProcessChecklist] = []
        for checklist in checklists:
            if checklist.process_name in question:
                matched.append(checklist)
                continue
            keywords = PROCESS_KEYWORDS.get(checklist.process_name, ())
            if any(keyword in question for keyword in keywords):
                matched.append(checklist)
                continue
            if slots.policy_topic and slots.policy_topic in checklist.process_name:
                matched.append(checklist)
        return [
            {
                "process_name": checklist.process_name,
                "category": checklist.category,
                "steps": checklist.steps_json,
                "updated_at": checklist.updated_at.isoformat()
                if checklist.updated_at
                else None,
            }
            for checklist in matched[:2]
        ]


def _build_degraded_answer(
    evidence: list[Evidence],
    *,
    version_context: VersionContext | None,
    process_context: list[dict[str, Any]],
) -> str:
    lines = [
        "当前生成模型暂时不可用，以下直接返回检索到的原文、版本信息与预置流程清单，"
        "未进行生成式归纳。"
    ]
    if version_context is not None:
        lines.append("\n版本信息：\n" + format_version_context(version_context))
    if process_context:
        lines.append(
            "\n预置流程清单（仅作办理参考）：\n"
            + _format_process_context(process_context)
        )
    lines.append("\n原文证据：")
    for item in evidence:
        clause = f"，{item.clause_number}" if item.clause_number else ""
        lines.append(
            f"[{item.index}] 《{item.doc_title}》{clause}（{item.status}）：{item.content}"
        )
        if item.source_url:
            lines.append(f"    原文链接：{item.source_url}")
    return "\n".join(lines)


def _build_no_evidence_answer(
    *,
    version_context: VersionContext,
    process_context: list[dict[str, Any]],
) -> str:
    lines = [NO_EVIDENCE_ANSWER]
    if version_context.warnings:
        lines.append("\n版本提示：\n" + "\n".join(f"- {item}" for item in version_context.warnings))
    if process_context:
        lines.append(
            "\n预置流程清单（仅作办理参考，缺失字段保持“未在公开材料中找到”）：\n"
            + _format_process_context(process_context)
        )
    return "\n".join(lines)


def _format_process_context(process_context: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in process_context:
        steps = item.get("steps") or {}
        lines.append(f"- {item.get('process_name')}：")
        if isinstance(steps, dict):
            for key, value in steps.items():
                if isinstance(value, list):
                    value = "；".join(str(entry) for entry in value)
                lines.append(f"  - {key}：{value}")
        else:
            lines.append(f"  - {steps}")
    return "\n".join(lines)


def _looks_like_abstention(answer: str) -> bool:
    """识别回答开头的明确拒答/证据不足，避免把局部说明误判为整体拒答。"""

    head = re.sub(r"[#*>`\s]+", "", answer)[:200]
    pattern = re.compile(
        r"根据现有证据.{0,20}(无法|不能|不足)|"
        r"^(无法|不能)(回答|提供|给出|确定|确认)|"
        r"证据不足|未检索到|没有足够证据"
    )
    return bool(pattern.search(head))
