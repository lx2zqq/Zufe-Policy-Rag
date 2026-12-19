"""G3 Agent 状态对象与 Trace 结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from app.services.ingestion.chunker import estimate_token_count
from app.services.retrieval.types import Evidence, QuerySlots, VersionContext

ClarificationSlot = Literal["grade", "student_type", "topic"]
TraceStepStatus = Literal["ok", "empty", "error", "skipped"]
DEFAULT_TOKEN_BUDGET = 4500
MAX_EVIDENCE_ITEMS = 16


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
    max_steps: int = 4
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

    def add_evidence(self, evidence: list[Evidence]) -> int:
        """去重加入证据池并扣减 Token 预算，返回新增数量。"""

        added = 0
        existing_keys = {_evidence_key(item) for item in self.evidence_pool}
        for item in evidence:
            if len(self.evidence_pool) >= MAX_EVIDENCE_ITEMS:
                break
            key = _evidence_key(item)
            if key in existing_keys:
                continue
            token_cost = estimate_token_count(item.content)
            if self.token_budget_remaining <= 0:
                break
            if token_cost > self.token_budget_remaining and self.evidence_pool:
                continue
            item.index = len(self.evidence_pool) + 1
            self.evidence_pool.append(item)
            existing_keys.add(key)
            self.token_budget_remaining = max(
                0,
                self.token_budget_remaining - token_cost,
            )
            added += 1
        return added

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
    if evidence.chunk_id is not None:
        return ("policy", evidence.chunk_id)
    if evidence.notice_chunk_id is not None:
        return ("notice_chunk", evidence.notice_chunk_id)
    if evidence.notice_id is not None:
        return ("notice", evidence.notice_id)
    return (
        evidence.source_type,
        evidence.doc_title,
        evidence.clause_number,
        evidence.content[:120],
    )
