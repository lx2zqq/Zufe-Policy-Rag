"""学生端政策条件辅助核对与个人办理事项路由。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_optional_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.assistance import (
    AssistancePreviewRequest,
    AssistancePreviewResponse,
    CreateEvaluationRequest,
    CreateTaskRequest,
    EvaluationDetailResponse,
    EvaluationSummaryItem,
    PersonalTaskResponse,
    ScenarioCatalogItem,
    ScenarioSchemaResponse,
    UpdateTaskItemRequest,
    UpdateTaskRequest,
)
from app.services.policy_assistance.evaluation_service import (
    create_evaluation,
    delete_user_evaluation,
    get_scenario_schema,
    get_user_evaluation_detail,
    list_active_scenarios,
    list_user_evaluations,
    preview_rule_evaluation,
)
from app.services.policy_assistance.task_service import (
    create_personal_task,
    delete_user_task,
    get_user_task,
    list_user_tasks,
    update_user_task,
    update_user_task_item,
)

router = APIRouter(tags=["条件核对与个人事项"])


@router.get(
    "/assistance/scenarios",
    response_model=list[ScenarioCatalogItem],
    summary="查询已激活的公开核对场景目录",
)
async def list_scenarios(
    db: AsyncSession = Depends(get_db),
    _current_user: User | None = Depends(get_optional_current_user),
) -> list[ScenarioCatalogItem]:
    items = await list_active_scenarios(db)
    return [ScenarioCatalogItem.model_validate(item) for item in items]


@router.get(
    "/assistance/scenarios/{rule_key}/schema",
    response_model=ScenarioSchemaResponse,
    summary="获取核对场景输入表单 Schema 与依据来源",
)
async def get_assistance_schema(
    rule_key: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ScenarioSchemaResponse:
    data = await get_scenario_schema(db, rule_key=rule_key, user=current_user)
    return ScenarioSchemaResponse.model_validate(data)


@router.post(
    "/assistance/preview",
    response_model=AssistancePreviewResponse,
    summary="实时确定性条件试算（不落库）",
)
async def preview_assistance(
    payload: AssistancePreviewRequest,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(get_current_user),
) -> AssistancePreviewResponse:
    data = await preview_rule_evaluation(
        db,
        rule_key=payload.rule_key,
        raw_input=payload.inputs,
    )
    return AssistancePreviewResponse.model_validate(data)


@router.post(
    "/assistance/evaluations",
    response_model=EvaluationDetailResponse,
    summary="保存政策条件辅助核对报告与快照",
)
async def save_evaluation(
    payload: CreateEvaluationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EvaluationDetailResponse:
    data = await create_evaluation(
        db,
        user=current_user,
        rule_key=payload.rule_key,
        raw_input=payload.inputs,
        qa_record_id=payload.qa_record_id,
        task_id=payload.task_id,
    )
    return EvaluationDetailResponse.model_validate(data)


@router.get(
    "/assistance/evaluations",
    response_model=list[EvaluationSummaryItem],
    summary="获取当前用户的历史核对报告列表",
)
async def list_evaluations(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[EvaluationSummaryItem]:
    items = await list_user_evaluations(db, user_id=current_user.id)
    return [EvaluationSummaryItem.model_validate(item) for item in items]


@router.get(
    "/assistance/evaluations/{evaluation_id}",
    response_model=EvaluationDetailResponse,
    summary="获取单份历史核对报告详情",
)
async def get_evaluation(
    evaluation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EvaluationDetailResponse:
    data = await get_user_evaluation_detail(
        db,
        user_id=current_user.id,
        evaluation_id=evaluation_id,
    )
    return EvaluationDetailResponse.model_validate(data)


@router.delete(
    "/assistance/evaluations/{evaluation_id}",
    status_code=204,
    summary="删除当前用户的历史核对报告",
)
async def delete_evaluation(
    evaluation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    await delete_user_evaluation(
        db,
        user_id=current_user.id,
        evaluation_id=evaluation_id,
    )
    return Response(status_code=204)


@router.post(
    "/me/tasks",
    response_model=PersonalTaskResponse,
    summary="从核对报告或办事清单生成个人办理事项",
)
async def create_task(
    payload: CreateTaskRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PersonalTaskResponse:
    data = await create_personal_task(
        db,
        user=current_user,
        source_evaluation_id=payload.source_evaluation_id,
        source_process_id=payload.source_process_id,
        process_name=payload.process_name,
        due_at=payload.due_at,
        note=payload.note,
        items=(
            [item.model_dump() for item in payload.items]
            if payload.items is not None
            else None
        ),
        task_id=payload.task_id,
        delete_replaced_evaluation=payload.delete_replaced_evaluation,
    )
    return PersonalTaskResponse.model_validate(data)


@router.get(
    "/me/tasks",
    response_model=list[PersonalTaskResponse],
    summary="获取当前用户的个人办理事项列表",
)
async def list_tasks(
    status: str | None = Query(default=None, max_length=30),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PersonalTaskResponse]:
    items = await list_user_tasks(
        db,
        user_id=current_user.id,
        status_filter=status,
    )
    return [PersonalTaskResponse.model_validate(item) for item in items]


@router.get(
    "/me/tasks/{task_id}",
    response_model=PersonalTaskResponse,
    summary="获取个人办理事项详情",
)
async def get_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PersonalTaskResponse:
    data = await get_user_task(
        db,
        user_id=current_user.id,
        task_id=task_id,
    )
    return PersonalTaskResponse.model_validate(data)


@router.patch(
    "/me/tasks/{task_id}",
    response_model=PersonalTaskResponse,
    summary="更新个人办理事项状态或截止时间",
)
async def patch_task(
    task_id: int,
    payload: UpdateTaskRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PersonalTaskResponse:
    data = await update_user_task(
        db,
        user_id=current_user.id,
        task_id=task_id,
        status=payload.status,
        due_at=payload.due_at,
        due_at_set="due_at" in payload.model_fields_set,
    )
    return PersonalTaskResponse.model_validate(data)


@router.patch(
    "/me/tasks/{task_id}/items/{item_id}",
    response_model=PersonalTaskResponse,
    summary="勾选或取消勾选个人办理事项子项",
)
async def patch_task_item(
    task_id: int,
    item_id: int,
    payload: UpdateTaskItemRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PersonalTaskResponse:
    data = await update_user_task_item(
        db,
        user_id=current_user.id,
        task_id=task_id,
        item_id=item_id,
        status=payload.status,
    )
    return PersonalTaskResponse.model_validate(data)


@router.delete(
    "/me/tasks/{task_id}",
    status_code=204,
    summary="删除当前用户的个人办理事项",
)
async def delete_task(
    task_id: int,
    delete_evaluation: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    await delete_user_task(
        db,
        user_id=current_user.id,
        task_id=task_id,
        delete_evaluation=delete_evaluation,
    )
    return Response(status_code=204)
