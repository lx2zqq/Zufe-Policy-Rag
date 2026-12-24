"""G3 Agent 状态对象与 Trace 结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.services.ingestion.chunker import estimate_token_count
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    VersionContext,
    evidence_identity_key,
    summarize_evidence_counts,
)

ClarificationSlot = Literal["grade", "student_type", "topic"]
TraceStepStatus = Literal["ok", "empty", "error", "skipped"]
DEFAULT_TOKEN_BUDGET = 4500
MAX_EVIDENCE_ITEMS = 16
EVIDENCE_PRIORITY_BROAD = 1
EVIDENCE_PRIORITY_SUPPLEMENT = 2
# 官网实时检索是本地政策与通知均无法回答时的兜底通道，优先于广域/补充本地证据，
# 但仍低于精确读取与版本对比，避免误淘汰已核验的核心条款。
EVIDENCE_PRIORITY_WEB = 3
EVIDENCE_PRIORITY_EXACT = 4
# 单次广域检索预留 4 条 / 1100 Token 给后续精读与通知/对比工具，同时完整容纳 12 条 / 3000 Token 小文档。
SEARCH_POLICY_MAX_ITEMS_PER_CALL = 12
SEARCH_POLICY_MAX_TOKENS_PER_CALL = 3400


@dataclass(slots=True)
class EvidenceMeta:
    priority: int = EVIDENCE_PRIORITY_BROAD
    source_tool: str = "manual"
    token_cost: int = 0
    exact_read: bool = False
    is_anchored: bool = False
    insert_seq: int = 0


@dataclass(slots=True)
class EvidenceAddReport:
    added_count: int = 0
    already_in_pool_count: int = 0
    replaced_count: int = 0
    dropped_count: int = 0
    truncation_reason: str | None = None

    @property
    def truncated(self) -> bool:
        return self.dropped_count > 0


@dataclass(slots=True)
class ClarificationRequest:
    missing_slot: ClarificationSlot
    question_to_user: str
    options: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "missing_slot": self.missing_slot,
            "question": self.question_to_user,
            "options": self.options,
        }


@dataclass(slots=True)
class AgentTraceStep:
    step: int
    phase: Literal["planner", "tool", "fallback", "clarification"]
    status: TraceStepStatus
    elapsed_ms: int
    summary: str
    tool_name: str | None = None
    arguments: dict[str, Any] = field(default_factory=dict)
    thought: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "phase": self.phase,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "summary": self.summary,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "thought": self.thought,
        }


@dataclass(slots=True)
class AgentState:
    question: str
    slots: QuerySlots
    evidence_pool: list[Evidence] = field(default_factory=list)
    token_budget_remaining: int = DEFAULT_TOKEN_BUDGET
    step_count: int = 0
    max_steps: int = 6
    clarification_asked: bool = False
    trace_steps: list[AgentTraceStep] = field(default_factory=list)
    final_ready: bool = False
    fallback_to_g2: bool = False
    fallback_reason: str | None = None
    clarification: ClarificationRequest | None = None
    version_context: VersionContext | None = None
    process_context: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    invalid_attempts: int = 0
    _evidence_meta: dict[tuple[Any, ...], EvidenceMeta] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _token_budget_total: int = field(init=False, repr=False)
    _insert_seq: int = field(default=0, init=False, repr=False)

    def __post_init__(self) -> None:
        initial_used = 0
        for item in self.evidence_pool:
            key = _evidence_key(item)
            cost = estimate_token_count(item.content)
            initial_used += cost
            self._insert_seq += 1
            self._evidence_meta[key] = EvidenceMeta(
                priority=EVIDENCE_PRIORITY_BROAD,
                source_tool="manual",
                token_cost=cost,
                exact_read=False,
                is_anchored=False,
                insert_seq=self._insert_seq,
            )
        self._token_budget_total = self.token_budget_remaining + initial_used

    @property
    def is_evidence_pool_full(self) -> bool:
        return len(self.evidence_pool) >= MAX_EVIDENCE_ITEMS or self.token_budget_remaining <= 0

    def get_evidence_meta(self, item: Evidence) -> EvidenceMeta | None:
        return self._evidence_meta.get(_evidence_key(item))

    def _meta_for(self, item: Evidence) -> EvidenceMeta:
        key = _evidence_key(item)
        meta = self._evidence_meta.get(key)
        if meta is None:
            self._insert_seq += 1
            meta = EvidenceMeta(
                priority=EVIDENCE_PRIORITY_BROAD,
                source_tool="manual",
                token_cost=estimate_token_count(item.content),
                exact_read=False,
                is_anchored=False,
                insert_seq=self._insert_seq,
            )
            self._evidence_meta[key] = meta
        return meta

    def _sync_token_budget(self) -> int:
        used = sum(self._meta_for(item).token_cost for item in self.evidence_pool)
        self.token_budget_remaining = max(0, self._token_budget_total - used)
        return used

    def add_trace(
        self,
        *,
        phase: Literal["planner", "tool", "fallback", "clarification"],
        status: TraceStepStatus,
        elapsed_ms: int,
        summary: str,
        tool_name: str | None = None,
        arguments: dict[str, Any] | None = None,
        thought: str | None = None,
    ) -> AgentTraceStep:
        trace = AgentTraceStep(
            step=self.step_count,
            phase=phase,
            status=status,
            elapsed_ms=elapsed_ms,
            summary=summary,
            tool_name=tool_name,
            arguments=arguments or {},
            thought=thought,
        )
        self.trace_steps.append(trace)
        return trace

    def add_evidence(
        self,
        evidence: list[Evidence],
        *,
        priority: int = EVIDENCE_PRIORITY_BROAD,
        source_tool: str = "manual",
        exact_read: bool = False,
        is_anchored: bool = False,
        allow_eviction: bool = False,
        max_items: int | None = None,
        max_tokens: int | None = None,
        anchor_doc_ids: set[int] | None = None,
    ) -> int:
        """去重加入证据池并扣减 Token 预算，返回新增数量。"""

        return self.add_evidence_with_report(
            evidence,
            priority=priority,
            source_tool=source_tool,
            exact_read=exact_read,
            is_anchored=is_anchored,
            allow_eviction=allow_eviction,
            max_items=max_items,
            max_tokens=max_tokens,
            anchor_doc_ids=anchor_doc_ids,
        ).added_count

    def add_evidence_with_report(
        self,
        evidence: list[Evidence],
        *,
        priority: int = EVIDENCE_PRIORITY_BROAD,
        source_tool: str = "manual",
        exact_read: bool = False,
        is_anchored: bool = False,
        allow_eviction: bool = False,
        allow_cross_channel_eviction: bool = False,
        max_items: int | None = None,
        max_tokens: int | None = None,
        anchor_doc_ids: set[int] | None = None,
    ) -> EvidenceAddReport:
        """去重、按优先级与预算入池（可选原子替换低优先级证据），返回完整入池报告。"""

        report = EvidenceAddReport()
        existing_by_key = {_evidence_key(item): item for item in self.evidence_pool}
        seen_in_batch: set[tuple[Any, ...]] = set()
        new_items: list[tuple[int, Evidence, tuple[Any, ...], int, bool]] = []

        for orig_pos, item in enumerate(evidence):
            key = _evidence_key(item)
            item_anchored = is_anchored or bool(
                anchor_doc_ids and item.doc_id in anchor_doc_ids
            )
            if key in seen_in_batch:
                continue
            seen_in_batch.add(key)
            if key in existing_by_key:
                report.already_in_pool_count += 1
                meta = self._meta_for(existing_by_key[key])
                old_priority = meta.priority
                meta.priority = max(meta.priority, priority)
                meta.exact_read = meta.exact_read or exact_read
                meta.is_anchored = meta.is_anchored or item_anchored
                if priority > old_priority or (
                    exact_read and source_tool == "get_policy_clauses"
                ):
                    meta.source_tool = source_tool
                continue
            cost = estimate_token_count(item.content)
            new_items.append((orig_pos, item, key, cost, item_anchored))

        if not new_items:
            return report

        if not allow_eviction and (max_items is not None or max_tokens is not None):
            self._sync_token_budget()
            global_slots = max(0, MAX_EVIDENCE_ITEMS - len(self.evidence_pool))
            slot_cap = min(global_slots, max_items) if max_items is not None else global_slots
            token_cap = (
                min(self.token_budget_remaining, max_tokens)
                if max_tokens is not None
                else self.token_budget_remaining
            )
            ranked = sorted(
                new_items,
                key=lambda entry: (
                    0 if entry[4] else 1,
                    -entry[1].score,
                    entry[0],
                ),
            )
            picked: list[tuple[int, Evidence, tuple[Any, ...], int, bool]] = []
            dropped: list[tuple[int, Evidence, tuple[Any, ...], int, bool]] = []
            picked_tokens = 0
            for entry in ranked:
                cost = entry[3]
                if len(picked) >= slot_cap:
                    dropped.append(entry)
                    continue
                if picked_tokens + cost > token_cap and (self.evidence_pool or picked):
                    dropped.append(entry)
                    continue
                picked.append(entry)
                picked_tokens += cost

            picked.sort(key=lambda entry: entry[0])
            for _orig_pos, item, key, cost, item_anchored in picked:
                self._insert_seq += 1
                self.evidence_pool.append(item)
                self._evidence_meta[key] = EvidenceMeta(
                    priority=priority,
                    source_tool=source_tool,
                    token_cost=cost,
                    exact_read=exact_read,
                    is_anchored=item_anchored,
                    insert_seq=self._insert_seq,
                )
                report.added_count += 1

            used_tokens = self._sync_token_budget()
            if dropped:
                report.dropped_count = len(dropped)
                if len(self.evidence_pool) >= MAX_EVIDENCE_ITEMS:
                    report.truncation_reason = "pool_capacity"
                elif any(
                    used_tokens + entry[3] > self._token_budget_total for entry in dropped
                ):
                    report.truncation_reason = "token_budget"
                else:
                    report.truncation_reason = "search_quota_reserved"
            self.renumber_evidence()
            return report

        for _orig_pos, item, key, cost, item_anchored in new_items:
            used_tokens = self._sync_token_budget()
            can_insert_directly = len(self.evidence_pool) < MAX_EVIDENCE_ITEMS and (
                cost <= self.token_budget_remaining or not self.evidence_pool
            )
            if can_insert_directly:
                self._insert_seq += 1
                self.evidence_pool.append(item)
                self._evidence_meta[key] = EvidenceMeta(
                    priority=priority,
                    source_tool=source_tool,
                    token_cost=cost,
                    exact_read=exact_read,
                    is_anchored=item_anchored,
                    insert_seq=self._insert_seq,
                )
                report.added_count += 1
                continue

            if not allow_eviction:
                report.dropped_count += 1
                if report.truncation_reason is None:
                    report.truncation_reason = (
                        "pool_capacity"
                        if len(self.evidence_pool) >= MAX_EVIDENCE_ITEMS
                        else "token_budget"
                    )
                continue

            eligible = [
                (idx, existing, self._meta_for(existing))
                for idx, existing in enumerate(self.evidence_pool)
                if self._meta_for(existing).priority < priority
            ]
            eligible.sort(
                key=lambda entry: (
                    entry[2].priority,
                    1 if (entry[2].is_anchored and entry[1].score > 0) else 0,
                    entry[1].score,
                    -entry[0],
                )
            )
            if allow_cross_channel_eviction and item.notice_id is not None:
                eligible_indices = {entry[0] for entry in eligible}
                cross_policy = [
                    (idx, existing, self._meta_for(existing))
                    for idx, existing in enumerate(self.evidence_pool)
                    if idx not in eligible_indices and existing.doc_id is not None
                ]
                cross_policy.sort(
                    key=lambda entry: (
                        entry[1].score,
                        -entry[2].insert_seq,
                    )
                )
                eligible.extend(cross_policy)
            victims: list[tuple[int, Evidence, EvidenceMeta]] = []
            freed_tokens = 0
            for candidate_victim in eligible:
                if (
                    len(self.evidence_pool) - len(victims) < MAX_EVIDENCE_ITEMS
                    and (used_tokens - freed_tokens) + cost <= self._token_budget_total
                ):
                    break
                victims.append(candidate_victim)
                freed_tokens += candidate_victim[2].token_cost

            fits_after_eviction = (
                bool(victims)
                and len(self.evidence_pool) - len(victims) < MAX_EVIDENCE_ITEMS
                and (used_tokens - freed_tokens) + cost <= self._token_budget_total
            )
            if not fits_after_eviction:
                report.dropped_count += 1
                if report.truncation_reason is None:
                    report.truncation_reason = (
                        "pool_capacity"
                        if len(self.evidence_pool) - len(eligible) >= MAX_EVIDENCE_ITEMS
                        else "token_budget"
                    )
                continue

            victim_indices = {entry[0] for entry in victims}
            for _idx, victim_item, _meta in victims:
                self._evidence_meta.pop(_evidence_key(victim_item), None)
            self.evidence_pool = [
                existing
                for idx, existing in enumerate(self.evidence_pool)
                if idx not in victim_indices
            ]
            report.replaced_count += len(victims)
            self._insert_seq += 1
            self.evidence_pool.append(item)
            self._evidence_meta[key] = EvidenceMeta(
                priority=priority,
                source_tool=source_tool,
                token_cost=cost,
                exact_read=exact_read,
                is_anchored=item_anchored,
                insert_seq=self._insert_seq,
            )
            report.added_count += 1

        self._sync_token_budget()
        self.renumber_evidence()
        return report

    def add_process_context(self, item: dict[str, Any]) -> None:
        process_name = item.get("process_name")
        if not process_name:
            return
        if any(existing.get("process_name") == process_name for existing in self.process_context):
            return
        self.process_context.append(item)

    def add_observation(self, observation: dict[str, Any]) -> None:
        self.observations.append(observation)

    def mark_fallback(self, reason: str) -> None:
        self.fallback_to_g2 = True
        self.fallback_reason = reason
        self.final_ready = True
        self.add_trace(
            phase="fallback",
            status="error",
            elapsed_ms=0,
            summary=reason,
        )

    def renumber_evidence(self) -> None:
        for index, evidence in enumerate(self.evidence_pool, start=1):
            evidence.index = index

    def to_trace(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "question": self.question,
            "slots": self.slots.to_dict(),
            "step_count": self.step_count,
            "max_steps": self.max_steps,
            "token_budget_remaining": self.token_budget_remaining,
            "clarification_asked": self.clarification_asked,
            "final_ready": self.final_ready,
            "fallback_to_g2": self.fallback_to_g2,
            "fallback_reason": self.fallback_reason,
            "steps": [step.to_dict() for step in self.trace_steps],
            "evidence_count": len(self.evidence_pool),
            "evidence_counts": summarize_evidence_counts(self.evidence_pool),
            "evidence": [
                {
                    "index": item.index,
                    "source_type": item.source_type,
                    "doc_title": item.doc_title,
                    "doc_number": item.doc_number,
                    "clause_number": item.clause_number,
                    "status": item.status,
                    "source_url": item.source_url,
                    "fetched_at": item.fetched_at,
                }
                for item in self.evidence_pool
            ],
            "process_context": self.process_context,
            "clarification": self.clarification.to_dict() if self.clarification else None,
        }


def _evidence_key(evidence: Evidence) -> tuple[Any, ...]:
    return evidence_identity_key(evidence)
