"""管理端核对规则 CRUD、校验试算、版本发布与来源复查服务。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.assistance import PolicyEvaluation, PolicyRule
from app.models.notice import ProcessChecklist
from app.models.user import User
from app.services.policy_assistance.rule_engine import evaluate_rule
from app.services.policy_assistance.rule_validator import (
    validate_rule_definition,
    validate_user_input,
)
from app.services.policy_assistance.schemas import DISCLAIMER_TEXT, SCENARIOS
from app.services.policy_assistance.source_checker import (
    check_sources_payload,
    recheck_all_active_rules,
)


def _format_source_reason_for_display(reason: str) -> str:
    """兼容历史规则复核提示中的英文状态词与旧字段表述。"""

    return (
        reason.replace("效力状态已变更为 repealed", "已废止")
        .replace("效力状态已变更为 pending_review", "处于待审核状态")
        .replace("（content_hash 变更）", "（正文内容已更新）")
        .replace("已标记过期", "已归入往期归档")
    )


async def _serialize_admin_rule(
    db: AsyncSession,
    rule: PolicyRule,
) -> dict[str, Any]:
    source_check = await check_sources_payload(db, list(rule.sources_json or []))
    return {
        "id": rule.id,
        "rule_key": rule.rule_key,
        "revision": rule.revision,
        "title": rule.title,
        "scenario": rule.scenario,
        "subject_scope": dict(rule.subject_scope or {}),
        "input_schema_json": dict(rule.input_schema_json or {}),
        "expression_json": dict(rule.expression_json or {}),
        "sources_json": list(rule.sources_json or []),
        "actions_json": dict(rule.actions_json or {}),
        "process_id": rule.process_id,
        "status": rule.status,
        "review_note": rule.review_note,
        "source_check_ok": source_check.ok,
        "source_check_reasons": list(source_check.reasons),
        "created_by": rule.created_by,
        "updated_by": rule.updated_by,
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


async def _ensure_process_exists(db: AsyncSession, process_id: int | None) -> None:
    if process_id is None:
        return
    checklist = await db.get(ProcessChecklist, process_id)
    if checklist is None:
        raise AppError(404, "PROCESS_NOT_FOUND", "关联办事流程清单不存在")


async def _next_revision(db: AsyncSession, rule_key: str) -> int:
    max_rev = await db.scalar(
        select(func.max(PolicyRule.revision)).where(PolicyRule.rule_key == rule_key)
    )
    return int(max_rev or 0) + 1


async def list_admin_rules(
    db: AsyncSession,
    *,
    scenario: str | None = None,
    status: str | None = None,
    rule_key: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(PolicyRule)
    if scenario:
        stmt = stmt.where(PolicyRule.scenario == scenario)
    if status:
        stmt = stmt.where(PolicyRule.status == status)
    if rule_key:
        stmt = stmt.where(PolicyRule.rule_key == rule_key)
    stmt = stmt.order_by(PolicyRule.rule_key.asc(), PolicyRule.revision.desc())
    rules = list(await db.scalars(stmt))
    return [await _serialize_admin_rule(db, rule) for rule in rules]


async def create_or_clone_rule(
    db: AsyncSession,
    *,
    admin_user: User,
    base_rule_id: int | None = None,
    rule_key: str | None = None,
    title: str | None = None,
    scenario: str | None = None,
    subject_scope: dict[str, Any] | None = None,
    input_schema_json: dict[str, Any] | None = None,
    expression_json: dict[str, Any] | None = None,
    sources_json: list[dict[str, Any]] | None = None,
    actions_json: dict[str, Any] | None = None,
    process_id: int | None = None,
    process_id_set: bool = False,
) -> dict[str, Any]:
    if base_rule_id is not None:
        base = await db.get(PolicyRule, base_rule_id)
        if base is None:
            raise AppError(404, "RULE_NOT_FOUND", "源规则不存在")
        target_key = (rule_key or base.rule_key).strip()
        target_title = (title or base.title).strip()
        target_scenario = scenario or base.scenario
        target_scope = (
            dict(subject_scope) if subject_scope is not None else dict(base.subject_scope or {})
        )
        target_schema = (
            dict(input_schema_json)
            if input_schema_json is not None
            else dict(base.input_schema_json or {})
        )
        target_expr = (
            dict(expression_json)
            if expression_json is not None
            else dict(base.expression_json or {})
        )
        target_sources = (
            list(sources_json) if sources_json is not None else list(base.sources_json or [])
        )
        target_actions = (
            dict(actions_json) if actions_json is not None else dict(base.actions_json or {})
        )
        target_process_id = process_id if process_id_set else base.process_id
    else:
        missing = [
            label
            for label, val in (
                ("规则标识", rule_key),
                ("规则标题", title),
                ("适用场景", scenario),
                ("表单填写项配置", input_schema_json),
                ("核对条件配置", expression_json),
                ("关联政策与通知", sources_json),
            )
            if val is None or (isinstance(val, str) and not val.strip())
        ]
        if missing:
            raise AppError(
                422,
                "RULE_FIELDS_REQUIRED",
                f"新建规则缺少必填字段：{'、'.join(missing)}",
            )
        assert rule_key is not None and title is not None and scenario is not None
        assert (
            input_schema_json is not None
            and expression_json is not None
            and sources_json is not None
        )
        target_key = rule_key.strip()
        target_title = title.strip()
        target_scenario = scenario
        target_scope = dict(subject_scope or {})
        target_schema = dict(input_schema_json)
        target_expr = dict(expression_json)
        target_sources = list(sources_json)
        target_actions = dict(actions_json or {})
        target_process_id = process_id

    if target_scenario not in SCENARIOS:
        raise AppError(422, "INVALID_SCENARIO", f"不支持的场景类型：{target_scenario}")
    await _ensure_process_exists(db, target_process_id)
    validate_rule_definition(target_schema, target_expr, target_sources, target_actions)

    next_rev = await _next_revision(db, target_key)
    rule = PolicyRule(
        rule_key=target_key,
        revision=next_rev,
        title=target_title,
        scenario=target_scenario,
        subject_scope=target_scope,
        input_schema_json=target_schema,
        expression_json=target_expr,
        sources_json=target_sources,
        actions_json=target_actions,
        process_id=target_process_id,
        status="draft",
        review_note=None,
        created_by=admin_user.id,
        updated_by=admin_user.id,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return await _serialize_admin_rule(db, rule)


async def update_admin_rule(
    db: AsyncSession,
    *,
    admin_user: User,
    rule_id: int,
    updates: dict[str, Any],
) -> dict[str, Any]:
    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")
    if rule.status not in {"draft", "needs_review"}:
        raise AppError(
            409,
            "RULE_NOT_EDITABLE",
            "仅草稿或待复核状态的规则允许编辑，已生效或已停用规则请先复制为新版本草稿",
        )

    if "process_id" in updates:
        await _ensure_process_exists(db, updates["process_id"])

    next_title = updates.get("title", rule.title)
    if not str(next_title or "").strip():
        raise AppError(422, "INVALID_TITLE", "规则标题不能为空")
    next_scenario = updates.get("scenario", rule.scenario)
    if next_scenario not in SCENARIOS:
        raise AppError(422, "INVALID_SCENARIO", f"不支持的场景类型：{next_scenario}")

    next_schema = dict(updates.get("input_schema_json", rule.input_schema_json) or {})
    next_expr = dict(updates.get("expression_json", rule.expression_json) or {})
    next_sources = list(updates.get("sources_json", rule.sources_json) or [])
    next_actions = dict(updates.get("actions_json", rule.actions_json) or {})

    validate_rule_definition(next_schema, next_expr, next_sources, next_actions)

    rule.title = str(next_title).strip()
    rule.scenario = next_scenario
    if "subject_scope" in updates:
        rule.subject_scope = dict(updates["subject_scope"] or {})
    rule.input_schema_json = next_schema
    rule.expression_json = next_expr
    rule.sources_json = next_sources
    rule.actions_json = next_actions
    if "process_id" in updates:
        rule.process_id = updates["process_id"]
    if "review_note" in updates:
        rule.review_note = updates["review_note"]
    rule.updated_by = admin_user.id

    await db.commit()
    await db.refresh(rule)
    return await _serialize_admin_rule(db, rule)


async def validate_admin_rule(
    db: AsyncSession,
    *,
    rule_id: int,
    sample_inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")

    definition_ok = True
    definition_errors: list[str] = []
    parsed = None
    try:
        parsed = validate_rule_definition(
            dict(rule.input_schema_json or {}),
            dict(rule.expression_json or {}),
            list(rule.sources_json or []),
            dict(rule.actions_json or {}),
        )
    except AppError as exc:
        definition_ok = False
        definition_errors.append(exc.message)

    source_check = await check_sources_payload(db, list(rule.sources_json or []))
    sample_preview: dict[str, Any] | None = None
    if definition_ok and parsed is not None and sample_inputs is not None:
        input_schema, expression, sources, actions = parsed
        normalized = validate_user_input(
            input_schema,
            expression,
            sample_inputs,
            rule_key=rule.rule_key,
        )
        output = evaluate_rule(
            input_schema=input_schema,
            expression=expression,
            sources=sources,
            actions=actions,
            normalized_input=normalized,
        )
        sample_preview = {
            "rule_id": rule.id,
            "rule_key": rule.rule_key,
            "revision": rule.revision,
            "title": rule.title,
            "scenario": rule.scenario,
            "overall_status": output.overall_status,
            "is_draft": output.is_draft,
            "result_summary": output.result_summary,
            "items": [item.model_dump() for item in output.items],
            "missing_fields": output.missing_fields,
            "conflicts": [conflict.model_dump() for conflict in output.conflicts],
            "advisory_notes": [note.model_dump() for note in output.advisory_notes],
            "recommended_items": [item.model_dump() for item in output.recommended_items],
            "sources": [src.model_dump() for src in sources],
            "normalized_input": output.normalized_input,
            "disclaimer": DISCLAIMER_TEXT,
        }

    return {
        "rule_id": rule.id,
        "definition_ok": definition_ok,
        "definition_errors": definition_errors,
        "sources_ok": source_check.ok,
        "source_reasons": list(source_check.reasons),
        "source_details": list(source_check.details),
        "sample_preview": sample_preview,
    }


async def publish_admin_rule(
    db: AsyncSession,
    *,
    admin_user: User,
    rule_id: int,
) -> dict[str, Any]:
    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")
    if rule.status == "active":
        raise AppError(409, "RULE_ALREADY_ACTIVE", "该版本规则已处于生效状态")
    if rule.status == "archived":
        raise AppError(
            409,
            "RULE_ARCHIVED",
            "已停用规则不能直接发布，请复制为新版本草稿后再发布",
        )

    validate_rule_definition(
        dict(rule.input_schema_json or {}),
        dict(rule.expression_json or {}),
        list(rule.sources_json or []),
        dict(rule.actions_json or {}),
    )
    source_check = await check_sources_payload(db, list(rule.sources_json or []))
    if not source_check.ok:
        raise AppError(
            409,
            "RULE_SOURCES_INVALID",
            "规则关联政策或通知来源校验未通过，无法发布",
            detail={"reasons": source_check.reasons},
        )

    # 先在同一事务内停用旧 active（以及同 key 遗留的 needs_review）再 flush，释放部分唯一索引后再激活新版。
    other_rules = list(
        await db.scalars(
            select(PolicyRule).where(
                PolicyRule.rule_key == rule.rule_key,
                PolicyRule.id != rule.id,
                PolicyRule.status.in_(("active", "needs_review")),
            )
        )
    )
    for other in other_rules:
        other.status = "archived"
        other.updated_by = admin_user.id
    if other_rules:
        await db.flush()

    rule.status = "active"
    rule.review_note = None
    rule.updated_by = admin_user.id
    await db.commit()
    await db.refresh(rule)
    return await _serialize_admin_rule(db, rule)


async def enable_admin_rule(
    db: AsyncSession,
    *,
    admin_user: User,
    rule_id: int,
) -> dict[str, Any]:
    """重新启用已停用规则：校验同 key 冲突、规则结构及关联来源有效性。"""

    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")
    if rule.status == "active":
        raise AppError(409, "RULE_ALREADY_ACTIVE", "该版本规则已处于生效状态")
    if rule.status != "archived":
        raise AppError(
            409,
            "RULE_NOT_ARCHIVED",
            "仅已停用状态的规则支持重新启用，草稿或待复核规则请直接发布",
        )

    existing_active = await db.scalar(
        select(PolicyRule)
        .where(
            PolicyRule.rule_key == rule.rule_key,
            PolicyRule.id != rule.id,
            PolicyRule.status == "active",
        )
        .limit(1)
    )
    if existing_active is not None:
        raise AppError(
            409,
            "RULE_ACTIVE_CONFLICT",
            f"同一核对场景下已有生效中的规则「{existing_active.title}」（第 {existing_active.revision} 版），请先停用现行版本后再重新启用",
            detail={
                "active_rule_id": existing_active.id,
                "active_revision": existing_active.revision,
            },
        )

    try:
        validate_rule_definition(
            dict(rule.input_schema_json or {}),
            dict(rule.expression_json or {}),
            list(rule.sources_json or []),
            dict(rule.actions_json or {}),
        )
    except AppError as exc:
        raise AppError(
            422,
            exc.code,
            f"规则结构校验未通过，无法重新启用：{exc.message}。请先复制草稿修正后再发布",
            detail=exc.detail,
        ) from exc

    source_check = await check_sources_payload(db, list(rule.sources_json or []))
    if not source_check.ok:
        display_reasons = "；".join(
            _format_source_reason_for_display(reason)
            for reason in source_check.reasons
        )
        raise AppError(
            409,
            "RULE_SOURCES_INVALID",
            f"关联政策或通知来源已失效，无法重新启用（{display_reasons}）。请先复制草稿并更新依据来源后再发布",
            detail={"reasons": source_check.reasons},
        )

    rule.status = "active"
    rule.review_note = None
    rule.updated_by = admin_user.id
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            409,
            "RULE_ACTIVE_CONFLICT",
            "同一核对场景下已有生效中的规则，请先停用现行版本后再重新启用",
        ) from exc
    await db.refresh(rule)
    return await _serialize_admin_rule(db, rule)


async def archive_admin_rule(
    db: AsyncSession,
    *,
    admin_user: User,
    rule_id: int,
) -> dict[str, Any]:
    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")
    rule.status = "archived"
    rule.updated_by = admin_user.id
    await db.commit()
    await db.refresh(rule)
    return await _serialize_admin_rule(db, rule)


async def delete_admin_rule(
    db: AsyncSession,
    *,
    rule_id: int,
) -> None:
    """物理删除规则；历史核对报告保留快照，仅解除 rule_id 外键引用。"""

    rule = await db.get(PolicyRule, rule_id)
    if rule is None:
        raise AppError(404, "RULE_NOT_FOUND", "核对规则不存在")
    # 显式置空兼容未启用外键约束的 SQLite 环境，并确保报告快照仍可正常读取。
    await db.execute(
        update(PolicyEvaluation)
        .where(PolicyEvaluation.rule_id == rule_id)
        .values(rule_id=None)
    )
    await db.delete(rule)
    await db.commit()


async def recheck_admin_sources(db: AsyncSession) -> dict[str, Any]:
    return await recheck_all_active_rules(db)
