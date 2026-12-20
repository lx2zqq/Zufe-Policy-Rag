"""个人办理事项与子项勾选持久化服务。"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.assistance import (
    PersonalTask,
    PersonalTaskItem,
    PolicyEvaluation,
    PolicyEvaluationItem,
)
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyDocument
from app.models.user import User
from app.services.ingestion.process_defaults import MISSING_VALUE, normalize_checklist_fields
from app.services.policy_assistance.schemas import (
    SELF_MANAGED_LABEL,
    TASK_STATUSES,
)
from app.services.policy_assistance.source_checker import check_snapshot_source_changed


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite 读取的 naive 时间按 UTC 解释，避免前端时区偏移。"""

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _serialize_task_item(item: PersonalTaskItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "item_key": item.item_key,
        "item_type": item.item_type,
        "label": item.label,
        "required": item.required,
        "status": item.status,
        "source_keys": list(item.source_keys_json or []),
        "sort_order": item.sort_order,
        "updated_at": _as_utc(item.updated_at),
    }


def _build_task_progress(items: list[PersonalTaskItem]) -> dict[str, int]:
    total = len(items)
    done = sum(1 for item in items if item.status == "done")
    required_items = [item for item in items if item.required]
    required_total = len(required_items)
    required_done = sum(1 for item in required_items if item.status == "done")
    return {
        "total": total,
        "done": done,
        "required_total": required_total,
        "required_done": required_done,
    }


def _serialize_task(
    task: PersonalTask,
    items: list[PersonalTaskItem],
) -> dict[str, Any]:
    return {
        "id": task.id,
        "process_name": task.process_name,
        "scenario": task.scenario,
        "status": task.status,
        "due_at": _as_utc(task.due_at),
        "source_evaluation_id": task.source_evaluation_id,
        "source_process_id": task.source_process_id,
        "snapshot": dict(task.snapshot_json or {}),
        "management_mode": SELF_MANAGED_LABEL,
        "progress": _build_task_progress(items),
        "items": [_serialize_task_item(item) for item in items],
        "created_at": _as_utc(task.created_at),
        "updated_at": _as_utc(task.updated_at),
    }


async def _load_task_items(
    db: AsyncSession,
    task_ids: list[int],
) -> dict[int, list[PersonalTaskItem]]:
    if not task_ids:
        return {}
    rows = list(
        await db.scalars(
            select(PersonalTaskItem)
            .where(PersonalTaskItem.task_id.in_(task_ids))
            .order_by(PersonalTaskItem.sort_order, PersonalTaskItem.id)
        )
    )
    grouped: dict[int, list[PersonalTaskItem]] = {}
    for row in rows:
        grouped.setdefault(row.task_id, []).append(row)
    return grouped


_STEP_PREFIX_RE = re.compile(r"^【([^】]+)】\s*(.*)$", re.DOTALL)
_BRACKET_SEGMENT_RE = re.compile(r"【([^】]+)】")


def _resolve_student_audience(student_type: str | None) -> str | None:
    """把用户学生类别归类为本科/研究生；无法识别时不裁剪清单。"""

    if not student_type:
        return None
    value = student_type.strip()
    if not value:
        return None
    if "研究生" in value or "硕士" in value or "博士" in value:
        return "graduate"
    if "本科" in value:
        return "undergraduate"
    return None


def _audience_from_label(label: str | None) -> str | None:
    if not label:
        return None
    if "研究生" in label or "硕士" in label or "博士" in label:
        return "graduate"
    if "本科" in label:
        return "undergraduate"
    return None


def _keep_for_audience(label: str | None, audience: str) -> bool:
    label_audience = _audience_from_label(label)
    return label_audience is None or label_audience == audience


def _split_prefixed_segments(text: str) -> list[tuple[str | None, str]]:
    """按【...】标签切分文本，返回 (标签, 正文) 列表。"""

    matches = list(_BRACKET_SEGMENT_RE.finditer(text))
    if not matches:
        return [(None, text.strip())]
    segments: list[tuple[str | None, str]] = []
    leading = text[: matches[0].start()].strip()
    if leading:
        segments.append((None, leading))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end() : end].strip()
        segments.append((match.group(1).strip(), body))
    return segments


def _filter_steps_by_audience(
    steps: list[Any],
    audience: str | None,
) -> list[str]:
    valid_steps = [
        str(step).strip()
        for step in steps
        if str(step).strip() and str(step).strip() != MISSING_VALUE
    ]
    if audience is None:
        return valid_steps
    filtered: list[str] = []
    for step in valid_steps:
        matched = _STEP_PREFIX_RE.match(step)
        label = matched.group(1).strip() if matched else None
        if _keep_for_audience(label, audience):
            filtered.append(step)
    # 过滤后为空时回退保留全部，避免清单丢失。
    return filtered or valid_steps


def _filter_prefixed_text_by_audience(
    text: str,
    audience: str | None,
) -> str:
    """按【...】标签裁剪地点/时限文本，保留命中的标签以区分适用口径。"""

    if not text or text == MISSING_VALUE:
        return ""
    if audience is None:
        return text
    segments = _split_prefixed_segments(text)
    if not any(label for label, _ in segments):
        return text
    kept = [
        (label, body)
        for label, body in segments
        if label is None or _keep_for_audience(label, audience)
    ]
    if not kept:
        kept = segments
    rendered: list[str] = []
    for label, body in kept:
        # 相邻标签切分时 body 末尾会带上原句分隔符，清理后统一用“；”拼接。
        content = body.strip().strip("；;。").strip()
        if not content:
            continue
        rendered.append(f"{label}：{content}" if label else content)
    return "；".join(rendered) if rendered else text


async def _load_process_source_links(
    db: AsyncSession,
    checklist: ProcessChecklist,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    doc_ids = [int(item) for item in (checklist.source_doc_ids or [])]
    notice_ids = [int(item) for item in (checklist.source_notice_ids or [])]
    docs_by_id: dict[int, str] = {}
    if doc_ids:
        rows = await db.execute(
            select(PolicyDocument.id, PolicyDocument.title).where(
                PolicyDocument.id.in_(doc_ids)
            )
        )
        docs_by_id = {int(doc_id): title for doc_id, title in rows.all()}
    notices_by_id: dict[int, str] = {}
    if notice_ids:
        rows = await db.execute(
            select(NoticeSnapshot.id, NoticeSnapshot.title).where(
                NoticeSnapshot.id.in_(notice_ids)
            )
        )
        notices_by_id = {int(notice_id): title for notice_id, title in rows.all()}
    return (
        [
            {"id": doc_id, "title": docs_by_id[doc_id]}
            for doc_id in doc_ids
            if doc_id in docs_by_id
        ],
        [
            {"id": notice_id, "title": notices_by_id[notice_id]}
            for notice_id in notice_ids
            if notice_id in notices_by_id
        ],
    )


def _items_from_process(
    checklist: ProcessChecklist,
    user_student_type: str | None = None,
) -> list[dict[str, Any]]:
    fields = normalize_checklist_fields(checklist.steps_json)
    audience = _resolve_student_audience(user_student_type)
    generated: list[dict[str, Any]] = []
    order = 10

    materials = str(fields.get("materials") or "").strip()
    if materials and materials != MISSING_VALUE:
        segments = _split_prefixed_segments(materials)
        if audience is not None and any(label for label, _ in segments):
            kept_segments = [
                segment
                for segment in segments
                if segment[0] is None or _keep_for_audience(segment[0], audience)
            ]
            if not kept_segments:
                kept_segments = segments
        else:
            kept_segments = segments
        material_index = 0
        for label, body in kept_segments:
            content = body.lstrip("：:").strip() or (label or "")
            if not content:
                continue
            material_index += 1
            item_key = (
                "proc_materials"
                if material_index == 1
                else f"proc_materials_{material_index}"
            )
            item_label = (
                f"准备申请材料（{label}）：{content}"
                if label
                else f"准备申请材料：{content}"
            )
            generated.append(
                {
                    "item_key": item_key,
                    "item_type": "material",
                    "label": item_label,
                    "required": True,
                    "source_keys": [],
                    "sort_order": order,
                }
            )
            order += 10

    for idx, text_step in enumerate(
        _filter_steps_by_audience(list(fields.get("steps") or []), audience),
        start=1,
    ):
        generated.append(
            {
                "item_key": f"proc_step_{idx}",
                "item_type": "step",
                "label": text_step,
                "required": True,
                "source_keys": [],
                "sort_order": order,
            }
        )
        order += 10

    deadline = _filter_prefixed_text_by_audience(
        str(fields.get("deadline") or "").strip(),
        audience,
    )
    location = _filter_prefixed_text_by_audience(
        str(fields.get("location") or "").strip(),
        audience,
    )
    if deadline or location:
        parts = []
        if location:
            parts.append(f"地点：{location}")
        if deadline:
            parts.append(f"时限：{deadline}")
        generated.append(
            {
                "item_key": "proc_verify_time_loc",
                "item_type": "verify",
                "label": "核对办理信息（" + "；".join(parts) + "）",
                "required": False,
                "source_keys": [],
                "sort_order": order,
            }
        )

    if not generated:
        generated.append(
            {
                "item_key": "proc_verify_official",
                "item_type": "verify",
                "label": f"关注学校与学院关于「{checklist.process_name}」的最新正式通知并核实具体要求",
                "required": True,
                "source_keys": [],
                "sort_order": 10,
            }
        )
    return generated


async def _persist_personal_task(
    db: AsyncSession,
    *,
    user: User,
    resolved_name: str,
    resolved_scenario: str | None,
    due_at: datetime | None,
    source_evaluation_id: int | None,
    source_process_id: int | None,
    task_snapshot: dict[str, Any],
    item_templates: list[dict[str, Any]],
) -> dict[str, Any]:
    # 提前提取纯整数，避免 rollback 后访问已过期 ORM 对象触发 MissingGreenlet。
    user_id = user.id
    task = PersonalTask(
        user_id=user_id,
        process_name=resolved_name[:200],
        scenario=resolved_scenario,
        status="planned",
        due_at=_as_utc(due_at),
        source_evaluation_id=source_evaluation_id,
        source_process_id=source_process_id,
        snapshot_json=task_snapshot,
    )
    db.add(task)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        if source_evaluation_id is not None:
            existing = await db.scalar(
                select(PersonalTask).where(
                    PersonalTask.user_id == user_id,
                    PersonalTask.source_evaluation_id == source_evaluation_id,
                )
            )
            if existing is not None:
                items_map = await _load_task_items(db, [existing.id])
                return _serialize_task(existing, items_map.get(existing.id, []))
        raise

    task_items = [
        PersonalTaskItem(
            task_id=task.id,
            item_key=str(tpl["item_key"])[:100],
            item_type=str(tpl["item_type"]),
            label=str(tpl["label"])[:500],
            required=bool(tpl.get("required", True)),
            status="pending",
            source_keys_json=list(tpl.get("source_keys") or []),
            sort_order=int(tpl.get("sort_order", 0)),
        )
        for tpl in item_templates
    ]
    db.add_all(task_items)
    await db.commit()
    await db.refresh(task)
    loaded_items = await _load_task_items(db, [task.id])
    return _serialize_task(task, loaded_items.get(task.id, []))


async def _resolve_snapshot_process_id(
    db: AsyncSession,
    snapshot: dict[str, Any],
) -> int | None:
    snapshot_process_id = snapshot.get("process_id")
    if snapshot_process_id is None:
        return None
    try:
        candidate_process_id = int(snapshot_process_id)
    except (TypeError, ValueError):
        return None
    if await db.get(ProcessChecklist, candidate_process_id) is not None:
        return candidate_process_id
    return None


def _resolved_task_name(snapshot: dict[str, Any], process_name: str | None) -> str:
    return (
        (process_name or "").strip()
        or str(snapshot.get("default_process_name") or "")
        or str(snapshot.get("title") or "政策办理事项")
    )


def _item_templates_from_snapshot(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    item_templates = list(snapshot.get("recommended_items") or [])
    if item_templates:
        return item_templates
    return [
        {
            "item_key": "eval_followup_verify",
            "item_type": "verify",
            "label": "对照核对报告中的依据条款与提示联系学院教学办/学办确认后续安排",
            "required": True,
            "source_keys": [],
            "sort_order": 10,
        }
    ]


def _task_snapshot_from_evaluation(
    evaluation: PolicyEvaluation,
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    return {
        "rule_key": snapshot.get("rule_key"),
        "revision": snapshot.get("revision"),
        "rule_title": snapshot.get("title"),
        "overall_status": evaluation.overall_status,
        "result_summary": evaluation.result_summary,
        "sources": list(snapshot.get("sources") or []),
        "advisory_notes": list(snapshot.get("advisory_notes") or []),
    }


async def _ensure_evaluation_complete(
    db: AsyncSession,
    evaluation: PolicyEvaluation,
    snapshot: dict[str, Any],
) -> None:
    missing_fields = list(snapshot.get("missing_fields") or [])
    missing_item_key = await db.scalar(
        select(PolicyEvaluationItem.condition_key)
        .where(
            PolicyEvaluationItem.evaluation_id == evaluation.id,
            PolicyEvaluationItem.status == "missing",
        )
        .limit(1)
    )
    if (
        evaluation.is_draft
        or evaluation.overall_status == "incomplete"
        or missing_fields
        or missing_item_key is not None
    ):
        raise AppError(
            400,
            "EVALUATION_INCOMPLETE",
            "请先补全所有必填条件后再生成办理事项",
            detail={"missing_fields": missing_fields},
        )


async def _delete_evaluation_if_unreferenced(
    db: AsyncSession,
    *,
    user_id: int,
    evaluation_id: int,
) -> bool:
    referenced_task_id = await db.scalar(
        select(PersonalTask.id)
        .where(
            PersonalTask.user_id == user_id,
            PersonalTask.source_evaluation_id == evaluation_id,
        )
        .limit(1)
    )
    if referenced_task_id is not None:
        return False
    evaluation = await db.scalar(
        select(PolicyEvaluation).where(
            PolicyEvaluation.id == evaluation_id,
            PolicyEvaluation.user_id == user_id,
        )
    )
    if evaluation is None:
        return False
    await db.execute(
        delete(PolicyEvaluationItem).where(
            PolicyEvaluationItem.evaluation_id == evaluation.id
        )
    )
    await db.delete(evaluation)
    return True


async def _update_personal_task_from_evaluation(
    db: AsyncSession,
    *,
    user: User,
    task: PersonalTask,
    evaluation: PolicyEvaluation,
    snapshot: dict[str, Any],
    resolved_name: str,
    resolved_process_id: int | None,
    item_templates: list[dict[str, Any]],
    delete_replaced_evaluation: bool,
) -> dict[str, Any]:
    user_id = user.id
    old_evaluation_id = task.source_evaluation_id
    old_items = list(
        await db.scalars(
            select(PersonalTaskItem).where(PersonalTaskItem.task_id == task.id)
        )
    )
    old_done_by_key = {
        item.item_key: item for item in old_items if item.status == "done"
    }
    task.process_name = resolved_name[:200]
    task.scenario = snapshot.get("scenario")
    task.source_evaluation_id = evaluation.id
    # 新核对规则未绑定办事清单时保留原有清单关联，避免升级后与清单断链导致重复导入。
    if resolved_process_id is not None:
        task.source_process_id = resolved_process_id
    task.snapshot_json = _task_snapshot_from_evaluation(evaluation, snapshot)
    task.updated_at = datetime.now(UTC)
    await db.execute(
        delete(PersonalTaskItem).where(PersonalTaskItem.task_id == task.id)
    )
    new_items: list[PersonalTaskItem] = []
    for tpl in item_templates:
        item_key = str(tpl["item_key"])[:100]
        item_type = str(tpl["item_type"])
        label = str(tpl["label"])[:500]
        required = bool(tpl.get("required", True))
        previous = old_done_by_key.get(item_key)
        # 仅对内容完全一致的子项保留勾选状态，避免规则变化后误标为已完成。
        preserved_done = (
            previous is not None
            and previous.item_type == item_type
            and previous.label == label
            and previous.required == required
        )
        new_items.append(
            PersonalTaskItem(
                task_id=task.id,
                item_key=item_key,
                item_type=item_type,
                label=label,
                required=required,
                status="done" if preserved_done else "pending",
                source_keys_json=list(tpl.get("source_keys") or []),
                sort_order=int(tpl.get("sort_order", 0)),
            )
        )
    db.add_all(new_items)
    await db.flush()
    if (
        delete_replaced_evaluation
        and old_evaluation_id is not None
        and old_evaluation_id != evaluation.id
    ):
        await _delete_evaluation_if_unreferenced(
            db,
            user_id=user_id,
            evaluation_id=old_evaluation_id,
        )
    await db.commit()
    await db.refresh(task)
    loaded_items = await _load_task_items(db, [task.id])
    return _serialize_task(task, loaded_items.get(task.id, []))


async def sync_task_to_evaluation(
    db: AsyncSession,
    *,
    user: User,
    task_id: int,
    evaluation_id: int,
    process_name: str | None = None,
    delete_replaced_evaluation: bool = True,
) -> dict[str, Any]:
    """将已有事项原地同步到新的核对报告，并刷新快照与子项。"""

    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user.id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")
    evaluation = await db.scalar(
        select(PolicyEvaluation).where(
            PolicyEvaluation.id == evaluation_id,
            PolicyEvaluation.user_id == user.id,
        )
    )
    if evaluation is None:
        raise AppError(404, "EVALUATION_NOT_FOUND", "关联核对报告不存在")
    if task.source_evaluation_id == evaluation.id:
        items_map = await _load_task_items(db, [task.id])
        return _serialize_task(task, items_map.get(task.id, []))

    snapshot = dict(evaluation.rule_snapshot_json or {})
    await _ensure_evaluation_complete(db, evaluation, snapshot)
    other_task_id = await db.scalar(
        select(PersonalTask.id)
        .where(
            PersonalTask.user_id == user.id,
            PersonalTask.source_evaluation_id == evaluation.id,
            PersonalTask.id != task.id,
        )
        .limit(1)
    )
    if other_task_id is not None:
        raise AppError(
            409,
            "EVALUATION_ALREADY_LINKED",
            "该核对报告已关联其他办理事项",
        )
    source_changed, reasons = await check_snapshot_source_changed(db, snapshot)
    if source_changed:
        raise AppError(
            409,
            "SOURCE_CHANGED",
            "关联政策或通知依据已变更，请重新核对后再同步办理事项",
            detail={"reasons": reasons},
        )
    resolved_process_id = await _resolve_snapshot_process_id(db, snapshot)
    resolved_name = _resolved_task_name(snapshot, process_name)
    item_templates = _item_templates_from_snapshot(snapshot)
    return await _update_personal_task_from_evaluation(
        db,
        user=user,
        task=task,
        evaluation=evaluation,
        snapshot=snapshot,
        resolved_name=resolved_name,
        resolved_process_id=resolved_process_id,
        item_templates=item_templates,
        delete_replaced_evaluation=delete_replaced_evaluation,
    )


async def create_task_from_evaluation(
    db: AsyncSession,
    *,
    user: User,
    evaluation_id: int,
    process_name: str | None = None,
    due_at: datetime | None = None,
    source_process_id: int | None = None,
    task_id: int | None = None,
    delete_replaced_evaluation: bool = True,
) -> dict[str, Any]:
    evaluation = await db.scalar(
        select(PolicyEvaluation).where(
            PolicyEvaluation.id == evaluation_id,
            PolicyEvaluation.user_id == user.id,
        )
    )
    if evaluation is None:
        raise AppError(404, "EVALUATION_NOT_FOUND", "关联核对报告不存在")

    explicit_process_id: int | None = None
    if source_process_id is not None:
        explicit_checklist = await db.get(ProcessChecklist, source_process_id)
        if explicit_checklist is None:
            raise AppError(404, "PROCESS_NOT_FOUND", "关联办事流程清单不存在")
        explicit_process_id = explicit_checklist.id

    target_task: PersonalTask | None = None
    if task_id is not None:
        target_task = await db.scalar(
            select(PersonalTask).where(
                PersonalTask.id == task_id,
                PersonalTask.user_id == user.id,
            )
        )
        if target_task is None:
            raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")

    # 已关联事项允许正常查看，不受后续来源漂移阻断。
    existing = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.user_id == user.id,
            PersonalTask.source_evaluation_id == evaluation.id,
        )
    )
    if existing is not None:
        if target_task is not None and existing.id != target_task.id:
            raise AppError(
                409,
                "EVALUATION_ALREADY_LINKED",
                "该核对报告已关联其他办理事项",
            )
        items_map = await _load_task_items(db, [existing.id])
        return _serialize_task(existing, items_map.get(existing.id, []))

    snapshot = dict(evaluation.rule_snapshot_json or {})
    await _ensure_evaluation_complete(db, evaluation, snapshot)

    resolved_process_id: int | None = explicit_process_id
    if resolved_process_id is None:
        resolved_process_id = await _resolve_snapshot_process_id(db, snapshot)

    source_changed, reasons = await check_snapshot_source_changed(db, snapshot)
    if source_changed:
        raise AppError(
            409,
            "SOURCE_CHANGED",
            "关联政策或通知依据已变更，请重新核对后再生成办理事项",
            detail={"reasons": reasons},
        )

    resolved_name = _resolved_task_name(snapshot, process_name)
    item_templates = _item_templates_from_snapshot(snapshot)
    adopted_process_task = False
    if target_task is None and resolved_process_id is not None:
        # 未显式指定目标事项时，同一办事清单已有关联事项则原地同步，避免生成同名事项。
        target_task = await db.scalar(
            select(PersonalTask)
            .where(
                PersonalTask.user_id == user.id,
                PersonalTask.source_process_id == resolved_process_id,
            )
            .order_by(PersonalTask.updated_at.desc(), PersonalTask.id.desc())
            .limit(1)
        )
        adopted_process_task = target_task is not None
    if target_task is not None:
        return await _update_personal_task_from_evaluation(
            db,
            user=user,
            task=target_task,
            evaluation=evaluation,
            snapshot=snapshot,
            resolved_name=resolved_name,
            resolved_process_id=resolved_process_id,
            item_templates=item_templates,
            # 隐式并入同清单事项时保留被替代的旧核对报告，避免另一入口的核对历史被静默删除。
            delete_replaced_evaluation=(
                delete_replaced_evaluation and not adopted_process_task
            ),
        )
    task_snapshot = _task_snapshot_from_evaluation(evaluation, snapshot)
    return await _persist_personal_task(
        db,
        user=user,
        resolved_name=resolved_name,
        resolved_scenario=snapshot.get("scenario"),
        due_at=due_at,
        source_evaluation_id=evaluation.id,
        source_process_id=resolved_process_id,
        task_snapshot=task_snapshot,
        item_templates=item_templates,
    )


async def create_personal_task(
    db: AsyncSession,
    *,
    user: User,
    source_evaluation_id: int | None = None,
    source_process_id: int | None = None,
    process_name: str | None = None,
    due_at: datetime | None = None,
    note: str | None = None,
    items: list[dict[str, Any]] | None = None,
    task_id: int | None = None,
    delete_replaced_evaluation: bool = True,
) -> dict[str, Any]:
    if task_id is not None and source_evaluation_id is None:
        raise AppError(
            422,
            "TASK_UPDATE_REQUIRES_EVALUATION",
            "原地更新个人事项仅支持关联核对报告",
        )
    if items is not None and (
        source_evaluation_id is not None or source_process_id is not None
    ):
        raise AppError(
            422,
            "CUSTOM_ITEMS_NOT_ALLOWED",
            "自定义子项仅支持手动新建个人事项",
        )
    if source_evaluation_id is None and source_process_id is None and not (
        process_name and process_name.strip()
    ):
        raise AppError(
            422,
            "TASK_SOURCE_REQUIRED",
            "请提供关联核对报告、办事流程或自定义事项名称",
        )

    if source_evaluation_id is not None:
        return await create_task_from_evaluation(
            db,
            user=user,
            evaluation_id=source_evaluation_id,
            process_name=process_name,
            due_at=due_at,
            source_process_id=source_process_id,
            task_id=task_id,
            delete_replaced_evaluation=delete_replaced_evaluation,
        )

    if source_process_id is not None:
        checklist = await db.get(ProcessChecklist, source_process_id)
        if checklist is None:
            raise AppError(404, "PROCESS_NOT_FOUND", "关联办事流程清单不存在")
        existing = await db.scalar(
            select(PersonalTask)
            .where(
                PersonalTask.user_id == user.id,
                PersonalTask.source_process_id == source_process_id,
                PersonalTask.source_evaluation_id.is_(None),
            )
            .order_by(PersonalTask.id.asc())
            .limit(1)
        )
        if existing is None:
            # 直接导入的通用清单若已原地升级或由核对生成，复用该事项避免再建同名通用清单。
            existing = await db.scalar(
                select(PersonalTask)
                .where(
                    PersonalTask.user_id == user.id,
                    PersonalTask.source_process_id == source_process_id,
                    PersonalTask.source_evaluation_id.is_not(None),
                )
                .order_by(PersonalTask.updated_at.desc(), PersonalTask.id.desc())
                .limit(1)
            )
        if existing is not None:
            items_map = await _load_task_items(db, [existing.id])
            return _serialize_task(existing, items_map.get(existing.id, []))
        resolved_name = (process_name or "").strip() or checklist.process_name
        resolved_scenario = None
        resolved_process_id = checklist.id
        item_templates = _items_from_process(
            checklist,
            user_student_type=user.student_type,
        )
        source_docs, source_notices = await _load_process_source_links(db, checklist)
        task_snapshot = {
            "process_id": checklist.id,
            "process_name": checklist.process_name,
            "category": checklist.category,
            "steps": normalize_checklist_fields(checklist.steps_json),
            "source_docs": source_docs,
            "source_notices": source_notices,
        }
        if note and note.strip():
            task_snapshot["note"] = note.strip()
    else:
        resolved_name = str(process_name).strip()
        resolved_scenario = None
        resolved_process_id = None
        if items:
            item_templates = []
            for idx, item in enumerate(items, start=1):
                label = str(item.get("label") or "").strip()
                if not label:
                    continue
                item_templates.append(
                    {
                        "item_key": f"custom_item_{idx}",
                        "item_type": str(item.get("item_type") or "step"),
                        "label": label,
                        "required": bool(item.get("required", True)),
                        "source_keys": [],
                        "sort_order": idx * 10,
                    }
                )
            if not item_templates:
                raise AppError(422, "CUSTOM_ITEMS_EMPTY", "自定义子项内容不能为空")
        else:
            item_templates = [
                {
                    "item_key": "custom_prepare",
                    "item_type": "step",
                    "label": f"完成「{resolved_name}」相关准备与办理",
                    "required": True,
                    "source_keys": [],
                    "sort_order": 10,
                }
            ]
        task_snapshot = {"custom": True}
        if note and note.strip():
            task_snapshot["note"] = note.strip()

    return await _persist_personal_task(
        db,
        user=user,
        resolved_name=resolved_name,
        resolved_scenario=resolved_scenario,
        due_at=due_at,
        source_evaluation_id=None,
        source_process_id=resolved_process_id,
        task_snapshot=task_snapshot,
        item_templates=item_templates,
    )


async def list_user_tasks(
    db: AsyncSession,
    *,
    user_id: int,
    status_filter: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(PersonalTask).where(PersonalTask.user_id == user_id)
    if status_filter:
        stmt = stmt.where(PersonalTask.status == status_filter)
    stmt = stmt.order_by(PersonalTask.updated_at.desc(), PersonalTask.id.desc())
    tasks = list(await db.scalars(stmt))
    items_map = await _load_task_items(db, [task.id for task in tasks])
    return [_serialize_task(task, items_map.get(task.id, [])) for task in tasks]


async def get_user_task(
    db: AsyncSession,
    *,
    user_id: int,
    task_id: int,
) -> dict[str, Any]:
    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user_id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")
    items_map = await _load_task_items(db, [task.id])
    return _serialize_task(task, items_map.get(task.id, []))


async def update_user_task(
    db: AsyncSession,
    *,
    user_id: int,
    task_id: int,
    status: str | None = None,
    due_at: datetime | None = None,
    due_at_set: bool = False,
) -> dict[str, Any]:
    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user_id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")

    if status is not None:
        if status not in TASK_STATUSES:
            raise AppError(422, "INVALID_TASK_STATUS", "不支持的办理事项状态")
        task.status = status
    if due_at_set:
        task.due_at = _as_utc(due_at)
    task.updated_at = datetime.now(UTC)

    await db.commit()
    await db.refresh(task)
    items_map = await _load_task_items(db, [task.id])
    return _serialize_task(task, items_map.get(task.id, []))


async def update_user_task_item(
    db: AsyncSession,
    *,
    user_id: int,
    task_id: int,
    item_id: int,
    status: str,
) -> dict[str, Any]:
    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user_id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")

    item = await db.scalar(
        select(PersonalTaskItem).where(
            PersonalTaskItem.id == item_id,
            PersonalTaskItem.task_id == task.id,
        )
    )
    if item is None:
        raise AppError(404, "TASK_ITEM_NOT_FOUND", "办理事项子项不存在")

    if status not in {"pending", "done"}:
        raise AppError(422, "INVALID_TASK_ITEM_STATUS", "子项状态必须为 pending 或 done")
    item.status = status
    item.updated_at = datetime.now(UTC)
    task.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(task)
    items_map = await _load_task_items(db, [task.id])
    return _serialize_task(task, items_map.get(task.id, []))


async def delete_user_task(
    db: AsyncSession,
    *,
    user_id: int,
    task_id: int,
    delete_evaluation: bool = False,
) -> None:
    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user_id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")
    evaluation_id = task.source_evaluation_id
    await db.execute(delete(PersonalTaskItem).where(PersonalTaskItem.task_id == task.id))
    await db.delete(task)
    await db.flush()
    if delete_evaluation and evaluation_id is not None:
        await _delete_evaluation_if_unreferenced(
            db,
            user_id=user_id,
            evaluation_id=evaluation_id,
        )
    await db.commit()
