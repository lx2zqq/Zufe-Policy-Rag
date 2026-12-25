"""种子规则加载与自动绑定当前库内政策/通知/办事清单记录。"""

from __future__ import annotations

import importlib.resources as pkg_resources
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.assistance import PolicyRule
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.ingestion.metadata_extractor import (
    normalize_doc_number,
    normalize_title,
)
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.policy_assistance.rule_validator import validate_rule_definition
from app.services.policy_assistance.source_checker import check_sources_payload

SEEDS_DIR = Path(__file__).resolve().parent / "seeds"


@dataclass(slots=True)
class SeedRuleReport:
    rule_key: str
    revision: int
    action: str  # created | updated | skipped | dry_run
    status: str
    bound_sources: list[str] = field(default_factory=list)
    unbound_sources: list[str] = field(default_factory=list)
    process_bound: str | None = None


@dataclass(slots=True)
class SeedLoadResult:
    dry_run: bool
    activate: bool
    items: list[SeedRuleReport] = field(default_factory=list)

    @property
    def has_unbound(self) -> bool:
        return any(item.unbound_sources for item in self.items)

    def render_report(self) -> str:
        mode = "预览（未写库）" if self.dry_run else "已写库"
        lines = [
            f"核对规则种子导入（{mode}，activate={'是' if self.activate else '否'}）",
            f"- 处理规则数：{len(self.items)}",
        ]
        for item in self.items:
            lines.append(
                f"  * {item.rule_key} r{item.revision}: {item.action} | 状态={item.status}"
                + (f" | 关联流程={item.process_bound}" if item.process_bound else "")
            )
            if item.bound_sources:
                lines.append(f"    已绑定来源：{', '.join(item.bound_sources)}")
            if item.unbound_sources:
                lines.append("    待绑定来源清单：")
                for missing in item.unbound_sources:
                    lines.append(f"      - {missing}")
        return "\n".join(lines)


def load_seed_payloads() -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    try:
        seed_root = pkg_resources.files("app.services.policy_assistance") / "seeds"
        entries = sorted(
            (entry for entry in seed_root.iterdir() if entry.name.endswith(".json")),
            key=lambda p: p.name,
        )
        for entry in entries:
            payloads.append(json.loads(entry.read_text(encoding="utf-8")))
        return payloads
    except Exception:
        for path in sorted(SEEDS_DIR.glob("*.json")):
            payloads.append(json.loads(path.read_text(encoding="utf-8")))
        return payloads


async def _bind_policy_source(
    db: AsyncSession,
    src: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    hint = src.get("bind_hint") or {}
    doc_number = hint.get("doc_number") or src.get("doc_number")
    title = hint.get("title") or src.get("title")
    clause_number = hint.get("clause_number") or src.get("clause_number")

    docs = list(await db.scalars(select(PolicyDocument).order_by(PolicyDocument.id)))
    matched: PolicyDocument | None = None

    if doc_number:
        target_num = normalize_doc_number(str(doc_number))
        candidates = [
            doc
            for doc in docs
            if doc.doc_number and normalize_doc_number(doc.doc_number) == target_num
        ]
        if candidates:
            candidates.sort(
                key=lambda d: (0 if d.status == "effective" else 1, -d.id)
            )
            matched = candidates[0]

    if matched is None and title:
        target_title = normalize_title(str(title))
        candidates = [
            doc for doc in docs if normalize_title(doc.title) == target_title
        ]
        if candidates:
            candidates.sort(
                key=lambda d: (0 if d.status == "effective" else 1, -d.id)
            )
            matched = candidates[0]

    bound = dict(src)
    if matched is None:
        return bound, (
            f"{src.get('source_key')}: 未找到政策文档"
            f"（文号={doc_number or '无'}，标题={title or '无'}）"
        )

    if matched.status != "effective":
        status_label = {
            "repealed": "已废止",
            "pending_review": "待审核",
        }.get(matched.status)
        status_text = f"当前状态为{status_label}" if status_label else "当前状态异常"
        return bound, (
            f"{src.get('source_key')}: 政策《{matched.title}》(#{matched.id}) "
            f"{status_text}，仅有效政策可绑定"
        )

    bound["document_id"] = matched.id
    bound["content_hash"] = matched.content_hash
    bound["source_url"] = matched.source_url
    bound["title"] = matched.title
    if matched.doc_number:
        bound["doc_number"] = matched.doc_number

    if clause_number:
        chunks = list(
            await db.scalars(
                select(PolicyChunk.clause_number).where(
                    PolicyChunk.document_id == matched.id
                )
            )
        )
        norm_target = "".join(str(clause_number).split())
        if not any(
            item and (norm_target in "".join(item.split()) or "".join(item.split()) in norm_target)
            for item in chunks
        ):
            return bound, (
                f"{src.get('source_key')}: 政策《{matched.title}》(#{matched.id}) "
                f"缺少条款切片 {clause_number}"
            )

    return bound, None


async def _bind_notice_source(
    db: AsyncSession,
    src: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    hint = src.get("bind_hint") or {}
    url_fragment = hint.get("source_url_contains")
    title = hint.get("title") or src.get("title")

    notices = list(await db.scalars(select(NoticeSnapshot).order_by(NoticeSnapshot.id)))
    matched: NoticeSnapshot | None = None

    if url_fragment:
        candidates = [
            notice for notice in notices if url_fragment in (notice.source_url or "")
        ]
        if candidates:
            candidates.sort(
                key=lambda n: (1 if (n.is_expired and not n.keep_forever) else 0, -n.id)
            )
            matched = candidates[0]

    if matched is None and title:
        target_title = normalize_title(str(title))
        candidates = [
            notice for notice in notices if normalize_title(notice.title) == target_title
        ]
        if candidates:
            candidates.sort(
                key=lambda n: (1 if (n.is_expired and not n.keep_forever) else 0, -n.id)
            )
            matched = candidates[0]

    bound = dict(src)
    if matched is None:
        return bound, (
            f"{src.get('source_key')}: 未找到通知"
            f"（URL含={url_fragment or '无'}，标题={title or '无'}）"
        )

    if matched.is_expired and not matched.keep_forever:
        return bound, (
            f"{src.get('source_key')}: 通知《{matched.title}》"
            f"(#{matched.id}) 已归入往期归档"
        )

    notice_hash = compute_notice_content_hash(
        matched.title,
        matched.content,
        matched.attachment_links,
    )
    if matched.content_hash != notice_hash:
        matched.content_hash = notice_hash
    bound["notice_id"] = matched.id
    bound["content_hash"] = notice_hash
    bound["source_url"] = matched.source_url
    bound["title"] = matched.title
    return bound, None


async def seed_policy_rules(
    db: AsyncSession,
    *,
    dry_run: bool = False,
    activate: bool = False,
) -> SeedLoadResult:
    """按文号/条款号/URL 幂等绑定当前库内政策与通知，写入核对规则。"""

    payloads = load_seed_payloads()
    result = SeedLoadResult(dry_run=dry_run, activate=activate)

    for raw in payloads:
        rule_key = str(raw["rule_key"])
        revision = int(raw.get("revision", 1))
        title = str(raw["title"])
        scenario = str(raw["scenario"])
        subject_scope = dict(raw.get("subject_scope") or {})
        input_schema = dict(raw.get("input_schema") or {})
        expression = dict(raw.get("expression") or {})
        raw_sources = list(raw.get("sources") or [])
        actions = dict(raw.get("actions") or {})
        process_hint = raw.get("process_name_hint")

        validate_rule_definition(input_schema, expression, raw_sources, actions)

        bound_sources: list[dict[str, Any]] = []
        bound_names: list[str] = []
        unbound_reasons: list[str] = []

        for src in raw_sources:
            if src.get("kind") == "policy":
                bound, err = await _bind_policy_source(db, src)
            else:
                bound, err = await _bind_notice_source(db, src)
            bound_sources.append(bound)
            if err:
                unbound_reasons.append(err)
            else:
                bound_names.append(str(src.get("source_key")))

        process_id: int | None = None
        process_bound_name: str | None = None
        if process_hint:
            checklist = await db.scalar(
                select(ProcessChecklist).where(
                    ProcessChecklist.process_name == str(process_hint)
                )
            )
            if checklist is not None:
                process_id = checklist.id
                process_bound_name = checklist.process_name

        source_check = await check_sources_payload(db, bound_sources)
        can_activate = activate and not unbound_reasons and source_check.ok
        desired_status = "active" if can_activate else "draft"
        review_note = (
            "；".join(unbound_reasons or source_check.reasons)
            if (unbound_reasons or not source_check.ok)
            else None
        )

        existing = await db.scalar(
            select(PolicyRule).where(
                PolicyRule.rule_key == rule_key,
                PolicyRule.revision == revision,
            )
        )

        if dry_run:
            action = "dry_run_update" if existing is not None else "dry_run_create"
            result.items.append(
                SeedRuleReport(
                    rule_key=rule_key,
                    revision=revision,
                    action=action,
                    status=desired_status,
                    bound_sources=bound_names,
                    unbound_sources=unbound_reasons,
                    process_bound=process_bound_name,
                )
            )
            continue

        if can_activate:
            other_actives = list(
                await db.scalars(
                    select(PolicyRule).where(
                        PolicyRule.rule_key == rule_key,
                        PolicyRule.status == "active",
                        PolicyRule.revision != revision,
                    )
                )
            )
            for other in other_actives:
                other.status = "archived"
            if other_actives:
                await db.flush()

        if existing is None:
            rule = PolicyRule(
                rule_key=rule_key,
                revision=revision,
                title=title,
                scenario=scenario,
                subject_scope=subject_scope,
                input_schema_json=input_schema,
                expression_json=expression,
                sources_json=bound_sources,
                actions_json=actions,
                process_id=process_id,
                status=desired_status,
                review_note=review_note,
            )
            db.add(rule)
            action = "created"
            final_status = desired_status
        else:
            changed = any(
                [
                    existing.title != title,
                    existing.scenario != scenario,
                    existing.subject_scope != subject_scope,
                    existing.input_schema_json != input_schema,
                    existing.expression_json != expression,
                    existing.sources_json != bound_sources,
                    existing.actions_json != actions,
                    existing.process_id != process_id,
                    (activate and existing.status != desired_status),
                    existing.review_note != review_note,
                ]
            )
            if changed:
                existing.title = title
                existing.scenario = scenario
                existing.subject_scope = subject_scope
                existing.input_schema_json = input_schema
                existing.expression_json = expression
                existing.sources_json = bound_sources
                existing.actions_json = actions
                existing.process_id = process_id
                if activate:
                    existing.status = desired_status
                existing.review_note = review_note
                action = "updated"
            else:
                action = "skipped"
            final_status = existing.status

        result.items.append(
            SeedRuleReport(
                rule_key=rule_key,
                revision=revision,
                action=action,
                status=final_status,
                bound_sources=bound_names,
                unbound_sources=unbound_reasons,
                process_bound=process_bound_name,
            )
        )

    if not dry_run:
        await db.commit()
    return result
