"""G3 六个正交工具的实现与严格参数校验注册表。"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import STUDENT_QA_EXCLUDED_CATEGORY, PolicyChunk, PolicyDocument
from app.services.agent.schemas import (
    AskClarificationArgs,
    ComparePolicyVersionsArgs,
    GetPolicyClausesArgs,
    GetProcessChecklistArgs,
    SearchNoticesArgs,
    SearchOfficialWebArgs,
    SearchPolicyArgs,
    ToolArgs,
)
from app.services.agent.state import (
    EVIDENCE_PRIORITY_BROAD,
    EVIDENCE_PRIORITY_EXACT,
    EVIDENCE_PRIORITY_SUPPLEMENT,
    EVIDENCE_PRIORITY_WEB,
    SEARCH_POLICY_MAX_ITEMS_PER_CALL,
    SEARCH_POLICY_MAX_TOKENS_PER_CALL,
    AgentState,
    ClarificationRequest,
    EvidenceAddReport,
    _evidence_key,
)
from app.services.ingestion.metadata_extractor import normalize_doc_number
from app.services.ingestion.process_defaults import normalize_checklist_fields
from app.services.policy_diff import (
    PolicyDiffArgumentError,
    PolicyDiffError,
    compare_policy_ids,
    document_summary,
    resolve_version_pair,
)
from app.services.qa.process_matcher import (
    _checklist_matches_student_type,
    match_process_checklists,
)
from app.services.retrieval.hybrid_retriever import (
    ARCHIVE_FALLBACK_MIN_RERANK_SCORE,
    ARCHIVE_FALLBACK_POLICY_CONFIDENCE_THRESHOLD,
    HybridRetriever,
    _has_current_period_marker,
)
from app.services.retrieval.official_web_search import (
    official_web_search_available,
    search_official_web,
)
from app.services.retrieval.slot_extractor import (
    extract_slots,
    has_historical_notice_intent,
)
from app.services.retrieval.types import (
    Evidence,
    VersionContext,
    retrieval_failure_detail,
    retrieval_trace_failed,
)


class ToolValidationError(ValueError):
    """工具名称未知或参数不符合 Schema。"""


class ToolExecutionError(RuntimeError):
    """工具执行过程中的业务错误。"""


@dataclass(slots=True)
class ToolContext:
    db: AsyncSession
    retriever: Any
    version_resolver: Any
    disable_version_filter: bool = False
    disable_notices: bool = False
    disable_web_search: bool = False


ToolStatus = Literal["ok", "empty", "error", "skipped"]


@dataclass(slots=True)
class ToolResult:
    tool_name: str
    ok: bool
    summary: str
    status: ToolStatus = "ok"
    data: dict[str, Any] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)
    priority_evidence: list[Evidence] = field(default_factory=list)
    version_context: VersionContext | None = None
    process_context: dict[str, Any] | None = None
    error: str | None = None


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[ToolArgs]
    handler: Any
    availability: Callable[[Any | None], bool] | None = None


class ToolRegistry:
    """工具注册、Schema 生成、严格校验与统一执行入口。"""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具重复注册：{spec.name}")
        self._tools[spec.name] = spec

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def is_available(self, name: str, context: Any | None = None) -> bool:
        spec = self._tools.get(name)
        if spec is None:
            return False
        return spec.availability is None or spec.availability(context)

    def prompt_payload(
        self,
        *,
        exclude: set[str] | None = None,
        context: Any | None = None,
    ) -> list[dict[str, Any]]:
        excluded = exclude or set()
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.args_model.model_json_schema(),
            }
            for name, spec in self._tools.items()
            if name not in excluded and self.is_available(name, context)
        ]

    async def execute(
        self,
        name: str,
        raw_args: dict[str, Any],
        *,
        state: AgentState,
        context: ToolContext,
    ) -> ToolResult:
        spec = self._tools.get(name)
        if spec is None:
            raise ToolValidationError(f"未知工具：{name or '空'}")
        if name == "ask_clarification" and state.clarification_asked:
            raise ToolExecutionError("本轮已追问过，禁止重复追问，应直接给出条件式回答")
        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as exc:
            raise ToolValidationError(_format_validation_error(exc)) from exc

        result: ToolResult = await spec.handler(args, state=state, context=context)
        add_report = self._ingest_result_evidence(result, state=state)
        if result.version_context is not None:
            state.version_context = result.version_context
        if result.process_context is not None:
            state.add_process_context(result.process_context)
        observation: dict[str, Any] = {
            "tool_name": result.tool_name,
            "ok": result.ok,
            "status": result.status,
            "summary": result.summary,
            "evidence_count": len(result.evidence),
            "added_evidence_count": add_report.added_count,
            "already_in_pool_count": add_report.already_in_pool_count,
            "replaced_evidence_count": add_report.replaced_count,
            "dropped_evidence_count": add_report.dropped_count,
            "evidence_truncated": add_report.truncated,
            "truncation_reason": add_report.truncation_reason,
            "evidence_pool_count": len(state.evidence_pool),
            "evidence_pool_full": state.is_evidence_pool_full,
            "data": _compact_tool_data(result.data),
        }
        if result.error:
            observation["error"] = result.error
        state.add_observation(observation)
        return result

    def _ingest_result_evidence(
        self,
        result: ToolResult,
        *,
        state: AgentState,
    ) -> EvidenceAddReport:
        if not result.evidence:
            return EvidenceAddReport()
        if result.tool_name == "search_policy":
            anchor_ids = (
                set(result.version_context.anchor_doc_ids)
                if result.version_context and result.version_context.anchor_doc_ids
                else None
            )
            return state.add_evidence_with_report(
                result.evidence,
                priority=EVIDENCE_PRIORITY_BROAD,
                source_tool="search_policy",
                exact_read=False,
                allow_eviction=False,
                max_items=SEARCH_POLICY_MAX_ITEMS_PER_CALL,
                max_tokens=SEARCH_POLICY_MAX_TOKENS_PER_CALL,
                anchor_doc_ids=anchor_ids,
            )
        if result.tool_name == "get_policy_clauses":
            priority_items = result.priority_evidence or result.evidence
            priority_keys = {_evidence_key(item) for item in priority_items}
            context_items = [
                item for item in result.evidence if _evidence_key(item) not in priority_keys
            ]
            requested_report = state.add_evidence_with_report(
                priority_items,
                priority=EVIDENCE_PRIORITY_EXACT,
                source_tool="get_policy_clauses",
                exact_read=True,
                allow_eviction=True,
            )
            if not context_items:
                return requested_report
            context_report = state.add_evidence_with_report(
                context_items,
                priority=EVIDENCE_PRIORITY_SUPPLEMENT,
                source_tool="get_policy_clauses",
                exact_read=True,
                allow_eviction=True,
            )
            return EvidenceAddReport(
                added_count=requested_report.added_count + context_report.added_count,
                already_in_pool_count=(
                    requested_report.already_in_pool_count
                    + context_report.already_in_pool_count
                ),
                replaced_count=requested_report.replaced_count + context_report.replaced_count,
                dropped_count=requested_report.dropped_count + context_report.dropped_count,
                truncation_reason=(
                    requested_report.truncation_reason or context_report.truncation_reason
                ),
            )
        if result.tool_name == "compare_policy_versions":
            return state.add_evidence_with_report(
                result.evidence,
                priority=EVIDENCE_PRIORITY_EXACT,
                source_tool="compare_policy_versions",
                exact_read=False,
                allow_eviction=True,
            )
        if result.tool_name == "search_notices_and_calendar":
            has_any_notice = any(item.notice_id is not None for item in state.evidence_pool)
            if not has_any_notice:
                high_conf_notices = [
                    item
                    for item in result.evidence
                    if (
                        item.rerank_score
                        if item.rerank_score is not None
                        else item.score
                    )
                    >= ARCHIVE_FALLBACK_MIN_RERANK_SCORE
                ][:3]
                if high_conf_notices:
                    high_keys = {_evidence_key(item) for item in high_conf_notices}
                    rest = [
                        item
                        for item in result.evidence
                        if _evidence_key(item) not in high_keys
                    ]
                    high_report = state.add_evidence_with_report(
                        high_conf_notices,
                        priority=EVIDENCE_PRIORITY_SUPPLEMENT,
                        source_tool="search_notices_and_calendar",
                        exact_read=False,
                        allow_eviction=True,
                        allow_cross_channel_eviction=True,
                    )
                    if not rest:
                        return high_report
                    rest_report = state.add_evidence_with_report(
                        rest,
                        priority=EVIDENCE_PRIORITY_SUPPLEMENT,
                        source_tool="search_notices_and_calendar",
                        exact_read=False,
                        allow_eviction=True,
                        allow_cross_channel_eviction=False,
                    )
                    return EvidenceAddReport(
                        added_count=high_report.added_count + rest_report.added_count,
                        already_in_pool_count=(
                            high_report.already_in_pool_count
                            + rest_report.already_in_pool_count
                        ),
                        replaced_count=(
                            high_report.replaced_count + rest_report.replaced_count
                        ),
                        dropped_count=high_report.dropped_count + rest_report.dropped_count,
                        truncation_reason=(
                            high_report.truncation_reason or rest_report.truncation_reason
                        ),
                    )
            return state.add_evidence_with_report(
                result.evidence,
                priority=EVIDENCE_PRIORITY_SUPPLEMENT,
                source_tool="search_notices_and_calendar",
                exact_read=False,
                allow_eviction=True,
            )
        if result.tool_name == "search_official_web":
            # 官网兜底通道命中时必须允许置换低优先级本地证据，确保命中页面能入池获得编号。
            return state.add_evidence_with_report(
                result.evidence,
                priority=EVIDENCE_PRIORITY_WEB,
                source_tool="search_official_web",
                exact_read=False,
                allow_eviction=True,
            )
        return state.add_evidence_with_report(
            result.evidence,
            priority=EVIDENCE_PRIORITY_SUPPLEMENT,
            source_tool=result.tool_name,
            allow_eviction=False,
        )


def build_default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="search_policy",
            description="在现行有效政策中做版本感知混合检索；需要历史版本时设置 include_repealed=true。",
            args_model=SearchPolicyArgs,
            handler=_search_policy,
        )
    )
    registry.register(
        ToolSpec(
            name="get_policy_clauses",
            description="按文档 ID 或文号与条款号精确读取条款，并返回相邻上下文。",
            args_model=GetPolicyClausesArgs,
            handler=_get_policy_clauses,
        )
    )
    registry.register(
        ToolSpec(
            name="compare_policy_versions",
            description="解析政策废止/修订链并输出条款级差异。",
            args_model=ComparePolicyVersionsArgs,
            handler=_compare_policy_versions,
        )
    )
    registry.register(
        ToolSpec(
            name="search_notices_and_calendar",
            description=(
                "检索本地时效通知与校历，返回抓取时间和附件链接。"
                "首次调用除用户明确询问往年/去年/前年/往期或更早学年外，必须先传 only_active=true；"
                "仅当 only_active=true 返回空或结果未回应核心问题时，后续步骤才可传 only_active=false 检索往期归档通知。"
            ),
            args_model=SearchNoticesArgs,
            handler=_search_notices_and_calendar,
        )
    )
    registry.register(
        ToolSpec(
            name="search_official_web",
            description=(
                "仅当本地政策与通知（含往期）均未命中时，检索学校官网公开页面"
                "（限 www/jwc/xsgl/open.zufe.edu.cn）；每轮最多调用 1 次，"
                "返回空后应立即结束规划。"
            ),
            args_model=SearchOfficialWebArgs,
            handler=_search_official_web,
            availability=official_web_search_available,
        )
    )
    registry.register(
        ToolSpec(
            name="get_process_checklist",
            description="查询结构化办事流程清单；缺失字段固定显示未在公开材料中找到。",
            args_model=GetProcessChecklistArgs,
            handler=_get_process_checklist,
        )
    )
    registry.register(
        ToolSpec(
            name="ask_clarification",
            description="仅在关键槽位缺失且影响适用版本时追问一次；已追问过则不得再次调用。",
            args_model=AskClarificationArgs,
            handler=_ask_clarification,
        )
    )
    return registry


async def _search_policy(
    args: SearchPolicyArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    slots = extract_slots(
        args.query,
        grade_hint=args.grade or state.slots.grade,
        student_type_hint=args.student_type or state.slots.student_type,
    )
    if args.include_repealed:
        slots.intent = "version_check"
        # Planner 改写 query 时可能丢失“2025版/2020版”字样与主题词，沿用初始
        # 解析结果，避免版本问题退化成完整修订链或无主题全库检索。
        if slots.time_ref is None:
            slots.time_ref = state.slots.time_ref
        if slots.policy_topic is None:
            slots.policy_topic = state.slots.policy_topic
    if context.disable_version_filter:
        version_context = VersionContext()
    else:
        version_context = await context.version_resolver.resolve(
            context.db,
            slots,
            question=args.query,
        )
    if (
        not args.include_repealed
        and args.doc_id is not None
        and await _is_anchorable_document(
            context.db,
            args.doc_id,
            version_context,
            disable_version_filter=context.disable_version_filter,
        )
    ):
        # Planner 从政策目录锁定文件后，直接复用单文档锚定与综述整篇补全。
        version_context.anchor_doc_ids = [args.doc_id]
    if (
        not args.include_repealed
        and state.version_context is not None
        and state.version_context.anchor_doc_ids
        and not version_context.anchor_doc_ids
    ):
        # Planner 改写 query 后可能丢失书名号/文号，沿用初始解析的文档锚定；
        # 但必须服从本轮有效文档集合，避免跨身份/年级沿用失效锚点。
        if context.disable_version_filter:
            version_context.anchor_doc_ids = list(state.version_context.anchor_doc_ids)
        else:
            version_context.anchor_doc_ids = [
                doc_id
                for doc_id in state.version_context.anchor_doc_ids
                if doc_id in version_context.valid_doc_ids
            ]
    bundle = await context.retriever.retrieve_policy_only(
        args.query,
        slots,
        version_context,
        top_k=args.top_k,
        original_question=state.question,
    )
    if retrieval_trace_failed(bundle.trace):
        detail = retrieval_failure_detail(bundle.trace)
        return ToolResult(
            tool_name="search_policy",
            ok=False,
            status="error",
            summary=f"检索异常：{detail}",
            error=detail,
            data={
                "query": args.query,
                "error": detail,
                "warnings": version_context.warnings,
                "matched_documents": [
                    document.to_dict() for document in version_context.matched_documents
                ],
                "trace": bundle.trace,
            },
            evidence=[],
            version_context=version_context,
        )
    evidence = bundle.policy_evidence
    if evidence:
        summary = f"检索到 {len(evidence)} 条候选政策条款"
        if version_context.version_conflict:
            summary += "，检测到多版本冲突"
        status: ToolStatus = "ok"
    else:
        summary = "未找到相关政策条款"
        status = "empty"
    return ToolResult(
        tool_name="search_policy",
        ok=True,
        status=status,
        summary=summary,
        data={
            "query": args.query,
            "evidence": _evidence_summaries(evidence),
            "version_conflict": version_context.version_conflict,
            "warnings": version_context.warnings,
            "matched_documents": [
                document.to_dict() for document in version_context.matched_documents
            ],
            "trace": bundle.trace,
        },
        evidence=evidence,
        version_context=version_context,
    )


async def _get_policy_clauses(
    args: GetPolicyClausesArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    document = await _resolve_document(
        context.db,
        doc_id=args.doc_id,
        doc_number=args.doc_number,
    )
    if document is None or document.category == STUDENT_QA_EXCLUDED_CATEGORY:
        return ToolResult(
            tool_name="get_policy_clauses",
            ok=True,
            status="empty",
            summary="未找到指定政策文档",
            data={"doc_id": args.doc_id, "doc_number": args.doc_number},
        )

    chunks = list(
        await context.db.scalars(
            select(PolicyChunk)
            .where(PolicyChunk.document_id == document.id)
            .order_by(PolicyChunk.chunk_index, PolicyChunk.id)
        )
    )
    matched_positions = _match_clause_selectors(chunks, args.clause_numbers)
    if not matched_positions:
        return ToolResult(
            tool_name="get_policy_clauses",
            ok=True,
            status="empty",
            summary=f"《{document.title}》中未找到指定条款",
            data={
                "document": document_summary(document),
                "clause_numbers": args.clause_numbers,
            },
        )

    context_positions = sorted(
        {
            position
            for matched in matched_positions
            for position in range(
                max(0, matched - args.context_window),
                min(len(chunks), matched + args.context_window + 1),
            )
        }
    )
    evidence_by_pos = {
        position: _chunk_to_evidence(chunks[position], document)
        for position in context_positions
    }
    evidence = [evidence_by_pos[position] for position in context_positions]
    requested_evidence = [evidence_by_pos[position] for position in matched_positions]
    return ToolResult(
        tool_name="get_policy_clauses",
        ok=True,
        summary=f"读取《{document.title}》{len(matched_positions)} 条目标条款及上下文",
        data={
            "document": document_summary(document),
            "requested_clause_numbers": args.clause_numbers,
            "requested": _evidence_summaries(requested_evidence),
            "context": _evidence_summaries(evidence),
        },
        evidence=evidence,
        priority_evidence=requested_evidence,
        version_context=state.version_context,
    )


async def _compare_policy_versions(
    args: ComparePolicyVersionsArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    try:
        old_document, new_document, relations = await resolve_version_pair(
            context.db,
            topic_or_doc_number=args.topic_or_doc_number,
            old_doc_id=args.old_doc_id,
            new_doc_id=args.new_doc_id,
        )
        if STUDENT_QA_EXCLUDED_CATEGORY in {old_document.category, new_document.category}:
            raise PolicyDiffError("未找到可用于学生问答的政策版本")
        old_document, new_document, relations, diff = await compare_policy_ids(
            context.db,
            old_doc_id=old_document.id,
            new_doc_id=new_document.id,
        )
    except PolicyDiffArgumentError as exc:
        raise ToolValidationError(str(exc)) from exc
    except PolicyDiffError as exc:
        return ToolResult(
            tool_name="compare_policy_versions",
            ok=True,
            status="empty",
            summary=str(exc),
            data={"topic_or_doc_number": args.topic_or_doc_number},
        )

    evidence = _diff_evidence(old_document, new_document, diff)
    changed_count = len(diff["added"]) + len(diff["removed"]) + len(diff["changed"])
    summary = (
        f"对比《{old_document.title}》与《{new_document.title}》，"
        f"发现 {changed_count} 处条款差异"
    )
    return ToolResult(
        tool_name="compare_policy_versions",
        ok=True,
        summary=summary,
        data={
            "old_document": document_summary(old_document),
            "new_document": document_summary(new_document),
            "relations": [
                {
                    "relation_type": relation.relation_type,
                    "evidence_clause": relation.evidence_clause,
                }
                for relation in relations
            ],
            "diff": {
                "added": diff["added"][:12],
                "removed": diff["removed"][:12],
                "changed": diff["changed"][:12],
                "unchanged_count": diff["unchanged_count"],
            },
        },
        evidence=evidence,
        version_context=state.version_context,
    )


async def _search_notices_and_calendar(
    args: SearchNoticesArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    slots = extract_slots(
        args.query,
        grade_hint=state.slots.grade,
        student_type_hint=state.slots.student_type,
    )
    slots.intent = "notice_query"
    has_prior_notice_search = any(
        obs.get("tool_name") == "search_notices_and_calendar" and obs.get("ok")
        for obs in state.observations
    )
    explicit_historical = bool(
        state.slots.include_historical_notices
        or has_historical_notice_intent(state.question)
        or has_historical_notice_intent(args.query)
    )
    only_active_enforced = False
    effective_only_active = args.only_active
    if not args.only_active and not explicit_historical and not has_prior_notice_search:
        # 防止 Planner 首轮直接拉取往期归档通知，优先走活跃通道及受控归档兜底。
        effective_only_active = True
        only_active_enforced = True
    if effective_only_active and isinstance(context.retriever, HybridRetriever):
        has_high_policy_evidence = any(
            item.source_type == "正式政策"
            and (item.score or 0.0) >= ARCHIVE_FALLBACK_POLICY_CONFIDENCE_THRESHOLD
            for item in state.evidence_pool
        )
        suppress_archive_fallback = has_high_policy_evidence or _has_current_period_marker(
            state.question
        )
        bundle = await context.retriever.retrieve_notices_only(
            args.query,
            slots=slots,
            include_expired=False,
            notice_type=args.notice_type,
            top_k=args.top_k,
            suppress_archive_fallback=suppress_archive_fallback,
        )
    else:
        bundle = await context.retriever.retrieve_notices_only(
            args.query,
            slots=slots,
            include_expired=not effective_only_active,
            notice_type=args.notice_type,
            top_k=args.top_k,
        )
    extra_data = (
        {"only_active_enforced_first_pass": True}
        if only_active_enforced
        else {}
    )
    if bundle.trace.get("status") == "disabled_by_ablation":
        return ToolResult(
            tool_name="search_notices_and_calendar",
            ok=True,
            status="skipped",
            summary="未启用通知检索",
            data={
                "query": args.query,
                "notice_type": args.notice_type,
                "only_active": effective_only_active,
                "items": [],
                "trace": bundle.trace,
                **extra_data,
            },
        )
    if retrieval_trace_failed(bundle.trace):
        detail = retrieval_failure_detail(bundle.trace)
        return ToolResult(
            tool_name="search_notices_and_calendar",
            ok=False,
            status="error",
            summary=f"检索异常：{detail}",
            error=detail,
            data={
                "query": args.query,
                "notice_type": args.notice_type,
                "only_active": effective_only_active,
                "error": detail,
                "items": [],
                "trace": bundle.trace,
                **extra_data,
            },
        )
    evidence = _deduplicate_notice_evidence(bundle.notice_evidence)[: args.top_k]

    notice_ids = [item.notice_id for item in evidence if item.notice_id is not None]
    attachments: dict[int, list[Any]] = {}
    if notice_ids:
        notices = list(
            await context.db.scalars(
                select(NoticeSnapshot).where(NoticeSnapshot.id.in_(notice_ids))
            )
        )
        attachments = {notice.id: list(notice.attachment_links or []) for notice in notices}

    data_items = []
    for item in evidence:
        item_attachments = list(attachments.get(item.notice_id or 0, []))
        if not item.attachment_links and item_attachments:
            item.attachment_links = item_attachments
        data_items.append(
            {
                **_evidence_summary(item),
                "attachment_links": item_attachments,
                "is_expired": item.is_expired,
            }
        )
    return ToolResult(
        tool_name="search_notices_and_calendar",
        ok=True,
        status="ok" if evidence else "empty",
        summary=(
            f"检索到 {len(evidence)} 条候选通知"
            if evidence
            else "未找到相关通知"
        ),
        data={
            "query": args.query,
            "notice_type": args.notice_type,
            "only_active": effective_only_active,
            "items": data_items,
            "trace": bundle.trace,
            **extra_data,
        },
        evidence=evidence,
    )


async def _search_official_web(
    args: SearchOfficialWebArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    provider = (settings.official_web_search_provider or "tavily").strip().lower()
    if not official_web_search_available(context):
        return ToolResult(
            tool_name="search_official_web",
            ok=True,
            status="skipped",
            summary="官网实时检索未启用",
            data={
                "query": args.query,
                "provider": provider,
                "items": [],
            },
        )
    if any(
        step.phase == "tool" and step.tool_name == "search_official_web"
        for step in state.trace_steps
    ):
        return ToolResult(
            tool_name="search_official_web",
            ok=True,
            status="skipped",
            summary="官网实时检索每轮最多调用一次",
            data={
                "query": args.query,
                "provider": provider,
                "items": [],
            },
        )
    outcome = await search_official_web(args.query)
    if not outcome.results:
        summary = (
            "未找到相关官网公开页面"
            if outcome.status == "empty"
            else "官网实时检索暂不可用，未找到相关公开页面"
        )
        return ToolResult(
            tool_name="search_official_web",
            ok=True,
            status="empty",
            summary=summary,
            data={
                "query": args.query,
                "provider": outcome.provider,
                "items": [],
                "error": outcome.error,
            },
        )
    fetched_at = datetime.now(UTC).isoformat(timespec="seconds")
    evidence = [
        Evidence(
            index=0,
            source_type="官网实时检索",
            content=(item.content or item.title).strip(),
            doc_title=(item.title or item.url).strip(),
            status="external_web",
            source_url=item.url,
            fetched_at=fetched_at,
            publish_date=item.publish_date,
            score=item.score,
        )
        for item in outcome.results
    ]
    return ToolResult(
        tool_name="search_official_web",
        ok=True,
        status="ok",
        summary=f"官网检索到 {len(evidence)} 条候选页面",
        data={
            "query": args.query,
            "provider": outcome.provider,
            "items": [_evidence_summary(item) for item in evidence],
            "error": outcome.error,
        },
        evidence=evidence,
    )


async def _get_process_checklist(
    args: GetProcessChecklistArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    checklists = list(
        await context.db.scalars(
            select(ProcessChecklist).order_by(ProcessChecklist.id)
        )
    )
    student_type = state.slots.student_type
    compatible = [
        item
        for item in checklists
        if _checklist_matches_student_type(item, student_type)
    ]
    query = args.process_name.strip()
    exact = next((item for item in compatible if item.process_name == query), None)
    # 复用 G2 的流程关键词同义词表，兼容“奖学金申请”“成绩单”等口语名称。
    matched = match_process_checklists(
        checklists,
        question=query,
        policy_topic=state.slots.policy_topic,
        student_type=student_type,
    )
    fuzzy = next(
        (
            item
            for item in compatible
            if query in item.process_name or item.process_name in query
        ),
        None,
    )
    checklist = exact or (matched[0] if matched else None) or fuzzy
    if checklist is None:
        # 同名/同义词清单存在但被身份过滤排除时，明确告知不适用于当前学生类别。
        any_identity_matches = match_process_checklists(
            checklists,
            question=query,
            policy_topic=state.slots.policy_topic,
            student_type=None,
        )
        name_matched = bool(any_identity_matches) or any(
            item.process_name == query
            or query in item.process_name
            or item.process_name in query
            for item in checklists
        )
        summary = (
            f"未找到适用于当前学生类别的“{args.process_name}”流程清单"
            if name_matched
            else f"未找到“{args.process_name}”流程清单"
        )
        return ToolResult(
            tool_name="get_process_checklist",
            ok=True,
            status="empty",
            summary=summary,
            data={
                "process_name": args.process_name,
                "student_type": student_type,
            },
        )

    fields = normalize_checklist_fields(checklist.steps_json)
    process_context = {
        "process_name": checklist.process_name,
        "category": checklist.category,
        "steps": fields,
        "updated_at": checklist.updated_at.isoformat() if checklist.updated_at else None,
    }
    return ToolResult(
        tool_name="get_process_checklist",
        ok=True,
        summary=f"读取“{checklist.process_name}”流程清单",
        data={
            "process_name": checklist.process_name,
            "category": checklist.category,
            "student_type": student_type,
            **fields,
            "source_doc_ids": list(checklist.source_doc_ids or []),
            "source_notice_ids": list(checklist.source_notice_ids or []),
            "updated_at": process_context["updated_at"],
        },
        process_context=process_context,
    )


async def _ask_clarification(
    args: AskClarificationArgs,
    *,
    state: AgentState,
    context: ToolContext,
) -> ToolResult:
    slot_attr = {
        "grade": "grade",
        "student_type": "student_type",
        "topic": "policy_topic",
    }[args.missing_slot]
    current_value = getattr(state.slots, slot_attr, None)
    if current_value:
        raise ToolExecutionError(
            f"{args.missing_slot} 已明确，不满足追问条件，请直接检索或回答"
        )
    clarification = ClarificationRequest(
        missing_slot=args.missing_slot,
        question_to_user=args.question_to_user,
        options=args.options,
    )
    state.clarification = clarification
    state.final_ready = True
    return ToolResult(
        tool_name="ask_clarification",
        ok=True,
        summary=args.question_to_user,
        data=clarification.to_dict(),
    )


async def _is_anchorable_document(
    session: AsyncSession,
    doc_id: int,
    version_context: VersionContext,
    *,
    disable_version_filter: bool,
) -> bool:
    """Planner 指定的 doc_id 必须属于当前有效文档集合。

    版本过滤开启时，身份/年级过滤结果优先：文档即使库内状态为 effective，
    只要被 valid_doc_ids 排除就不得锚定；仅当版本过滤被消融时才回查库内状态。
    """

    if not disable_version_filter:
        return doc_id in version_context.valid_doc_ids
    document = await session.get(PolicyDocument, doc_id)
    return document is not None and document.status == "effective"


async def _resolve_document(
    session: AsyncSession,
    *,
    doc_id: int | None,
    doc_number: str | None,
) -> PolicyDocument | None:
    by_id: PolicyDocument | None = None
    if doc_id is not None:
        by_id = await session.get(PolicyDocument, doc_id)
        if by_id is None:
            return None
    if not doc_number:
        return by_id

    normalized = normalize_doc_number(doc_number)
    documents = list(await session.scalars(select(PolicyDocument).order_by(PolicyDocument.id)))
    by_number = next(
        (
            document
            for document in documents
            if document.doc_number
            and normalize_doc_number(document.doc_number) == normalized
        ),
        None,
    )
    if by_id is not None:
        if by_number is None or by_number.id != by_id.id:
            return None
        return by_id
    return by_number


def _chunk_to_evidence(chunk: PolicyChunk, document: PolicyDocument) -> Evidence:
    return Evidence(
        index=0,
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


def _diff_evidence(
    old_document: PolicyDocument,
    new_document: PolicyDocument,
    diff: dict[str, Any],
) -> list[Evidence]:
    evidence: list[Evidence] = []
    changed = diff.get("changed", [])
    added = diff.get("added", [])
    removed = diff.get("removed", [])

    def append_entry(
        document: PolicyDocument,
        entry: dict[str, Any],
        content: Any,
    ) -> None:
        if not content:
            return
        evidence.append(
            Evidence(
                index=0,
                source_type="正式政策",
                content=content,
                doc_title=document.title,
                doc_number=document.doc_number,
                clause_number=entry.get("clause_number"),
                section_title=entry.get("section_title"),
                status=document.status,
                source_url=document.source_url,
                doc_id=document.id,
                source_portal=document.source_portal,
            )
        )

    # 差异条按 old + new 成对交替入池，避免旧版条目占满 8 条上限。
    for index in range(max(len(changed), len(added), len(removed))):
        if index < len(changed):
            entry = changed[index]
            append_entry(old_document, entry, entry.get("old_content"))
            if len(evidence) >= 8:
                return evidence
            append_entry(new_document, entry, entry.get("new_content"))
            if len(evidence) >= 8:
                return evidence
        if index < len(added):
            entry = added[index]
            append_entry(new_document, entry, entry.get("new_content"))
            if len(evidence) >= 8:
                return evidence
        if index < len(removed):
            entry = removed[index]
            append_entry(old_document, entry, entry.get("old_content"))
            if len(evidence) >= 8:
                return evidence
    return evidence


def _deduplicate_notice_evidence(evidence: list[Evidence]) -> list[Evidence]:
    """按切片 ID 保序去重，避免同一通知切片在工具结果中出现两次。"""

    seen: set[tuple[int | None, int | None]] = set()
    deduplicated: list[Evidence] = []
    for item in evidence:
        key = (item.notice_chunk_id, item.notice_id)
        if key in seen:
            continue
        seen.add(key)
        deduplicated.append(item)
    return deduplicated


def _evidence_summary(evidence: Evidence) -> dict[str, Any]:
    return {
        "index": evidence.index,
        "doc_id": evidence.doc_id,
        "notice_id": evidence.notice_id,
        "source_type": evidence.source_type,
        "doc_title": evidence.doc_title,
        "doc_number": evidence.doc_number,
        "clause_number": evidence.clause_number,
        "section_title": evidence.section_title,
        "content_length": len(evidence.content),
        "status": evidence.status,
        "source_url": evidence.source_url,
        "fetched_at": evidence.fetched_at,
        "excerpt": evidence.content[:160],
    }


def _evidence_summaries(evidence: list[Evidence]) -> list[dict[str, Any]]:
    return [_evidence_summary(item) for item in evidence]


def _compact_tool_data(data: dict[str, Any]) -> dict[str, Any]:
    """保留 Planner 下一跳需要的 ID、附件与差异摘要，丢弃大块正文。"""

    compact: dict[str, Any] = {}
    scalar_keys = (
        "query",
        "doc_id",
        "doc_number",
        "topic_or_doc_number",
        "process_name",
        "category",
        "notice_type",
        "only_active",
        "provider",
        "version_conflict",
        "missing_slot",
        "question_to_user",
        "updated_at",
        "materials",
        "location",
        "deadline",
        "basis_clauses",
    )
    for key in scalar_keys:
        value = data.get(key)
        if value is not None:
            compact[key] = _truncate_value(value)

    if isinstance(data.get("options"), list):
        compact["options"] = [str(item)[:120] for item in data["options"][:6]]
    if isinstance(data.get("steps"), list):
        compact["steps"] = [str(item)[:160] for item in data["steps"][:10]]
    if isinstance(data.get("source_doc_ids"), list):
        compact["source_doc_ids"] = list(data["source_doc_ids"][:10])
    if isinstance(data.get("source_notice_ids"), list):
        compact["source_notice_ids"] = list(data["source_notice_ids"][:10])
    if isinstance(data.get("warnings"), list):
        compact["warnings"] = [str(item)[:180] for item in data["warnings"][:6]]
    if isinstance(data.get("requested_clause_numbers"), list):
        compact["requested_clause_numbers"] = [
            str(item)[:60] for item in data["requested_clause_numbers"][:20]
        ]
    if isinstance(data.get("clause_numbers"), list):
        compact["clause_numbers"] = [str(item)[:60] for item in data["clause_numbers"][:20]]

    requested = data.get("requested")
    if isinstance(requested, list):
        compact["requested"] = [
            _compact_clause_item(item)
            for item in requested[:8]
            if isinstance(item, dict)
        ]
        if len(requested) > 8:
            compact["requested_total"] = len(requested)

    context_items = data.get("context")
    if isinstance(context_items, list):
        context_clauses: list[str] = []
        seen_clauses: set[str] = set()
        for item in context_items:
            if not isinstance(item, dict):
                continue
            clause_number = item.get("clause_number")
            if not isinstance(clause_number, str):
                continue
            normalized = clause_number.strip()[:60]
            if not normalized or normalized in seen_clauses:
                continue
            seen_clauses.add(normalized)
            context_clauses.append(normalized)
            if len(context_clauses) >= 16:
                break
        if context_clauses:
            compact["context_clause_numbers"] = context_clauses

    for key in ("document", "old_document", "new_document"):
        document = data.get(key)
        if isinstance(document, dict):
            compact[key] = _compact_document(document)

    matched_documents = data.get("matched_documents")
    if isinstance(matched_documents, list):
        compact["matched_documents"] = [
            _compact_document(item)
            for item in matched_documents[:8]
            if isinstance(item, dict)
        ]

    items = data.get("items")
    if isinstance(items, list):
        compact["items"] = [
            _compact_notice_item(item)
            for item in items[:8]
            if isinstance(item, dict)
        ]

    diff = data.get("diff")
    if isinstance(diff, dict):
        compact["diff"] = _compact_diff(diff)

    relations = data.get("relations")
    if isinstance(relations, list):
        compact["relations"] = [
            {
                "relation_type": item.get("relation_type"),
                "evidence_clause": _truncate_value(item.get("evidence_clause")),
            }
            for item in relations[:6]
            if isinstance(item, dict)
        ]
    return compact


def _compact_clause_item(item: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {
        "doc_id": item.get("doc_id"),
        "clause_number": _truncate_value(item.get("clause_number"), limit=60),
        "excerpt": _truncate_value(item.get("excerpt"), limit=200),
    }
    section_title = item.get("section_title")
    if section_title:
        compact["section_title"] = _truncate_value(section_title, limit=80)
    content_length = item.get("content_length")
    if isinstance(content_length, int):
        compact["content_length"] = content_length
    return compact


def _compact_document(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": document.get("id"),
        "title": _truncate_value(document.get("title")),
        "doc_number": document.get("doc_number"),
        "status": document.get("status"),
        "issue_date": document.get("issue_date"),
        "source_url": document.get("source_url"),
    }


def _compact_notice_item(item: dict[str, Any]) -> dict[str, Any]:
    links = item.get("attachment_links")
    return {
        "index": item.get("index"),
        "title": _truncate_value(item.get("doc_title") or item.get("title")),
        "source_type": item.get("source_type"),
        "clause_number": item.get("clause_number"),
        "source_url": item.get("source_url"),
        "excerpt": _truncate_value(item.get("excerpt"), limit=200),
        "attachment_links": _compact_attachment_links(links),
        "is_expired": item.get("is_expired"),
    }


def _compact_attachment_links(links: Any) -> list[Any]:
    if not isinstance(links, list):
        return []
    compact: list[Any] = []
    for link in links[:5]:
        if isinstance(link, dict):
            compact.append(
                {
                    "name": _truncate_value(link.get("name")) or "",
                    "url": str(link.get("url") or "")[:500],
                }
            )
        else:
            compact.append(str(link)[:500])
    return compact


def _compact_diff(diff: dict[str, Any]) -> dict[str, Any]:
    def entry(item: Any, content_key: str) -> dict[str, Any]:
        if not isinstance(item, dict):
            return {}
        return {
            "clause_number": item.get("clause_number"),
            "section_title": _truncate_value(item.get("section_title")),
            content_key: _truncate_value(item.get(content_key)),
            "similarity": item.get("similarity"),
        }

    added = diff.get("added") if isinstance(diff.get("added"), list) else []
    removed = diff.get("removed") if isinstance(diff.get("removed"), list) else []
    changed = diff.get("changed") if isinstance(diff.get("changed"), list) else []
    return {
        "added_count": len(added),
        "removed_count": len(removed),
        "changed_count": len(changed),
        "unchanged_count": diff.get("unchanged_count"),
        "added": [entry(item, "new_content") for item in added[:5]],
        "removed": [entry(item, "old_content") for item in removed[:5]],
        "changed": [
            {
                **entry(item, "old_content"),
                "new_content": _truncate_value(item.get("new_content")),
            }
            for item in changed[:5]
            if isinstance(item, dict)
        ],
    }


def _truncate_value(value: Any, *, limit: int = 240) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:limit]


def _format_validation_error(exc: ValidationError) -> str:
    messages: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ())) or "参数"
        messages.append(f"{location}：{error.get('msg', '取值不合法')}")
    return "工具参数校验失败：" + "；".join(messages)


_CHINESE_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CLAUSE_TOKEN_RE = re.compile(r"第?([零〇一二三四五六七八九十百\d]+)条")
_CLAUSE_RANGE_RE = re.compile(
    r"第?([零〇一二三四五六七八九十百\d]+)条?"
    r"\s*(?:至|到|—|–|－|-|~|～)\s*"
    r"第?([零〇一二三四五六七八九十百\d]+)条?"
)
_CHAPTER_SELECTOR_RE = re.compile(r"第?([零〇一二三四五六七八九十百\d]+)[章节]")
_ENUM_CLAUSE_RE = re.compile(r"第?([零〇一二三四五六七八九十百\d、，,和及]+)条")


def _match_clause_selectors(
    chunks: list[PolicyChunk],
    selectors: list[str],
) -> list[int]:
    """支持条款号、范围、章节与章节关键词，统一返回命中的分块位置。"""

    positions: set[int] = set()
    for selector in selectors:
        positions.update(_match_clause_selector(chunks, selector))
    return sorted(positions)


def _match_clause_selector(chunks: list[PolicyChunk], selector: str) -> set[int]:
    compact = re.sub(r"\s+", "", selector)
    if not compact:
        return set()

    range_match = _CLAUSE_RANGE_RE.search(compact)
    if range_match:
        start = _parse_clause_number(range_match.group(1))
        end = _parse_clause_number(range_match.group(2))
        if start is not None and end is not None:
            low, high = sorted((start, end))
            matched = {
                index
                for index, chunk in enumerate(chunks)
                if (value := _clause_number_value(chunk.clause_number)) is not None
                and low <= value <= high
            }
            if matched:
                return matched

    chapter_match = _CHAPTER_SELECTOR_RE.search(compact)
    if chapter_match:
        label = re.sub(r"\s+", "", chapter_match.group(0))
        matched = {
            index
            for index, chunk in enumerate(chunks)
            if chunk.section_title
            and label in re.sub(r"\s+", "", chunk.section_title)
        }
        if matched:
            return matched

    enum_match = _ENUM_CLAUSE_RE.fullmatch(compact)
    if enum_match:
        numbers = {
            number
            for part in re.split(r"[、，,和及]", enum_match.group(1))
            if (number := _parse_clause_number(part)) is not None
        }
        matched = {
            index
            for index, chunk in enumerate(chunks)
            if _clause_number_value(chunk.clause_number) in numbers
        }
        if matched:
            return matched

    clause_numbers = {
        number
        for match in _CLAUSE_TOKEN_RE.finditer(compact)
        if (number := _parse_clause_number(match.group(1))) is not None
    }
    if clause_numbers:
        matched = {
            index
            for index, chunk in enumerate(chunks)
            if _clause_number_value(chunk.clause_number) in clause_numbers
        }
        if matched:
            return matched

    section_matches = {
        index
        for index, chunk in enumerate(chunks)
        if chunk.section_title and compact in re.sub(r"\s+", "", chunk.section_title)
    }
    if section_matches:
        return section_matches
    return {
        index
        for index, chunk in enumerate(chunks)
        if compact in re.sub(r"\s+", "", chunk.content or "")
    }


def _clause_number_value(value: str | None) -> int | None:
    if not value:
        return None
    match = _CLAUSE_TOKEN_RE.search(value)
    return _parse_clause_number(match.group(1)) if match else None


def _clause_core(value: str) -> str:
    compact = re.sub(r"\s+", "", value)
    match = _CLAUSE_TOKEN_RE.search(compact)
    token = match.group(1) if match else compact.strip("第条")
    number = _parse_clause_number(token)
    return str(number) if number is not None else token


def _parse_clause_number(token: str) -> int | None:
    token = token.strip().removeprefix("第").removesuffix("条")
    if token.isdigit():
        return int(token)
    if not token:
        return None

    total = 0
    current = 0
    for char in token:
        if char in _CHINESE_DIGITS:
            current = _CHINESE_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current


__all__ = [
    "ToolContext",
    "ToolExecutionError",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "ToolStatus",
    "ToolValidationError",
    "build_default_registry",
]
