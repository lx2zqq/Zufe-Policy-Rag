"""版本感知的双路召回、RRF、精排、MMR 与通知检索。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notice import NoticeChunk, NoticeSnapshot
from app.models.policy import STUDENT_QA_EXCLUDED_CATEGORY, PolicyChunk, PolicyDocument
from app.services.ingestion.chunker import estimate_token_count
from app.services.llm.client import RerankOutcome
from app.services.retrieval.bm25_index import (
    Bm25Hit,
    Bm25NoticeEntry,
    Bm25PolicyEntry,
    bm25_index,
)
from app.services.retrieval.entity_aliases import (
    expand_query_with_aliases,
    resolved_entity_aliases,
)
from app.services.retrieval.ranking import (
    NOTICE_TOKEN_BUDGET,
    POLICY_TOKEN_BUDGET,
    reciprocal_rank_fusion,
    select_mmr,
    trim_by_token_budget,
)
from app.services.retrieval.types import (
    QuerySlots,
    RetrievalBundle,
    RetrievalCandidate,
    VersionContext,
)

logger = logging.getLogger(__name__)

VECTOR_TOP_K = 20
BM25_TOP_K = 20
FUSION_TOP_K = 15
NOTICE_FUSION_TOP_K = 8
NOTICE_VECTOR_TOP_K = 20
NOTICE_BM25_TOP_K = 20
NOTICE_RERANK_MIN_SCORE = 0.1
NOTICE_POLICY_QUERY_MIN_SCORE = 0.5
ARCHIVE_FALLBACK_ACTIVE_CONFIDENCE_THRESHOLD = 0.75
ARCHIVE_FALLBACK_MIN_RERANK_SCORE = 0.6
ARCHIVE_FALLBACK_MIN_VECTOR_SCORE = 0.65
ARCHIVE_FALLBACK_MIN_BM25_SCORE = 2.0
ARCHIVE_FALLBACK_POLICY_CONFIDENCE_THRESHOLD = 0.6
ARCHIVE_FALLBACK_POLICY_MIN_VECTOR_SCORE = 0.55
ARCHIVE_FALLBACK_OUTPERFORM_MARGIN = 0.2
ARCHIVE_FALLBACK_MAX_CANDIDATES = 2
ARCHIVE_FALLBACK_CURRENT_PERIOD_MARKERS = (
    "本学期",
    "这学期",
    "当前学期",
    "今年",
    "本年度",
    "本学年",
    "最新",
    "近期",
)
ARCHIVE_FALLBACK_KEYWORDS = (
    "流程",
    "步骤",
    "材料",
    "办理",
    "申请",
    "模板",
    "样表",
    "申请表",
    "登记表",
    "汇总表",
    "下载",
    "表格",
    "指南",
    "通知",
    "公告",
    "名单",
    "安排",
    "证明",
    "成绩单",
    "发放",
    "领取",
    "退换",
    "购买",
    "征订",
    "放假",
    "调休",
    "地点",
    "教材",
)
POLICY_RERANK_MIN_SCORE = 0.1
# 整库最高分都只是擦边弱相关时不触发低分保底捞回，避免把噪声扩进候选池。
POLICY_RERANK_RESCUE_MIN_TOP_SCORE = 0.25
POLICY_RERANK_SAME_DOC_MIN_SCORE = 0.005
POLICY_RERANK_SOFT_MIN_SCORE = 0.03
POLICY_RERANK_SOFT_MAX_SCORE = 0.06
POLICY_RERANK_RELATIVE_RATIO = 0.25
POLICY_RERANK_RESCUE_TARGET = 6
# 通知常按长文切片，末尾片段命中最容易丢掉开头的标题、背景与总时间窗口。
NOTICE_FIRST_CHUNK_COMPLETION_LIMIT = 3
CALENDAR_EXPAND_MAX_CHUNKS = 4
PRIORITY_NOTICE_SOURCE_TYPES = frozenset({"校历", "时效通知"})
CROSS_RERANK_TOP_K = 8
CROSS_DOC_EXTRA_LIMIT = 2
CROSS_DOC_MIN_RERANK_SCORE = 0.3
# 仅在文档足够小时整篇载入；大文档改为精排命中条款的邻接扩展。
FULL_DOC_MAX_CHUNKS = 12
FULL_DOC_MAX_TOKENS = 3000
ANCHOR_NEIGHBOR_SEED_TOP_K = 8
ANCHOR_MAX_CHUNKS = 16
ANCHOR_TOKEN_BUDGET = 4000
# 综述/条件/流程类问题需要完整条款，不能只靠零散高相关片段。
COMPREHENSIVE_QUESTION_RE = re.compile(
    r"怎么样|怎么|如何|条件|要求|资格|流程|步骤|材料|申请|办理|评定|评审|"
    r"认定|标准|有哪些|有什么|需要|规定|"
    r"多少钱|多少|金额|额度|奖金|几等|档次|等级|种类|类别"
)
# 点名具体条款时按精确取证处理，不触发整篇补全。
SPECIFIC_CLAUSE_RE = re.compile(r"第[零〇一二三四五六七八九十百\d]+条")


def _is_comprehensive_question(text: str | None) -> bool:
    if not text:
        return False
    return bool(COMPREHENSIVE_QUESTION_RE.search(text)) and not (
        SPECIFIC_CLAUSE_RE.search(text)
    )

NOTICE_SOURCE_TYPES = {
    "notice": "时效通知",
    "guide": "办事指南",
    "calendar": "校历",
}


class RetrievalError(RuntimeError):
    """离线或外部依赖不可用导致检索无法完成。"""


def _expand_query_with_aliases(
    question: str,
    trace: dict[str, Any],
    *,
    extra_text: str | None = None,
) -> str:
    """命中校内机构简称时追加官方全称参与召回，常规查询保持原样。"""

    aliases = resolved_entity_aliases(question)
    if extra_text:
        for alias, official in resolved_entity_aliases(extra_text).items():
            aliases.setdefault(alias, official)
    if aliases:
        trace["entity_aliases"] = aliases
    expanded = expand_query_with_aliases(question, aliases)
    if expanded != question:
        trace["query_expanded"] = True
    return expanded


class HybridRetriever:
    """在版本过滤后的文档集合内执行混合检索。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        embedding_client: Any,
        reranker: Any,
        deepseek: Any,
        bm25: Any = bm25_index,
        include_notices: bool = True,
        apply_version_filter: bool = True,
    ) -> None:
        self.session = session
        self.embedding_client = embedding_client
        self.reranker = reranker
        self.deepseek = deepseek
        self.bm25 = bm25
        self.include_notices = include_notices
        self.apply_version_filter = apply_version_filter

    async def retrieve(
        self,
        question: str,
        slots: QuerySlots,
        version_context: VersionContext,
    ) -> RetrievalBundle:
        trace: dict[str, Any] = {
            "vector_top_k": VECTOR_TOP_K,
            "bm25_top_k": BM25_TOP_K,
            "fusion_top_k": FUSION_TOP_K,
            "policy_budget": POLICY_TOKEN_BUDGET,
            "notice_budget": NOTICE_TOKEN_BUDGET,
            "include_notices": self.include_notices,
            "version_filter_applied": self.apply_version_filter,
        }
        expanded_question = _expand_query_with_aliases(question, trace)
        query_embedding = await self._embed_query(expanded_question, trace)

        policy_candidates, policy_trace = await self._retrieve_policy(
            expanded_question,
            query_embedding,
            version_context,
        )
        if self.include_notices:
            policy_high_confidence = _has_high_confidence_policy_hit(
                policy_candidates,
                policy_trace,
            )
            if policy_high_confidence:
                notice_candidates, notice_trace = await self._retrieve_notices(
                    expanded_question,
                    query_embedding,
                    slots=slots,
                    include_expired=slots.include_historical_notices,
                    suppress_archive_fallback=True,
                )
            else:
                notice_candidates, notice_trace = await self._retrieve_notices(
                    expanded_question,
                    query_embedding,
                    slots=slots,
                    include_expired=slots.include_historical_notices,
                )
        else:
            notice_candidates = []
            notice_trace = {
                "status": "disabled_by_ablation",
                "include_expired": slots.include_historical_notices,
                "intent": slots.intent,
            }
        trace["policy"] = policy_trace
        trace["notices"] = notice_trace
        trace["rerank_fallback"] = bool(
            policy_trace.get("rerank_fallback")
            or notice_trace.get("rerank_fallback")
        )

        policy_evidence = [
            candidate.to_evidence(index)
            for index, candidate in enumerate(policy_candidates, start=1)
        ]
        notice_start = len(policy_evidence) + 1
        notice_evidence = [
            candidate.to_evidence(notice_start + offset)
            for offset, candidate in enumerate(notice_candidates)
        ]
        trace["policy_evidence_count"] = len(policy_evidence)
        trace["notice_evidence_count"] = len(notice_evidence)
        return RetrievalBundle(
            policy_evidence=policy_evidence,
            notice_evidence=notice_evidence,
            trace=trace,
        )

    async def retrieve_policy_only(
        self,
        question: str,
        slots: QuerySlots,
        version_context: VersionContext,
        *,
        top_k: int | None = None,
        original_question: str | None = None,
    ) -> RetrievalBundle:
        """供 G3 search_policy 工具调用的政策专用通道。

        original_question 保留用户原始问法，避免 Planner 改写 query 后丢失
        综述类问题信号（如“申请条件/流程”）而跳过整篇条款补全。
        """

        trace: dict[str, Any] = {
            "channel": "policy_only",
            "vector_top_k": VECTOR_TOP_K,
            "bm25_top_k": BM25_TOP_K,
            "fusion_top_k": FUSION_TOP_K,
            "policy_budget": POLICY_TOKEN_BUDGET,
            "version_filter_applied": self.apply_version_filter,
        }
        expanded_question = _expand_query_with_aliases(
            question,
            trace,
            extra_text=original_question,
        )
        query_embedding = await self._embed_query(expanded_question, trace)
        candidates, policy_trace = await self._retrieve_policy(
            expanded_question,
            query_embedding,
            version_context,
            comprehensive_question=original_question,
        )
        trace["policy"] = policy_trace
        trace["rerank_fallback"] = bool(policy_trace.get("rerank_fallback"))
        # 整篇补全或邻接扩展时 top_k 会再次截断关键条款，仅在普通召回时应用。
        if top_k is not None and policy_trace.get("anchor_completion") not in {
            "full_document",
            "ranked_with_neighbors",
        }:
            candidates = candidates[:top_k]
        evidence = [
            candidate.to_evidence(index)
            for index, candidate in enumerate(candidates, start=1)
        ]
        trace["policy_evidence_count"] = len(evidence)
        return RetrievalBundle(policy_evidence=evidence, trace=trace)

    async def retrieve_notices_only(
        self,
        question: str,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        notice_type: str | None = None,
        top_k: int | None = None,
        suppress_archive_fallback: bool = False,
    ) -> RetrievalBundle:
        """供 G3 search_notices_and_calendar 工具调用的通知专用通道。"""

        trace: dict[str, Any] = {
            "channel": "notices_only",
            "include_expired": include_expired,
            "notice_type": notice_type,
        }
        if not self.include_notices:
            trace["status"] = "disabled_by_ablation"
            return RetrievalBundle(trace=trace)
        expanded_question = _expand_query_with_aliases(question, trace)
        query_embedding = await self._embed_query(expanded_question, trace)
        candidates, notice_trace = await self._retrieve_notices(
            expanded_question,
            query_embedding,
            slots=slots,
            include_expired=include_expired,
            notice_type=notice_type,
            suppress_archive_fallback=suppress_archive_fallback,
        )
        trace["notices"] = notice_trace
        trace["rerank_fallback"] = bool(notice_trace.get("rerank_fallback"))
        if top_k is not None:
            candidates = candidates[:top_k]
        evidence = [
            candidate.to_evidence(index)
            for index, candidate in enumerate(candidates, start=1)
        ]
        trace["notice_evidence_count"] = len(evidence)
        return RetrievalBundle(notice_evidence=evidence, trace=trace)

    async def retrieve_vector_only(
        self,
        question: str,
        *,
        top_k: int = FUSION_TOP_K,
    ) -> RetrievalBundle:
        """G1 基线：全库纯向量检索，不使用版本过滤、重排与通知。"""

        trace: dict[str, Any] = {"mode": "G1_vector_only", "top_k": top_k}
        query_embedding = await self._embed_query(question, trace)
        if query_embedding is None:
            raise RetrievalError("查询向量化失败，G1 纯向量检索不可用")

        try:
            candidates = await self._vector_policy_candidates(
                query_embedding,
                valid_doc_ids=None,
                limit=top_k,
            )
        except Exception as exc:
            logger.exception("G1 向量检索失败")
            raise RetrievalError(f"G1 向量检索失败：{exc}") from exc

        trimmed = trim_by_token_budget(candidates, budget=POLICY_TOKEN_BUDGET)
        trace["vector_candidates"] = len(candidates)
        trace["policy_evidence_count"] = len(trimmed)
        trace["version_filter"] = False
        trace["rerank"] = False
        trace["include_notices"] = False
        evidence = [
            candidate.to_evidence(index)
            for index, candidate in enumerate(trimmed, start=1)
        ]
        return RetrievalBundle(policy_evidence=evidence, trace=trace)

    async def _embed_query(
        self,
        question: str,
        trace: dict[str, Any],
    ) -> list[float] | None:
        client = self.embedding_client
        if client is None or not getattr(client, "is_configured", False):
            trace["query_embedding"] = {"status": "not_configured"}
            return None
        try:
            outcome = await client.embed_query(question)
        except Exception as exc:
            logger.warning("查询向量化失败，混合检索将仅使用 BM25：%s", exc)
            trace["query_embedding"] = {
                "status": "error",
                "error": str(exc),
            }
            return None
        if not outcome.vectors:
            trace["query_embedding"] = {"status": "empty"}
            return None
        trace["query_embedding"] = {
            "status": "ok",
            "metadata": outcome.metadata.model_dump(),
        }
        return outcome.vectors[0]

    async def _retrieve_policy(
        self,
        question: str,
        query_embedding: list[float] | None,
        version_context: VersionContext,
        *,
        comprehensive_question: str | None = None,
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        trace: dict[str, Any] = {
            "valid_doc_ids": version_context.valid_doc_ids,
            "anchor_doc_ids": version_context.anchor_doc_ids,
            "version_filter_applied": self.apply_version_filter,
            "vector_status": "skipped",
            "bm25_status": "skipped",
            "anchored": False,
        }
        valid_ids: set[int] | None = (
            set(version_context.valid_doc_ids) if self.apply_version_filter else None
        )
        anchor_ids: set[int] = (
            set(version_context.anchor_doc_ids) if self.apply_version_filter else set()
        )
        if valid_ids is not None and not valid_ids and not anchor_ids:
            trace["reason"] = "no_valid_documents"
            return [], trace

        if anchor_ids:
            return await self._retrieve_policy_anchored(
                question,
                query_embedding,
                valid_ids=valid_ids,
                anchor_ids=anchor_ids,
                trace=trace,
                comprehensive_question=comprehensive_question,
            )

        ranked, policy_trace = await self._retrieve_policy_ranked(
            question,
            query_embedding,
            doc_ids=valid_ids,
            rerank_top_n=FUSION_TOP_K,
        )
        trace.update(policy_trace)
        trace["mmr_embedding_hydrated"] = await self._hydrate_missing_embeddings(
            ranked
        )
        deduplicated = select_mmr(ranked, _relevance_scores(ranked), lambda_=0.7)
        trimmed = trim_by_token_budget(deduplicated, budget=POLICY_TOKEN_BUDGET)
        trace["mmr_candidates"] = len(deduplicated)
        trace["final_candidates"] = len(trimmed)
        return trimmed, trace

    async def _retrieve_policy_anchored(
        self,
        question: str,
        query_embedding: list[float] | None,
        *,
        valid_ids: set[int] | None,
        anchor_ids: set[int],
        trace: dict[str, Any],
        comprehensive_question: str | None = None,
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        """用户点名政策时优先在锚定文档内召回，只补充少量跨文档高分证据。"""

        trace["anchored"] = True
        primary, primary_trace = await self._retrieve_policy_ranked(
            question,
            query_embedding,
            doc_ids=anchor_ids,
            rerank_top_n=FUSION_TOP_K,
        )
        trace.update(primary_trace)

        cross_documents: list[RetrievalCandidate] = []
        if len(anchor_ids) == 1:
            cross_scope = (
                (valid_ids or set()) - anchor_ids if valid_ids is not None else None
            )
            if cross_scope:
                cross_raw, cross_trace = await self._retrieve_policy_ranked(
                    question,
                    query_embedding,
                    doc_ids=cross_scope,
                    rerank_top_n=CROSS_RERANK_TOP_K,
                    allow_low_score_rescue=False,
                )
                if cross_trace.get("rerank_status") in {"ok", "fallback_ok"}:
                    cross_documents = [
                        candidate
                        for candidate in cross_raw
                        if candidate.rerank_score is not None
                        and candidate.rerank_score >= CROSS_DOC_MIN_RERANK_SCORE
                    ][:CROSS_DOC_EXTRA_LIMIT]
                trace["cross_document"] = {
                    **cross_trace,
                    "kept": len(cross_documents),
                    "min_score": CROSS_DOC_MIN_RERANK_SCORE,
                }
                trace["rerank_fallback"] = bool(
                    trace.get("rerank_fallback")
                    or cross_trace.get("rerank_fallback")
                )
            else:
                trace["cross_document"] = {"status": "no_cross_documents"}
        else:
            trace["cross_document"] = {"status": "skipped_multi_anchor"}

        # Planner 改写后的 query 与用户原问法任一具备综述信号即补全整篇条款。
        comprehensive = _is_comprehensive_question(question) or _is_comprehensive_question(
            comprehensive_question
        )
        if len(anchor_ids) == 1 and comprehensive:
            anchor_document_id = next(iter(anchor_ids))
            primary_by_chunk_id = {
                candidate.chunk_id: candidate
                for candidate in primary
                if candidate.chunk_id is not None
            }
            full_document = await self._load_full_document_candidates(
                anchor_document_id
            )
            if full_document is not None:
                for candidate in full_document:
                    matched = (
                        primary_by_chunk_id.get(candidate.chunk_id)
                        if candidate.chunk_id is not None
                        else None
                    )
                    if matched is not None:
                        candidate.rerank_score = matched.rerank_score
                        candidate.rrf_score = matched.rrf_score
                        candidate.vector_score = matched.vector_score
                        candidate.bm25_score = matched.bm25_score
                deduplicated = full_document
                trace["anchor_completion"] = "full_document"
            else:
                # 大文档不再整篇倾倒，改为扩展精排命中条款的相邻片段。
                neighbors = await self._load_anchor_neighbor_candidates(
                    anchor_document_id,
                    primary[:ANCHOR_NEIGHBOR_SEED_TOP_K],
                )
                if neighbors:
                    deduplicated = neighbors
                    trace["anchor_completion"] = "ranked_with_neighbors"
                else:
                    # 邻接查询不可用时不做同文档 MMR 惩罚，保留重排顺序。
                    deduplicated = primary
                    trace["anchor_completion"] = "ranked_partial"
            # 同文档 MMR 会压制“第七条”这类前提条款，综述类问题直接跳过。
            trace["mmr_skipped"] = True
        else:
            trace["mmr_skipped"] = False
            trace["mmr_embedding_hydrated"] = await self._hydrate_missing_embeddings(
                primary
            )
            deduplicated = select_mmr(
                primary,
                _relevance_scores(primary),
                lambda_=0.7,
            )

        trimmed = trim_by_token_budget(deduplicated, budget=POLICY_TOKEN_BUDGET)
        primary_count = len(trimmed)
        used = sum(estimate_token_count(candidate.content) for candidate in trimmed)
        trimmed = _append_with_budget(
            trimmed,
            cross_documents,
            budget=max(0, POLICY_TOKEN_BUDGET - used),
        )
        trace["cross_document_evidence_count"] = len(trimmed) - primary_count
        trace["mmr_candidates"] = len(deduplicated)
        trace["final_candidates"] = len(trimmed)
        return trimmed, trace

    async def _retrieve_policy_ranked(
        self,
        question: str,
        query_embedding: list[float] | None,
        *,
        doc_ids: set[int] | None,
        rerank_top_n: int,
        allow_low_score_rescue: bool = True,
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        """在指定文档集合内完成双路召回与精排，返回精排后的候选。"""

        trace: dict[str, Any] = {
            "doc_id_filter_count": len(doc_ids) if doc_ids is not None else None,
            "vector_status": "skipped",
            "bm25_status": "skipped",
        }
        if doc_ids is not None and not doc_ids:
            trace["reason"] = "no_candidate_documents"
            return [], trace

        vector_task = self._vector_policy_candidates(
            query_embedding,
            valid_doc_ids=doc_ids,
            limit=VECTOR_TOP_K,
        )
        bm25_task = asyncio.to_thread(
            self.bm25.search_policy,
            question,
            valid_doc_ids=doc_ids,
            top_k=BM25_TOP_K,
        )
        vector_result, bm25_result = await _gather_scored_calls(
            vector_task,
            bm25_task,
        )

        vector_candidates: list[RetrievalCandidate] = []
        if isinstance(vector_result, Exception):
            trace["vector_status"] = "error"
            trace["vector_error"] = str(vector_result)
        elif query_embedding is None:
            trace["vector_status"] = "unavailable"
        else:
            vector_candidates = vector_result
            trace["vector_status"] = "ok"
            trace["vector_candidates"] = len(vector_candidates)

        bm25_hits: list[Bm25Hit] = []
        if isinstance(bm25_result, Exception):
            trace["bm25_status"] = "error"
            trace["bm25_error"] = str(bm25_result)
        else:
            bm25_hits = bm25_result
            trace["bm25_status"] = "ok"
            trace["bm25_candidates"] = len(bm25_hits)

        fused = self._fuse_policy(vector_candidates, bm25_hits)
        trace["rrf_candidates"] = len(fused)
        trace["rrf_k"] = 60
        reranked, rerank_trace = await rerank_candidates(
            question,
            fused,
            primary=self.reranker,
            fallback=self.deepseek,
            top_n=rerank_top_n,
        )
        trace.update(rerank_trace)
        if rerank_trace.get("rerank_status") in {"ok", "fallback_ok"}:
            reranked, filtered_count, rescued_count = _filter_policy_reranked(
                reranked,
                allow_rescue=allow_low_score_rescue,
            )
            trace["low_score_filtered"] = filtered_count
            trace["low_score_rescued"] = rescued_count
        return reranked, trace

    async def _load_full_document_candidates(
        self,
        document_id: int,
    ) -> list[RetrievalCandidate] | None:
        """仅小文档按 chunk_index 全量载入；大文档返回 None 交给邻接扩展。"""

        document = await self.session.get(PolicyDocument, document_id)
        if document is None:
            return None
        chunks = list(
            await self.session.scalars(
                select(PolicyChunk)
                .where(PolicyChunk.document_id == document_id)
                .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
            )
        )
        if not chunks:
            return None
        total_tokens = sum(
            estimate_token_count(chunk.content or "") for chunk in chunks
        )
        if len(chunks) > FULL_DOC_MAX_CHUNKS or total_tokens > FULL_DOC_MAX_TOKENS:
            return None
        return [
            _candidate_from_policy_chunk(chunk, document) for chunk in chunks
        ]

    async def _load_anchor_neighbor_candidates(
        self,
        document_id: int,
        seeds: list[RetrievalCandidate],
    ) -> list[RetrievalCandidate] | None:
        """对精排命中条款做同文档 ±1 邻接扩展。

        种子按精排顺序优先入选，邻接条款用剩余名额补齐；先按该优先级裁剪
        Token 预算，最后才恢复 chunk_index 升序，避免截断文档后半段高分条款。
        """

        seed_chunk_ids = [
            candidate.chunk_id
            for candidate in seeds
            if candidate.chunk_id is not None
        ]
        if not seed_chunk_ids:
            return None
        document = await self.session.get(PolicyDocument, document_id)
        if document is None:
            return None
        seed_rows = (
            await self.session.execute(
                select(PolicyChunk.id, PolicyChunk.chunk_index).where(
                    PolicyChunk.document_id == document_id,
                    PolicyChunk.id.in_(seed_chunk_ids),
                )
            )
        ).all()
        seed_index_by_chunk_id: dict[int, int] = {
            chunk_id: chunk_index for chunk_id, chunk_index in seed_rows
        }
        if not seed_index_by_chunk_id:
            return None
        neighbor_indexes: set[int] = set()
        for index in seed_index_by_chunk_id.values():
            neighbor_indexes.update({index - 1, index, index + 1})
        # 不在这里按 chunk_index 截断：文档后半段的高分种子不能先被丢掉。
        chunks = list(
            await self.session.scalars(
                select(PolicyChunk)
                .where(
                    PolicyChunk.document_id == document_id,
                    PolicyChunk.chunk_index.in_(neighbor_indexes),
                )
                .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
            )
        )
        if not chunks:
            return None

        chunks_by_id: dict[int, PolicyChunk] = {chunk.id: chunk for chunk in chunks}
        chunks_by_index: dict[int, PolicyChunk] = {}
        for chunk in chunks:
            chunks_by_index.setdefault(chunk.chunk_index, chunk)

        prioritized: list[RetrievalCandidate] = []
        selected_chunk_ids: set[int] = set()

        def add_chunk(
            chunk: PolicyChunk | None,
            *,
            seed: RetrievalCandidate | None = None,
        ) -> None:
            if (
                chunk is None
                or chunk.id in selected_chunk_ids
                or len(prioritized) >= ANCHOR_MAX_CHUNKS
            ):
                return
            selected_chunk_ids.add(chunk.id)
            candidate = _candidate_from_policy_chunk(chunk, document)
            if seed is not None:
                candidate.rerank_score = seed.rerank_score
                candidate.rrf_score = seed.rrf_score
                candidate.vector_score = seed.vector_score
                candidate.bm25_score = seed.bm25_score
            prioritized.append(candidate)

        # 第一轮：按精排顺序保留全部命中的种子条款。
        for candidate in seeds:
            if candidate.chunk_id is not None:
                add_chunk(chunks_by_id.get(candidate.chunk_id), seed=candidate)

        # 第二轮：按精排顺序用剩余名额补入 ±1 邻接条款。
        for candidate in seeds:
            if len(prioritized) >= ANCHOR_MAX_CHUNKS:
                break
            if candidate.chunk_id is None:
                continue
            seed_index = seed_index_by_chunk_id.get(candidate.chunk_id)
            if seed_index is None:
                continue
            add_chunk(chunks_by_index.get(seed_index - 1))
            add_chunk(chunks_by_index.get(seed_index + 1))

        trimmed = trim_by_token_budget(prioritized, budget=ANCHOR_TOKEN_BUDGET)

        def order_key(candidate: RetrievalCandidate) -> tuple[int, int]:
            chunk_id = candidate.chunk_id or 0
            chunk = chunks_by_id.get(chunk_id)
            return (chunk.chunk_index if chunk is not None else 0, chunk_id)

        # 预算裁剪完成后恢复原文顺序，便于生成模型按条款顺序阅读。
        return sorted(trimmed, key=order_key)

    def _fuse_policy(
        self,
        vector_candidates: list[RetrievalCandidate],
        bm25_hits: list[Bm25Hit],
    ) -> list[RetrievalCandidate]:
        vector_keys = [candidate.key for candidate in vector_candidates]
        bm25_keys = [_policy_key(hit.entry) for hit in bm25_hits]
        fused_scores = reciprocal_rank_fusion([vector_keys, bm25_keys], k=60)

        candidates: dict[str, RetrievalCandidate] = {
            candidate.key: candidate for candidate in vector_candidates
        }
        for hit in bm25_hits:
            entry = hit.entry
            if not isinstance(entry, Bm25PolicyEntry):
                continue
            key = _policy_key(entry)
            candidate = candidates.get(key)
            if candidate is None:
                candidate = _candidate_from_bm25_policy(entry)
                candidates[key] = candidate
            candidate.bm25_score = hit.score

        for key, score in fused_scores.items():
            candidate = candidates.get(key)
            if candidate is not None:
                candidate.rrf_score = score
        ordered = sorted(
            candidates.values(),
            key=lambda candidate: (-candidate.rrf_score, candidate.key),
        )
        return ordered[:FUSION_TOP_K]

    async def _retrieve_notices(
        self,
        question: str,
        query_embedding: list[float] | None,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        notice_type: str | None = None,
        suppress_archive_fallback: bool = False,
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        candidates, trace = await self._retrieve_notices_pass(
            question,
            query_embedding,
            slots=slots,
            include_expired=include_expired,
            only_expired=False,
            notice_type=notice_type,
        )
        if suppress_archive_fallback:
            trace["archive_fallback_suppressed_by_policy"] = True
            trace["archive_fallback_triggered"] = False
            trace["archive_fallback_candidates"] = 0
            return candidates, trace
        if (
            not include_expired
            and _is_archive_fallback_eligible(
                question,
                slots,
                notice_type=notice_type,
            )
            and not _has_high_confidence_notice_hit(candidates, trace)
        ):
            required_rerank_score = ARCHIVE_FALLBACK_MIN_RERANK_SCORE
            if candidates and trace.get("rerank_status") in {"ok", "fallback_ok"}:
                active_top_score = max(
                    (
                        candidate.rerank_score
                        for candidate in candidates
                        if candidate.rerank_score is not None
                    ),
                    default=0.0,
                )
                required_rerank_score = max(
                    ARCHIVE_FALLBACK_MIN_RERANK_SCORE,
                    active_top_score + ARCHIVE_FALLBACK_OUTPERFORM_MARGIN,
                )
            archived_candidates, archive_trace = await self._retrieve_notices_pass(
                question,
                query_embedding,
                slots=slots,
                include_expired=True,
                only_expired=True,
                notice_type=notice_type,
                min_rerank_score_override=required_rerank_score,
            )
            if archive_trace.get("rerank_status") not in {"ok", "fallback_ok"}:
                # 无精排时按通知粒度筛选高向量或强 BM25 命中，避免误删首段补全切片。
                archived_candidates = _filter_degraded_archive_candidates(
                    archived_candidates
                )
            archived_candidates = archived_candidates[:ARCHIVE_FALLBACK_MAX_CANDIDATES]
            trace["archive_fallback_trace"] = archive_trace
            trace["archive_fallback_min_rerank_score"] = required_rerank_score
            trace["archive_fallback_triggered"] = bool(archived_candidates)
            trace["archive_fallback_candidates"] = len(archived_candidates)
            if archived_candidates:
                existing_keys = {candidate.key for candidate in candidates}
                merged = list(candidates)
                for candidate in archived_candidates:
                    if candidate.key not in existing_keys:
                        merged.append(candidate)
                        existing_keys.add(candidate.key)
                candidates = trim_by_token_budget(merged, budget=NOTICE_TOKEN_BUDGET)
                trace["final_candidates"] = len(candidates)
                trace["rerank_fallback"] = bool(
                    trace.get("rerank_fallback")
                    or archive_trace.get("rerank_fallback")
                )
        else:
            trace["archive_fallback_triggered"] = False
            trace["archive_fallback_candidates"] = 0
        return candidates, trace

    async def _retrieve_notices_pass(
        self,
        question: str,
        query_embedding: list[float] | None,
        *,
        slots: QuerySlots,
        include_expired: bool = False,
        only_expired: bool = False,
        notice_type: str | None = None,
        min_rerank_score_override: float | None = None,
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        trace: dict[str, Any] = {
            "vector_status": "skipped",
            "bm25_status": "skipped",
            "include_expired": include_expired,
            "only_expired": only_expired,
            "notice_type": notice_type,
            "intent": slots.intent,
        }
        vector_result, bm25_result = await _gather_scored_calls(
            self._vector_notice_candidates(
                query_embedding,
                limit=NOTICE_VECTOR_TOP_K,
                include_expired=include_expired,
                only_expired=only_expired,
                notice_type=notice_type,
            ),
            asyncio.to_thread(
                self.bm25.search_notices,
                question,
                top_k=NOTICE_BM25_TOP_K,
                include_expired=include_expired,
                only_expired=only_expired,
                notice_type=notice_type,
            ),
        )

        vector_candidates: list[RetrievalCandidate] = []
        if isinstance(vector_result, Exception):
            trace["vector_status"] = "error"
            trace["vector_error"] = str(vector_result)
        elif query_embedding is None:
            trace["vector_status"] = "unavailable"
        else:
            vector_candidates = vector_result
            trace["vector_status"] = "ok"
            trace["vector_candidates"] = len(vector_candidates)

        bm25_hits: list[Bm25Hit] = []
        if isinstance(bm25_result, Exception):
            trace["bm25_status"] = "error"
            trace["bm25_error"] = str(bm25_result)
        else:
            bm25_hits = bm25_result
            trace["bm25_status"] = "ok"
            trace["bm25_candidates"] = len(bm25_hits)

        vector_keys = [candidate.key for candidate in vector_candidates]
        bm25_keys = [_notice_key(hit.entry) for hit in bm25_hits]
        fused_scores = reciprocal_rank_fusion([vector_keys, bm25_keys], k=60)

        candidates: dict[str, RetrievalCandidate] = {
            candidate.key: candidate for candidate in vector_candidates
        }
        for hit in bm25_hits:
            entry = hit.entry
            if not isinstance(entry, Bm25NoticeEntry):
                continue
            key = _notice_key(entry)
            candidate = candidates.get(key)
            if candidate is None:
                candidate = _candidate_from_bm25_notice(entry)
                candidates[key] = candidate
            candidate.bm25_score = hit.score

        for key, score in fused_scores.items():
            candidate = candidates.get(key)
            if candidate is not None:
                candidate.rrf_score = score
        fused = sorted(
            candidates.values(),
            key=lambda candidate: (-candidate.rrf_score, candidate.key),
        )[:NOTICE_FUSION_TOP_K]
        trace["rrf_candidates"] = len(fused)

        reranked, rerank_trace = await rerank_candidates(
            question,
            fused,
            primary=self.reranker,
            fallback=self.deepseek,
            top_n=NOTICE_FUSION_TOP_K,
        )
        trace.update(rerank_trace)
        if rerank_trace.get("rerank_status") in {"ok", "fallback_ok"}:
            if min_rerank_score_override is not None:
                min_score = min_rerank_score_override
            else:
                min_score = (
                    NOTICE_RERANK_MIN_SCORE
                    if slots.intent in {"notice_query", "process_query"}
                    else NOTICE_POLICY_QUERY_MIN_SCORE
                )
            before_filter = len(reranked)
            reranked = [
                candidate
                for candidate in reranked
                if candidate.rerank_score is not None
                and candidate.rerank_score >= min_score
            ]
            trace["notice_min_score"] = min_score
            trace["low_score_filtered"] = before_filter - len(reranked)
        trace["mmr_embedding_hydrated"] = await self._hydrate_missing_embeddings(
            reranked
        )
        relevance = [
            candidate.rerank_score
            if candidate.rerank_score is not None
            else candidate.rrf_score
            for candidate in reranked
        ]
        deduplicated = select_mmr(reranked, relevance, lambda_=0.7)
        trace["mmr_candidates"] = len(deduplicated)
        completed, completion_trace = await self._complete_notice_chunk_context(
            deduplicated
        )
        trace.update(completion_trace)
        trimmed = trim_by_token_budget(completed, budget=NOTICE_TOKEN_BUDGET)
        await self._hydrate_notice_attachments(trimmed)
        trace["final_candidates"] = len(trimmed)
        return trimmed, trace

    async def _hydrate_notice_attachments(
        self,
        candidates: list[RetrievalCandidate],
    ) -> None:
        """为缺失附件元数据的通知候选（如 BM25 命中）批量补齐 attachment_links。"""

        if self.session is None or not candidates:
            return
        missing_ids = sorted(
            {
                candidate.notice_id
                for candidate in candidates
                if candidate.notice_id is not None and not candidate.attachment_links
            }
        )
        if not missing_ids:
            return
        rows = (
            await self.session.execute(
                select(NoticeSnapshot.id, NoticeSnapshot.attachment_links).where(
                    NoticeSnapshot.id.in_(missing_ids)
                )
            )
        ).all()
        attachments_by_id = {
            int(notice_id): list(links or []) for notice_id, links in rows
        }
        for candidate in candidates:
            if candidate.notice_id is not None and not candidate.attachment_links:
                candidate.attachment_links = list(
                    attachments_by_id.get(candidate.notice_id, [])
                )

    async def _complete_notice_chunk_context(
        self,
        candidates: list[RetrievalCandidate],
    ) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
        """补齐命中通知的首段切片，并整片带出小型校历。

        选课/考试总时间窗口通常只写在通知首段，校历第一学期安排也只落在
        chunk_index=0；如果只召回末尾“咨询电话”或第二学期切片，回答就会
        缺少年份与日期口径。
        """

        trace: dict[str, Any] = {
            "notice_first_chunk_added": 0,
            "notice_first_chunk_notice_ids": [],
            "calendar_expanded_notice_ids": [],
        }
        if not candidates:
            return candidates, trace

        source_type_by_notice: dict[int, str] = {}
        ordered_notice_ids: list[int] = []
        for candidate in candidates:
            notice_id = candidate.notice_id
            if notice_id is None or notice_id in source_type_by_notice:
                continue
            source_type_by_notice[notice_id] = candidate.source_type
            ordered_notice_ids.append(notice_id)
        if not ordered_notice_ids:
            return candidates, trace

        # 校历与时效通知优先补全，其余类型在预算有余时再补。
        priority_notice_ids = [
            notice_id
            for notice_id in ordered_notice_ids
            if source_type_by_notice[notice_id] in PRIORITY_NOTICE_SOURCE_TYPES
        ]
        selected_notice_ids = (
            priority_notice_ids
            + [
                notice_id
                for notice_id in ordered_notice_ids
                if notice_id not in priority_notice_ids
            ]
        )[:NOTICE_FIRST_CHUNK_COMPLETION_LIMIT]

        try:
            chunks = list(
                await self.session.scalars(
                    select(NoticeChunk)
                    .where(NoticeChunk.notice_id.in_(selected_notice_ids))
                    .order_by(
                        NoticeChunk.notice_id,
                        NoticeChunk.chunk_index,
                        NoticeChunk.id,
                    )
                )
            )
        except Exception as exc:
            logger.warning("通知首段切片补查失败，保留原召回顺序：%s", exc)
            trace["notice_first_chunk_error"] = str(exc)
            return candidates, trace

        chunks_by_notice: dict[int, list[NoticeChunk]] = {}
        for chunk in chunks:
            chunks_by_notice.setdefault(chunk.notice_id, []).append(chunk)

        candidates_by_notice: dict[int, list[RetrievalCandidate]] = {}
        existing_chunk_ids: set[int] = set()
        for candidate in candidates:
            if candidate.notice_id is None:
                continue
            candidates_by_notice.setdefault(candidate.notice_id, []).append(candidate)
            if candidate.notice_chunk_id is not None:
                existing_chunk_ids.add(candidate.notice_chunk_id)

        replacement_blocks: dict[int, list[RetrievalCandidate]] = {}
        for notice_id in selected_notice_ids:
            notice_chunks = chunks_by_notice.get(notice_id) or []
            existing = candidates_by_notice.get(notice_id) or []
            if not notice_chunks or not existing:
                continue
            existing_by_chunk_id = {
                candidate.notice_chunk_id: candidate
                for candidate in existing
                if candidate.notice_chunk_id is not None
            }
            template = existing[0]
            calendar_expand = (
                source_type_by_notice[notice_id] == "校历"
                and len(notice_chunks) <= CALENDAR_EXPAND_MAX_CHUNKS
            )
            if calendar_expand:
                # 小型校历整片按 chunk_index 输出，避免只保留第二学期。
                block: list[RetrievalCandidate] = []
                for chunk in notice_chunks:
                    known = existing_by_chunk_id.get(chunk.id)
                    if known is not None:
                        block.append(known)
                    else:
                        block.append(_candidate_from_notice_chunk_row(chunk, template))
                        trace["notice_first_chunk_added"] += 1
                # 保留库内已找不到的陈旧候选，避免静默丢证据。
                block.extend(
                    candidate
                    for candidate in existing
                    if candidate.notice_chunk_id
                    not in {chunk.id for chunk in notice_chunks}
                )
                replacement_blocks[notice_id] = block
                trace["calendar_expanded_notice_ids"].append(notice_id)
                continue

            first_chunk = next(
                (chunk for chunk in notice_chunks if chunk.chunk_index == 0),
                None,
            )
            if first_chunk is None or first_chunk.id in existing_chunk_ids:
                continue
            replacement_blocks[notice_id] = [
                _candidate_from_notice_chunk_row(first_chunk, template),
                *existing,
            ]
            trace["notice_first_chunk_notice_ids"].append(notice_id)
            trace["notice_first_chunk_added"] += 1

        if not replacement_blocks:
            return candidates, trace

        # 在通知首次出现的位置整体替换为该通知的有序切片块。
        merged: list[RetrievalCandidate] = []
        emitted_notice_ids: set[int] = set()
        for candidate in candidates:
            notice_id = candidate.notice_id
            if notice_id in replacement_blocks:
                if notice_id in emitted_notice_ids:
                    continue
                merged.extend(replacement_blocks[notice_id])
                emitted_notice_ids.add(notice_id)
            else:
                merged.append(candidate)

        deduplicated: list[RetrievalCandidate] = []
        seen_chunk_ids: set[int] = set()
        for candidate in merged:
            chunk_id = candidate.notice_chunk_id
            if chunk_id is not None:
                if chunk_id in seen_chunk_ids:
                    continue
                seen_chunk_ids.add(chunk_id)
            deduplicated.append(candidate)
        return deduplicated, trace

    async def _hydrate_missing_embeddings(
        self,
        candidates: list[RetrievalCandidate],
    ) -> int:
        """仅补查 BM25 独召回候选的向量，保证 MMR 与向量召回同口径。"""

        policy_ids = sorted(
            {
                candidate.chunk_id
                for candidate in candidates
                if candidate.embedding is None and candidate.chunk_id is not None
            }
        )
        notice_chunk_ids = sorted(
            {
                candidate.notice_chunk_id
                for candidate in candidates
                if candidate.embedding is None and candidate.notice_chunk_id is not None
            }
        )
        if not policy_ids and not notice_chunk_ids:
            return 0

        hydrated = 0
        try:
            if policy_ids:
                rows = (
                    await self.session.execute(
                        select(PolicyChunk.id, PolicyChunk.embedding).where(
                            PolicyChunk.id.in_(policy_ids)
                        )
                    )
                ).all()
                policy_vectors = {
                    chunk_id: _as_float_list(embedding)
                    for chunk_id, embedding in rows
                }
                for candidate in candidates:
                    if candidate.chunk_id in policy_vectors:
                        vector = policy_vectors[candidate.chunk_id]
                        if vector is not None:
                            candidate.embedding = vector
                            hydrated += 1

            if notice_chunk_ids:
                rows = (
                    await self.session.execute(
                        select(NoticeChunk.id, NoticeChunk.embedding).where(
                            NoticeChunk.id.in_(notice_chunk_ids)
                        )
                    )
                ).all()
                notice_vectors = {
                    chunk_id: _as_float_list(embedding)
                    for chunk_id, embedding in rows
                }
                for candidate in candidates:
                    if candidate.notice_chunk_id in notice_vectors:
                        vector = notice_vectors[candidate.notice_chunk_id]
                        if vector is not None:
                            candidate.embedding = vector
                            hydrated += 1
        except Exception as exc:
            logger.warning("MMR 候选向量补查失败，回退文本相似度：%s", exc)
            return hydrated
        return hydrated

    async def _vector_policy_candidates(
        self,
        query_embedding: list[float] | None,
        *,
        valid_doc_ids: set[int] | None,
        limit: int,
    ) -> list[RetrievalCandidate]:
        if query_embedding is None:
            return []
        if valid_doc_ids is not None and not valid_doc_ids:
            return []
        distance_expression = PolicyChunk.embedding.cosine_distance(query_embedding)
        statement = (
            select(
                PolicyChunk,
                PolicyDocument,
                distance_expression.label("distance"),
            )
            .join(PolicyDocument, PolicyChunk.document_id == PolicyDocument.id)
            .where(
                PolicyChunk.embedding.is_not(None),
                PolicyDocument.category.is_distinct_from(STUDENT_QA_EXCLUDED_CATEGORY),
            )
            .order_by(distance_expression)
            .limit(limit)
        )
        if valid_doc_ids is not None:
            statement = statement.where(PolicyChunk.document_id.in_(valid_doc_ids))
        rows = (await self.session.execute(statement)).all()
        candidates: list[RetrievalCandidate] = []
        for chunk, document, distance in rows:
            candidates.append(
                RetrievalCandidate(
                    key=f"policy:{chunk.id}",
                    source_type="正式政策",
                    content=chunk.content,
                    doc_title=document.title,
                    doc_number=document.doc_number,
                    clause_number=chunk.clause_number,
                    section_title=chunk.section_title,
                    status=document.status,
                    source_url=document.source_url,
                    doc_id=document.id,
                    chunk_id=chunk.id,
                    source_portal=document.source_portal,
                    embedding=_as_float_list(chunk.embedding),
                    vector_score=float(1.0 - distance) if distance is not None else None,
                )
            )
        return candidates

    async def _vector_notice_candidates(
        self,
        query_embedding: list[float] | None,
        *,
        limit: int,
        include_expired: bool = False,
        only_expired: bool = False,
        notice_type: str | None = None,
    ) -> list[RetrievalCandidate]:
        if query_embedding is None:
            return []
        distance_expression = NoticeChunk.embedding.cosine_distance(query_embedding)
        statement = (
            select(
                NoticeChunk,
                NoticeSnapshot,
                distance_expression.label("distance"),
            )
            .join(NoticeSnapshot, NoticeChunk.notice_id == NoticeSnapshot.id)
            .where(NoticeChunk.embedding.is_not(None))
            .order_by(distance_expression)
            .limit(limit)
        )
        if only_expired:
            statement = statement.where(
                NoticeSnapshot.is_expired.is_(True),
                NoticeSnapshot.keep_forever.is_(False),
            )
        elif not include_expired:
            statement = statement.where(
                or_(
                    NoticeSnapshot.is_expired.is_(False),
                    NoticeSnapshot.keep_forever.is_(True),
                )
            )
        if notice_type is not None:
            statement = statement.where(NoticeSnapshot.notice_type == notice_type)
        rows = (await self.session.execute(statement)).all()
        candidates: list[RetrievalCandidate] = []
        for chunk, notice, distance in rows:
            candidate = _candidate_from_notice_chunk(chunk, notice)
            if distance is not None:
                candidate.vector_score = float(1.0 - distance)
            candidates.append(candidate)
        return candidates


def _has_current_period_marker(text: str | None) -> bool:
    content = text or ""
    return any(marker in content for marker in ARCHIVE_FALLBACK_CURRENT_PERIOD_MARKERS)


def _is_archive_fallback_eligible(
    question: str,
    slots: QuerySlots,
    *,
    notice_type: str | None = None,
) -> bool:
    text = question or ""
    if notice_type == "calendar" or "校历" in text:
        return False
    if _has_current_period_marker(text):
        return False
    if slots.intent in {"notice_query", "process_query"}:
        return True
    return any(keyword in text for keyword in ARCHIVE_FALLBACK_KEYWORDS)


def _has_high_confidence_policy_hit(
    candidates: list[RetrievalCandidate],
    trace: dict[str, Any],
) -> bool:
    if not candidates:
        return False
    if trace.get("rerank_status") in {"ok", "fallback_ok"}:
        top_score = max(
            (
                candidate.rerank_score
                for candidate in candidates
                if candidate.rerank_score is not None
            ),
            default=0.0,
        )
        return top_score >= ARCHIVE_FALLBACK_POLICY_CONFIDENCE_THRESHOLD
    if trace.get("anchored"):
        return True
    return any(
        (
            candidate.vector_score is not None
            and candidate.vector_score >= ARCHIVE_FALLBACK_POLICY_MIN_VECTOR_SCORE
        )
        or (
            candidate.bm25_score is not None
            and candidate.bm25_score >= ARCHIVE_FALLBACK_MIN_BM25_SCORE
        )
        for candidate in candidates
    )


def _filter_degraded_archive_candidates(
    candidates: list[RetrievalCandidate],
) -> list[RetrievalCandidate]:
    def _meets_threshold(candidate: RetrievalCandidate) -> bool:
        return (
            candidate.vector_score is not None
            and candidate.vector_score >= ARCHIVE_FALLBACK_MIN_VECTOR_SCORE
        ) or (
            candidate.bm25_score is not None
            and candidate.bm25_score >= ARCHIVE_FALLBACK_MIN_BM25_SCORE
        )

    qualifying_notice_ids = {
        candidate.notice_id
        for candidate in candidates
        if candidate.notice_id is not None and _meets_threshold(candidate)
    }
    return [
        candidate
        for candidate in candidates
        if (
            candidate.notice_id in qualifying_notice_ids
            if candidate.notice_id is not None
            else _meets_threshold(candidate)
        )
    ]


def _has_high_confidence_notice_hit(
    candidates: list[RetrievalCandidate],
    trace: dict[str, Any],
) -> bool:
    if not candidates:
        return False
    if trace.get("rerank_status") in {"ok", "fallback_ok"}:
        top_score = max(
            (candidate.rerank_score for candidate in candidates if candidate.rerank_score is not None),
            default=0.0,
        )
        return top_score >= ARCHIVE_FALLBACK_ACTIVE_CONFIDENCE_THRESHOLD
    return True


def _relevance_scores(candidates: list[RetrievalCandidate]) -> list[float]:
    return [
        candidate.rerank_score
        if candidate.rerank_score is not None
        else candidate.rrf_score
        for candidate in candidates
    ]


def _filter_policy_reranked(
    reranked: list[RetrievalCandidate],
    *,
    allow_rescue: bool = True,
) -> tuple[list[RetrievalCandidate], int, int]:
    """先按硬阈值筛出高置信命中，仅在最高分达到置信门槛且候选过少时保底补回长条款。"""

    passed = [
        candidate
        for candidate in reranked
        if candidate.rerank_score is not None
        and candidate.rerank_score >= POLICY_RERANK_MIN_SCORE
    ]
    # 无任何候选跨过硬阈值时严禁放水，守住库外不可回答题拒答准确率。
    if not passed:
        return [], len(reranked), 0
    top_score = passed[0].rerank_score or 0.0
    if (
        not allow_rescue
        or len(passed) >= POLICY_RERANK_RESCUE_TARGET
        or top_score < POLICY_RERANK_RESCUE_MIN_TOP_SCORE
    ):
        return passed, len(reranked) - len(passed), 0

    matched_doc_ids = {
        candidate.doc_id for candidate in passed if candidate.doc_id is not None
    }
    cross_soft_threshold = max(
        POLICY_RERANK_SOFT_MIN_SCORE,
        min(
            POLICY_RERANK_SOFT_MAX_SCORE,
            top_score * POLICY_RERANK_RELATIVE_RATIO,
        ),
    )
    selected = list(passed)
    selected_keys = {candidate.key for candidate in selected}
    for candidate in reranked:
        if len(selected) >= POLICY_RERANK_RESCUE_TARGET:
            break
        if candidate.key in selected_keys or candidate.rerank_score is None:
            continue
        same_doc_hit = (
            candidate.doc_id is not None
            and candidate.doc_id in matched_doc_ids
            and candidate.rerank_score >= POLICY_RERANK_SAME_DOC_MIN_SCORE
        )
        cross_doc_soft_hit = candidate.rerank_score >= cross_soft_threshold
        if same_doc_hit or cross_doc_soft_hit:
            selected.append(candidate)
            selected_keys.add(candidate.key)

    return selected, len(reranked) - len(selected), len(selected) - len(passed)


def _append_with_budget(
    primary: list[RetrievalCandidate],
    extra: list[RetrievalCandidate],
    *,
    budget: int,
) -> list[RetrievalCandidate]:
    """按剩余预算追加跨文档证据，保持主证据顺序不变。"""

    if not extra or budget <= 0:
        return primary
    selected = list(primary)
    existing = {candidate.key for candidate in selected}
    remaining = budget
    for candidate in extra:
        if candidate.key in existing:
            continue
        cost = estimate_token_count(candidate.content)
        if cost > remaining:
            continue
        selected.append(candidate)
        existing.add(candidate.key)
        remaining -= cost
    return selected


async def _gather_scored_calls(
    vector_task: Any,
    bm25_task: Any,
) -> tuple[Any, Any]:
    return await asyncio.gather(vector_task, bm25_task, return_exceptions=True)


async def rerank_candidates(
    query: str,
    candidates: list[RetrievalCandidate],
    *,
    primary: Any,
    fallback: Any,
    top_n: int,
) -> tuple[list[RetrievalCandidate], dict[str, Any]]:
    """优先 BGE；失败后降级 DeepSeek，仍失败则保留 RRF 顺序。"""

    trace: dict[str, Any] = {
        "rerank_fallback": False,
        "rerank_provider": None,
    }
    if not candidates:
        trace["rerank_status"] = "empty"
        return [], trace

    documents = [_rerank_document_text(candidate) for candidate in candidates]
    primary_available = bool(primary and getattr(primary, "is_configured", False))
    if primary_available:
        try:
            outcome: RerankOutcome = await primary.rerank(
                query,
                documents,
                top_n=top_n,
            )
            trace["rerank_status"] = "ok"
            trace["rerank_provider"] = outcome.metadata.provider
            trace["rerank_metadata"] = outcome.metadata.model_dump()
            return _apply_rerank(candidates, outcome, top_n), trace
        except Exception as exc:
            logger.warning("bge-reranker-v2-m3 不可用，降级为 DeepSeek 重排：%s", exc)
            trace["primary_error"] = str(exc)
            trace["rerank_fallback"] = True
    else:
        trace["rerank_status"] = "primary_not_configured"
        trace["rerank_fallback"] = True

    fallback_available = bool(fallback and getattr(fallback, "is_configured", False))
    if fallback_available:
        try:
            outcome = await fallback.rerank_documents(
                query,
                documents,
                top_n=top_n,
                fallback_used=True,
            )
            trace["rerank_status"] = "fallback_ok"
            trace["rerank_provider"] = outcome.metadata.provider
            trace["rerank_metadata"] = outcome.metadata.model_dump()
            return _apply_rerank(candidates, outcome, top_n), trace
        except Exception as exc:
            logger.warning("DeepSeek 列表式重排也失败，保留 RRF 排序：%s", exc)
            trace["fallback_error"] = str(exc)

    trace["rerank_status"] = "degraded_rrf_order"
    trace["rerank_fallback"] = True
    ordered = sorted(
        candidates,
        key=lambda candidate: (-candidate.rrf_score, candidate.key),
    )[:top_n]
    return ordered, trace


def _rerank_document_text(candidate: RetrievalCandidate) -> str:
    """补齐标题、章节与条款号，避免短条款脱离上下文被重排模型低估。"""

    return "\n".join(
        part
        for part in (
            candidate.doc_title,
            candidate.section_title,
            candidate.clause_number,
            candidate.content,
        )
        if part
    )


def _apply_rerank(
    candidates: list[RetrievalCandidate],
    outcome: RerankOutcome,
    top_n: int,
) -> list[RetrievalCandidate]:
    for item in outcome.items:
        if 0 <= item.index < len(candidates):
            candidates[item.index].rerank_score = item.score
    ordered = sorted(
        candidates,
        key=lambda candidate: (
            candidate.rerank_score is None,
            -(candidate.rerank_score or 0.0),
            -candidate.rrf_score,
            candidate.key,
        ),
    )
    return ordered[:top_n]


def _candidate_from_policy_chunk(
    chunk: PolicyChunk,
    document: PolicyDocument,
) -> RetrievalCandidate:
    return RetrievalCandidate(
        key=f"policy:{chunk.id}",
        source_type="正式政策",
        content=chunk.content,
        doc_title=document.title,
        doc_number=document.doc_number,
        clause_number=chunk.clause_number,
        section_title=chunk.section_title,
        status=document.status,
        source_url=document.source_url,
        doc_id=document.id,
        chunk_id=chunk.id,
        source_portal=document.source_portal,
    )


def _candidate_from_bm25_policy(entry: Bm25PolicyEntry) -> RetrievalCandidate:
    return RetrievalCandidate(
        key=_policy_key(entry),
        source_type="正式政策",
        content=entry.content,
        doc_title=entry.title,
        doc_number=entry.doc_number,
        clause_number=entry.clause_number,
        section_title=entry.section_title,
        status=entry.status,
        source_url=entry.source_url,
        doc_id=entry.document_id,
        chunk_id=entry.chunk_id,
        source_portal=entry.source_portal,
    )


def _candidate_from_bm25_notice(entry: Bm25NoticeEntry) -> RetrievalCandidate:
    effective_expired = bool(entry.is_expired and not entry.keep_forever)
    return RetrievalCandidate(
        key=_notice_key(entry),
        source_type=NOTICE_SOURCE_TYPES.get(entry.notice_type, "时效通知"),
        content=entry.content or entry.title,
        doc_title=entry.title,
        section_title=entry.section_title,
        status="expired" if effective_expired else "active",
        source_url=entry.source_url,
        fetched_at=entry.fetched_at,
        publish_date=entry.publish_date,
        is_expired=effective_expired,
        notice_id=entry.notice_id,
        notice_chunk_id=entry.chunk_id,
        source_portal=entry.source_portal,
    )


def _candidate_from_notice_chunk(
    chunk: NoticeChunk,
    notice: NoticeSnapshot,
) -> RetrievalCandidate:
    effective_expired = bool(notice.is_expired and not notice.keep_forever)
    return RetrievalCandidate(
        key=f"notice_chunk:{chunk.id}",
        source_type=NOTICE_SOURCE_TYPES.get(notice.notice_type, "时效通知"),
        content=(chunk.content or notice.title).strip(),
        doc_title=notice.title,
        section_title=chunk.section_title,
        status="expired" if effective_expired else "active",
        source_url=notice.source_url,
        fetched_at=notice.fetched_at.isoformat() if notice.fetched_at else None,
        publish_date=notice.publish_date.isoformat() if notice.publish_date else None,
        is_expired=effective_expired,
        notice_id=notice.id,
        notice_chunk_id=chunk.id,
        source_portal=notice.source_portal,
        embedding=_as_float_list(chunk.embedding),
        attachment_links=list(notice.attachment_links or []),
    )


def _candidate_from_notice_chunk_row(
    chunk: NoticeChunk,
    template: RetrievalCandidate,
) -> RetrievalCandidate:
    """用同一通知已召回候选的元数据，构造补全的首段/校历切片。"""

    return RetrievalCandidate(
        key=f"notice_chunk:{chunk.id}",
        source_type=template.source_type,
        content=(chunk.content or template.doc_title).strip(),
        doc_title=template.doc_title,
        section_title=chunk.section_title,
        status=template.status,
        source_url=template.source_url,
        fetched_at=template.fetched_at,
        publish_date=template.publish_date,
        is_expired=template.is_expired,
        notice_id=chunk.notice_id,
        notice_chunk_id=chunk.id,
        source_portal=template.source_portal,
        attachment_links=list(template.attachment_links),
    )


def _policy_key(entry: Bm25PolicyEntry) -> str:
    return f"policy:{entry.chunk_id}"


def _notice_key(entry: Bm25NoticeEntry) -> str:
    return f"notice_chunk:{entry.chunk_id}"


def _as_float_list(value: Any) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    if isinstance(value, list):
        return [float(item) for item in value]
    if hasattr(value, "tolist"):
        converted = value.tolist()
        if isinstance(converted, list):
            return [float(item) for item in converted]
    return None
