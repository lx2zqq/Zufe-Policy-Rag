"""学生端政策条件辅助核对与报告快照服务。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.assistance import (
    PersonalTask,
    PolicyEvaluation,
    PolicyEvaluationItem,
    PolicyRule,
)
from app.models.notice import ProcessChecklist
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.policy_assistance.rule_engine import evaluate_rule
from app.services.policy_assistance.rule_validator import (
    validate_rule_definition,
    validate_user_input,
)
from app.services.policy_assistance.schemas import (
    DISCLAIMER_TEXT,
    ConflictDetail,
    EngineEvaluationOutput,
    EvaluatedConditionItem,
    RuleSourceSpec,
)
from app.services.policy_assistance.source_checker import (
    check_snapshot_source_changed,
    ensure_active_rule_sources_valid,
)
from app.services.policy_assistance.task_service import sync_task_to_evaluation


async def list_active_scenarios(db: AsyncSession) -> list[dict[str, Any]]:
    """列出当前所有有效且来源一致的公开核对场景目录（不含任何个人数据）。"""

    rules = list(
        await db.scalars(
            select(PolicyRule)
            .where(PolicyRule.status == "active")
            .order_by(PolicyRule.scenario, PolicyRule.id)
        )
    )
    process_ids = sorted({rule.process_id for rule in rules if rule.process_id is not None})
    process_names: dict[int, str] = {}
    if process_ids:
        rows = (
            await db.execute(
                select(ProcessChecklist.id, ProcessChecklist.process_name).where(
                    ProcessChecklist.id.in_(process_ids)
                )
            )
        ).all()
        process_names = {int(pid): name for pid, name in rows}

    catalog: list[dict[str, Any]] = []
    for rule in rules:
        check = await ensure_active_rule_sources_valid(db, rule)
        if not check.ok:
            continue
        actions = dict(rule.actions_json or {})
        catalog.append(
            {
                "rule_id": rule.id,
                "rule_key": rule.rule_key,
                "revision": rule.revision,
                "title": rule.title,
                "scenario": rule.scenario,
                "subject_scope": dict(rule.subject_scope or {}),
                "process_id": rule.process_id,
                "process_name": process_names.get(rule.process_id)
                if rule.process_id is not None
                else actions.get("default_process_name"),
                "keywords": list(actions.get("keywords") or []),
                "disclaimer": DISCLAIMER_TEXT,
            }
        )
    return catalog


async def _get_usable_active_rule(db: AsyncSession, rule_key: str) -> PolicyRule:
    rule = await db.scalar(
        select(PolicyRule)
        .where(
            PolicyRule.rule_key == rule_key,
            PolicyRule.status == "active",
        )
        .limit(1)
    )
    if rule is None:
        needs_review = await db.scalar(
            select(PolicyRule)
            .where(
                PolicyRule.rule_key == rule_key,
                PolicyRule.status == "needs_review",
            )
            .order_by(PolicyRule.revision.desc())
            .limit(1)
        )
        if needs_review is not None:
            raise AppError(
                409,
                "RULE_NEEDS_REVIEW",
                "该核对规则关联政策或通知已变更，待管理员复核后方可使用",
                detail={"review_note": needs_review.review_note},
            )
        raise AppError(404, "RULE_NOT_FOUND", "未找到已激活的核对规则")

    check = await ensure_active_rule_sources_valid(db, rule)
    if not check.ok:
        raise AppError(
            409,
            "RULE_NEEDS_REVIEW",
            "该核对规则关联政策或通知已变更，已暂停新核对并等待管理员复核",
            detail={"reasons": check.reasons},
        )
    return rule


async def get_scenario_schema(
    db: AsyncSession,
    *,
    rule_key: str,
    user: User,
) -> dict[str, Any]:
    rule = await _get_usable_active_rule(db, rule_key)
    input_schema, _, sources, actions = validate_rule_definition(
        dict(rule.input_schema_json or {}),
        dict(rule.expression_json or {}),
        list(rule.sources_json or []),
        dict(rule.actions_json or {}),
    )
    defaults: dict[str, Any] = {}
    student_type_fallbacks: dict[str, tuple[str, ...]] = {
        "本科生": ("undergraduate",),
        "研究生": ("graduate",),
        "硕士研究生": ("研究生", "graduate"),
        "博士研究生": ("研究生", "graduate"),
        "继续教育本科生": ("其他", "other"),
        "专科生": ("其他", "other"),
        "留学生": ("其他", "other"),
        "其他": ("other",),
    }
    for field in input_schema.fields:
        if field.default_from_user == "student_type" and user.student_type:
            raw_student_type = user.student_type.strip()
            if not raw_student_type:
                continue
            option_values = {opt.value for opt in field.options}
            if not option_values or raw_student_type in option_values:
                defaults[field.key] = raw_student_type
            else:
                for candidate in student_type_fallbacks.get(raw_student_type, ()):
                    if candidate in option_values:
                        defaults[field.key] = candidate
                        break
        elif field.default_from_user == "grade" and user.grade:
            defaults[field.key] = user.grade

    return {
        "rule_id": rule.id,
        "rule_key": rule.rule_key,
        "revision": rule.revision,
        "title": rule.title,
        "scenario": rule.scenario,
        "subject_scope": dict(rule.subject_scope or {}),
        "process_id": rule.process_id,
        "process_name": actions.default_process_name,
        "input_schema": input_schema.model_dump(),
        "sources": [src.model_dump() for src in sources],
        "user_defaults": defaults,
        "disclaimer": DISCLAIMER_TEXT,
    }


def _run_rule_engine(
    rule: PolicyRule,
    raw_input: dict[str, Any],
) -> tuple[EngineEvaluationOutput, list[RuleSourceSpec]]:
    input_schema, expression, sources, actions = validate_rule_definition(
        dict(rule.input_schema_json or {}),
        dict(rule.expression_json or {}),
        list(rule.sources_json or []),
        dict(rule.actions_json or {}),
    )
    normalized_input = validate_user_input(
        input_schema,
        expression,
        raw_input,
        rule_key=rule.rule_key,
    )
    output = evaluate_rule(
        input_schema=input_schema,
        expression=expression,
        sources=sources,
        actions=actions,
        normalized_input=normalized_input,
    )
    return output, sources


async def preview_rule_evaluation(
    db: AsyncSession,
    *,
    rule_key: str,
    raw_input: dict[str, Any],
) -> dict[str, Any]:
    rule = await _get_usable_active_rule(db, rule_key)
    output, sources = _run_rule_engine(rule, raw_input)
    return {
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


async def _verify_qa_record_ownership(
    db: AsyncSession,
    *,
    qa_record_id: int,
    user_id: int,
) -> QaRecord:
    record = await db.scalar(
        select(QaRecord)
        .join(QaSession, QaRecord.session_id == QaSession.id)
        .where(
            QaRecord.id == qa_record_id,
            QaSession.user_id == user_id,
        )
        .limit(1)
    )
    if record is None:
        raise AppError(404, "QA_RECORD_NOT_FOUND", "关联的问答记录不存在")
    return record


async def _find_latest_user_evaluation(
    db: AsyncSession,
    *,
    user_id: int,
    rule_key: str,
    overall_status: str | None = None,
    is_draft: bool | None = None,
) -> PolicyEvaluation | None:
    stmt = (
        select(PolicyEvaluation)
        .join(PolicyRule, PolicyEvaluation.rule_id == PolicyRule.id)
        .where(
            PolicyEvaluation.user_id == user_id,
            PolicyRule.rule_key == rule_key,
        )
    )
    if overall_status is not None:
        stmt = stmt.where(PolicyEvaluation.overall_status == overall_status)
    if is_draft is not None:
        stmt = stmt.where(PolicyEvaluation.is_draft.is_(is_draft))
    stmt = stmt.order_by(
        PolicyEvaluation.created_at.desc(),
        PolicyEvaluation.id.desc(),
    ).limit(1)
    return await db.scalar(stmt)


async def _delete_user_rule_drafts(
    db: AsyncSession,
    *,
    user_id: int,
    rule_key: str,
) -> int:
    draft_ids = list(
        await db.scalars(
            select(PolicyEvaluation.id)
            .join(PolicyRule, PolicyEvaluation.rule_id == PolicyRule.id)
            .where(
                PolicyEvaluation.user_id == user_id,
                PolicyRule.rule_key == rule_key,
                PolicyEvaluation.is_draft.is_(True),
            )
        )
    )
    if not draft_ids:
        return 0
    await db.execute(
        delete(PolicyEvaluationItem).where(
            PolicyEvaluationItem.evaluation_id.in_(draft_ids)
        )
    )
    await db.execute(
        delete(PolicyEvaluation).where(PolicyEvaluation.id.in_(draft_ids))
    )
    return len(draft_ids)


def _build_evaluation_items(
    evaluation_id: int,
    items: list[EvaluatedConditionItem],
) -> list[PolicyEvaluationItem]:
    return [
        PolicyEvaluationItem(
            evaluation_id=evaluation_id,
            condition_key=item.condition_key,
            label=item.label,
            status=item.status,
            actual_value_json=item.actual_value,
            expected_value_json=item.expected_value,
            source_keys_json=item.source_keys,
            explanation=item.explanation,
            sort_order=item.sort_order,
        )
        for item in items
    ]


async def create_evaluation(
    db: AsyncSession,
    *,
    user: User,
    rule_key: str,
    raw_input: dict[str, Any],
    qa_record_id: int | None = None,
    task_id: int | None = None,
) -> dict[str, Any]:
    rule = await _get_usable_active_rule(db, rule_key)
    if qa_record_id is not None:
        await _verify_qa_record_ownership(
            db,
            qa_record_id=qa_record_id,
            user_id=user.id,
        )
    if task_id is not None:
        task_exists = await db.scalar(
            select(PersonalTask.id).where(
                PersonalTask.id == task_id,
                PersonalTask.user_id == user.id,
            )
        )
        if task_exists is None:
            raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")

    output, sources = _run_rule_engine(rule, raw_input)
    actions = dict(rule.actions_json or {})
    snapshot_payload = {
        "rule_id": rule.id,
        "rule_key": rule.rule_key,
        "revision": rule.revision,
        "title": rule.title,
        "scenario": rule.scenario,
        "process_id": rule.process_id,
        "default_process_name": actions.get("default_process_name") or rule.title,
        "sources": [src.model_dump() for src in sources],
        "conflicts": [conflict.model_dump() for conflict in output.conflicts],
        "advisory_notes": [note.model_dump() for note in output.advisory_notes],
        "recommended_items": [item.model_dump() for item in output.recommended_items],
        "missing_fields": output.missing_fields,
        "disclaimer": DISCLAIMER_TEXT,
    }

    if output.is_draft:
        # 暂存草稿覆盖同用户同规则的最近一条草稿，避免反复点击产生重复草稿
        draft = await _find_latest_user_evaluation(
            db,
            user_id=user.id,
            rule_key=rule.rule_key,
            is_draft=True,
        )
        if draft is not None:
            draft.rule_id = rule.id
            if qa_record_id is not None:
                draft.qa_record_id = qa_record_id
            draft.input_json = output.normalized_input
            draft.overall_status = output.overall_status
            draft.is_draft = True
            draft.result_summary = output.result_summary
            draft.rule_snapshot_json = snapshot_payload
            draft.created_at = datetime.now(UTC)
            await db.execute(
                delete(PolicyEvaluationItem).where(
                    PolicyEvaluationItem.evaluation_id == draft.id
                )
            )
            db_items = _build_evaluation_items(draft.id, output.items)
            db.add_all(db_items)
            await db.commit()
            await db.refresh(draft)
            return await serialize_evaluation_detail(db, draft, items=db_items)
    else:
        if qa_record_id is None:
            # 草稿转正式报告前先继承原草稿的对话关联，否则删除草稿后关联丢失
            draft = await _find_latest_user_evaluation(
                db,
                user_id=user.id,
                rule_key=rule.rule_key,
                is_draft=True,
            )
            if draft is not None:
                qa_record_id = draft.qa_record_id
        # 相同输入重复保存正式报告时直接复用最近一条非草稿记录（幂等防重）
        latest = await _find_latest_user_evaluation(
            db,
            user_id=user.id,
            rule_key=rule.rule_key,
            is_draft=False,
        )
        if (
            latest is not None
            and latest.rule_id == rule.id
            and dict(latest.input_json or {}) == output.normalized_input
            and latest.overall_status == output.overall_status
        ):
            deleted_drafts = await _delete_user_rule_drafts(
                db,
                user_id=user.id,
                rule_key=rule.rule_key,
            )
            if deleted_drafts:
                await db.commit()
                await db.refresh(latest)
            detail = await serialize_evaluation_detail(db, latest)
            if task_id is not None:
                await sync_task_to_evaluation(
                    db,
                    user=user,
                    task_id=task_id,
                    evaluation_id=latest.id,
                )
            return detail
        # 补全为正式报告后清理该规则遗留的所有旧草稿
        await _delete_user_rule_drafts(
            db,
            user_id=user.id,
            rule_key=rule.rule_key,
        )

    evaluation = PolicyEvaluation(
        user_id=user.id,
        rule_id=rule.id,
        qa_record_id=qa_record_id,
        input_json=output.normalized_input,
        overall_status=output.overall_status,
        is_draft=output.is_draft,
        result_summary=output.result_summary,
        rule_snapshot_json=snapshot_payload,
        # 与草稿覆盖时的时间戳精度保持一致，避免 SQLite 秒级默认值导致“最新记录”排序错乱
        created_at=datetime.now(UTC),
    )
    db.add(evaluation)
    await db.flush()

    db_items = _build_evaluation_items(evaluation.id, output.items)
    db.add_all(db_items)
    await db.commit()
    await db.refresh(evaluation)
    detail = await serialize_evaluation_detail(db, evaluation, items=db_items)
    # 草稿暂存不能同步覆盖原事项，否则会因核对未完成触发 400
    if task_id is not None and not evaluation.is_draft:
        await sync_task_to_evaluation(
            db,
            user=user,
            task_id=task_id,
            evaluation_id=evaluation.id,
        )

    return detail


async def list_user_evaluations(
    db: AsyncSession,
    *,
    user_id: int,
) -> list[dict[str, Any]]:
    evaluations = list(
        await db.scalars(
            select(PolicyEvaluation)
            .where(PolicyEvaluation.user_id == user_id)
            .order_by(PolicyEvaluation.created_at.desc(), PolicyEvaluation.id.desc())
        )
    )
    summaries: list[dict[str, Any]] = []
    for evaluation in evaluations:
        snapshot = dict(evaluation.rule_snapshot_json or {})
        source_changed, reasons = await check_snapshot_source_changed(db, snapshot)
        summaries.append(
            {
                "id": evaluation.id,
                "rule_id": evaluation.rule_id,
                "rule_key": snapshot.get("rule_key") or "",
                "revision": int(snapshot.get("revision") or 1),
                "title": snapshot.get("title") or "政策核对报告",
                "scenario": snapshot.get("scenario") or "",
                "qa_record_id": evaluation.qa_record_id,
                "overall_status": evaluation.overall_status,
                "is_draft": evaluation.is_draft,
                "result_summary": evaluation.result_summary,
                "source_changed": source_changed,
                "source_change_reasons": reasons,
                "disclaimer": DISCLAIMER_TEXT,
                "created_at": evaluation.created_at,
            }
        )
    return summaries


async def get_user_evaluation_detail(
    db: AsyncSession,
    *,
    user_id: int,
    evaluation_id: int,
) -> dict[str, Any]:
    evaluation = await db.scalar(
        select(PolicyEvaluation).where(
            PolicyEvaluation.id == evaluation_id,
            PolicyEvaluation.user_id == user_id,
        )
    )
    if evaluation is None:
        raise AppError(404, "EVALUATION_NOT_FOUND", "核对报告不存在")
    return await serialize_evaluation_detail(db, evaluation)


async def serialize_evaluation_detail(
    db: AsyncSession,
    evaluation: PolicyEvaluation,
    *,
    items: list[PolicyEvaluationItem] | None = None,
) -> dict[str, Any]:
    if items is None:
        items = list(
            await db.scalars(
                select(PolicyEvaluationItem)
                .where(PolicyEvaluationItem.evaluation_id == evaluation.id)
                .order_by(PolicyEvaluationItem.sort_order, PolicyEvaluationItem.id)
            )
        )
    snapshot = dict(evaluation.rule_snapshot_json or {})
    source_changed, reasons = await check_snapshot_source_changed(db, snapshot)
    sources = [RuleSourceSpec.model_validate(s) for s in (snapshot.get("sources") or [])]
    conflicts = [ConflictDetail.model_validate(c) for c in (snapshot.get("conflicts") or [])]

    return {
        "id": evaluation.id,
        "rule_id": evaluation.rule_id,
        "rule_key": snapshot.get("rule_key") or "",
        "revision": int(snapshot.get("revision") or 1),
        "title": snapshot.get("title") or "政策核对报告",
        "scenario": snapshot.get("scenario") or "",
        "process_id": snapshot.get("process_id"),
        "qa_record_id": evaluation.qa_record_id,
        "input_json": dict(evaluation.input_json or {}),
        "overall_status": evaluation.overall_status,
        "is_draft": evaluation.is_draft,
        "result_summary": evaluation.result_summary,
        "items": [
            EvaluatedConditionItem(
                condition_key=item.condition_key,
                label=item.label,
                status=item.status,  # type: ignore[arg-type]
                actual_value=item.actual_value_json,
                expected_value=item.expected_value_json,
                source_keys=list(item.source_keys_json or []),
                explanation=item.explanation,
                sort_order=item.sort_order,
            ).model_dump()
            for item in items
        ],
        "missing_fields": list(snapshot.get("missing_fields") or []),
        "conflicts": [conflict.model_dump() for conflict in conflicts],
        "advisory_notes": list(snapshot.get("advisory_notes") or []),
        "recommended_items": list(snapshot.get("recommended_items") or []),
        "sources": [src.model_dump() for src in sources],
        "source_changed": source_changed,
        "source_change_reasons": reasons,
        "source_change_notice": (
            "依据已变更，请重新核对" if source_changed else None
        ),
        "disclaimer": snapshot.get("disclaimer") or DISCLAIMER_TEXT,
        "created_at": evaluation.created_at,
    }


async def delete_user_evaluation(
    db: AsyncSession,
    *,
    user_id: int,
    evaluation_id: int,
) -> None:
    evaluation = await db.scalar(
        select(PolicyEvaluation).where(
            PolicyEvaluation.id == evaluation_id,
            PolicyEvaluation.user_id == user_id,
        )
    )
    if evaluation is None:
        raise AppError(404, "EVALUATION_NOT_FOUND", "核对报告不存在")
    await db.delete(evaluation)
    await db.commit()
