"""个人办理事项与子项勾选持久化服务。"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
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

    deadline = str(fields.get("deadline") or "").strip()
    location = str(fields.get("location") or "").strip()
    if (deadline and deadline != MISSING_VALUE) or (location and location != MISSING_VALUE):
        parts = []
        if location and location != MISSING_VALUE:
            parts.append(f"地点：{location}")
        if deadline and deadline != MISSING_VALUE:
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


async def create_task_from_evaluation(
    db: AsyncSession,
    *,
    user: User,
    evaluation_id: int,
    process_name: str | None = None,
    due_at: datetime | None = None,
    source_process_id: int | None = None,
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

    # 已关联事项允许正常查看，不受后续来源漂移阻断。
    existing = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.user_id == user.id,
            PersonalTask.source_evaluation_id == evaluation.id,
        )
    )
    if existing is not None:
        items_map = await _load_task_items(db, [existing.id])
        return _serialize_task(existing, items_map.get(existing.id, []))

    snapshot = dict(evaluation.rule_snapshot_json or {})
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

    resolved_process_id: int | None = explicit_process_id
    if source_process_id is None:
        snapshot_process_id = snapshot.get("process_id")
        if snapshot_process_id is not None:
            try:
                candidate_process_id = int(snapshot_process_id)
            except (TypeError, ValueError):
                candidate_process_id = None
            if (
                candidate_process_id is not None
                and await db.get(ProcessChecklist, candidate_process_id) is not None
            ):
                resolved_process_id = candidate_process_id

    source_changed, reasons = await check_snapshot_source_changed(db, snapshot)
    if source_changed:
        raise AppError(
            409,
            "SOURCE_CHANGED",
            "关联政策或通知依据已变更，请重新核对后再生成办理事项",
            detail={"reasons": reasons},
        )

    resolved_name = (
        (process_name or "").strip()
        or str(snapshot.get("default_process_name") or "")
        or str(snapshot.get("title") or "政策办理事项")
    )
    resolved_scenario = snapshot.get("scenario")
    item_templates = list(snapshot.get("recommended_items") or [])
    if not item_templates:
        item_templates = [
            {
                "item_key": "eval_followup_verify",
                "item_type": "verify",
                "label": "对照核对报告中的依据条款与提示联系学院教学办/学办确认后续安排",
                "required": True,
                "source_keys": [],
                "sort_order": 10,
            }
        ]
    task_snapshot = {
        "rule_key": snapshot.get("rule_key"),
        "revision": snapshot.get("revision"),
        "rule_title": snapshot.get("title"),
        "overall_status": evaluation.overall_status,
        "result_summary": evaluation.result_summary,
        "sources": list(snapshot.get("sources") or []),
        "advisory_notes": list(snapshot.get("advisory_notes") or []),
    }
    return await _persist_personal_task(
        db,
        user=user,
        resolved_name=resolved_name,
        resolved_scenario=resolved_scenario,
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
) -> dict[str, Any]:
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
) -> None:
    task = await db.scalar(
        select(PersonalTask).where(
            PersonalTask.id == task_id,
            PersonalTask.user_id == user_id,
        )
    )
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "个人办理事项不存在")
    await db.delete(task)
    await db.commit()
