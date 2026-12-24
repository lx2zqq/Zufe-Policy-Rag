"""规则来源轻量一致性校验（绑定 document_id + clause_number + content_hash 或 notice_id）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assistance import PolicyRule
from app.models.notice import NoticeSnapshot
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.ingestion.notice_hash import compute_notice_content_hash

_WHITESPACE_RE = re.compile(r"\s+")
_POLICY_STATUS_LABELS = {
    "repealed": "已废止",
    "pending_review": "处于待审核状态",
}


def _normalize_clause(value: str | None) -> str:
    if not value:
        return ""
    return _WHITESPACE_RE.sub("", value.strip())


@dataclass(slots=True)
class SourceCheckResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    details: list[dict[str, Any]] = field(default_factory=list)


async def check_sources_payload(
    db: AsyncSession,
    sources: list[dict[str, Any]],
) -> SourceCheckResult:
    """检查规则引用的政策文档与通知快照是否仍有效且未发生正文漂移。"""

    if not sources:
        return SourceCheckResult(ok=False, reasons=["规则未配置任何公开依据来源"])

    policy_ids = sorted(
        {
            int(src["document_id"])
            for src in sources
            if src.get("kind") == "policy" and src.get("document_id") is not None
        }
    )
    notice_ids = sorted(
        {
            int(src["notice_id"])
            for src in sources
            if src.get("kind") == "notice" and src.get("notice_id") is not None
        }
    )

    docs_by_id: dict[int, PolicyDocument] = {}
    clauses_by_doc: dict[int, set[str]] = {}
    if policy_ids:
        docs = list(
            await db.scalars(
                select(PolicyDocument).where(PolicyDocument.id.in_(policy_ids))
            )
        )
        docs_by_id = {doc.id: doc for doc in docs}
        clause_rows = (
            await db.execute(
                select(PolicyChunk.document_id, PolicyChunk.clause_number).where(
                    PolicyChunk.document_id.in_(policy_ids)
                )
            )
        ).all()
        for doc_id, clause_num in clause_rows:
            norm = _normalize_clause(clause_num)
            if norm:
                clauses_by_doc.setdefault(int(doc_id), set()).add(norm)

    notices_by_id: dict[int, NoticeSnapshot] = {}
    if notice_ids:
        notices = list(
            await db.scalars(
                select(NoticeSnapshot).where(NoticeSnapshot.id.in_(notice_ids))
            )
        )
        notices_by_id = {notice.id: notice for notice in notices}

    reasons: list[str] = []
    details: list[dict[str, Any]] = []

    for src in sources:
        source_key = str(src.get("source_key") or "")
        kind = src.get("kind")
        title = str(src.get("title") or source_key)
        if kind == "policy":
            doc_id = src.get("document_id")
            if doc_id is None:
                reason = f"来源 {title} 尚未绑定政策文档"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            doc = docs_by_id.get(int(doc_id))
            if doc is None:
                reason = f"关联政策文档 #{doc_id}（{title}）已不存在"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            if doc.status != "effective":
                status_label = _POLICY_STATUS_LABELS.get(doc.status, "状态异常")
                reason = f"政策《{doc.title}》{status_label}"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            expected_hash = src.get("content_hash")
            if expected_hash and doc.content_hash != expected_hash:
                reason = f"政策《{doc.title}》正文内容已更新"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            clause_number = _normalize_clause(src.get("clause_number"))
            if clause_number:
                doc_clauses = clauses_by_doc.get(doc.id, set())
                if clause_number not in doc_clauses and not any(
                    clause_number in candidate or candidate in clause_number
                    for candidate in doc_clauses
                ):
                    reason = f"政策《{doc.title}》中未找到对应条款 {src.get('clause_number')}"
                    reasons.append(reason)
                    details.append(
                        {"source_key": source_key, "ok": False, "reason": reason}
                    )
                    continue
            details.append({"source_key": source_key, "ok": True, "reason": None})
        elif kind == "notice":
            notice_id = src.get("notice_id")
            if notice_id is None:
                reason = f"来源 {title} 尚未绑定通知"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            notice = notices_by_id.get(int(notice_id))
            if notice is None:
                reason = f"关联通知 #{notice_id}（{title}）已不存在"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            if notice.is_expired and not notice.keep_forever:
                reason = f"关联通知《{notice.title}》已归入往期归档"
                reasons.append(reason)
                details.append({"source_key": source_key, "ok": False, "reason": reason})
                continue
            expected_hash = src.get("content_hash")
            # 历史规则未记录 content_hash 时兼容放行，待重新绑定种子后补齐。
            if expected_hash:
                actual_hash = compute_notice_content_hash(
                    notice.title,
                    notice.content,
                    notice.attachment_links,
                )
                if actual_hash != expected_hash:
                    reason = f"关联通知《{notice.title}》正文内容已更新"
                    reasons.append(reason)
                    details.append(
                        {"source_key": source_key, "ok": False, "reason": reason}
                    )
                    continue
            details.append({"source_key": source_key, "ok": True, "reason": None})
        else:
            reason = f"来源 {title} 类型非法：{kind}"
            reasons.append(reason)
            details.append({"source_key": source_key, "ok": False, "reason": reason})

    return SourceCheckResult(ok=not reasons, reasons=reasons, details=details)


async def ensure_active_rule_sources_valid(
    db: AsyncSession,
    rule: PolicyRule,
) -> SourceCheckResult:
    """校验当前激活规则的来源一致性；若发现漂移则自动转为 needs_review 并提交。"""

    result = await check_sources_payload(db, list(rule.sources_json or []))
    if not result.ok and rule.status == "active":
        rule.status = "needs_review"
        rule.review_note = "；".join(result.reasons)
        await db.commit()
        await db.refresh(rule)
    return result


async def check_snapshot_source_changed(
    db: AsyncSession,
    rule_snapshot_json: dict[str, Any],
) -> tuple[bool, list[str]]:
    """只读检查历史评估快照对应的当前来源是否已失效或变更。"""

    sources = list(rule_snapshot_json.get("sources") or [])
    if not sources:
        return False, []
    result = await check_sources_payload(db, sources)
    return (not result.ok), result.reasons


async def recheck_all_active_rules(db: AsyncSession) -> dict[str, Any]:
    """全量复查所有 active 规则的政策与通知来源；漂移规则自动转为 needs_review。"""

    active_rules = list(
        await db.scalars(
            select(PolicyRule)
            .where(PolicyRule.status == "active")
            .order_by(PolicyRule.rule_key, PolicyRule.revision)
        )
    )
    flagged_rules: list[dict[str, Any]] = []
    ok_count = 0

    for rule in active_rules:
        result = await check_sources_payload(db, list(rule.sources_json or []))
        if result.ok:
            ok_count += 1
            continue
        note = "；".join(result.reasons)
        rule.status = "needs_review"
        rule.review_note = note
        flagged_rules.append(
            {
                "rule_id": rule.id,
                "rule_key": rule.rule_key,
                "revision": rule.revision,
                "title": rule.title,
                "reasons": list(result.reasons),
            }
        )

    if flagged_rules:
        await db.commit()

    return {
        "checked_count": len(active_rules),
        "ok_count": ok_count,
        "flagged_count": len(flagged_rules),
        "flagged_rules": flagged_rules,
    }
