"""管理端核对规则维护、来源一致性复查与版本发布路由。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.core.database import get_db
from app.models.user import User
from app.schemas.admin_assistance import (
    AdminRuleCreateRequest,
    AdminRuleItem,
    AdminRuleUpdateRequest,
    AdminRuleValidateRequest,
    AdminRuleValidateResponse,
    AdminSourceRecheckResponse,
)
from app.services.policy_assistance.admin_service import (
    archive_admin_rule,
    create_or_clone_rule,
    delete_admin_rule,
    enable_admin_rule,
    list_admin_rules,
    publish_admin_rule,
    recheck_admin_sources,
    update_admin_rule,
    validate_admin_rule,
)
from app.services.policy_assistance.schemas import RuleScenarioLiteral

router = APIRouter(prefix="/admin/assistance", tags=["管理端-核对规则"])


@router.get(
    "/rules",
    response_model=list[AdminRuleItem],
    summary="查询全部核对规则与版本状态",
)
async def get_admin_rules(
    scenario: RuleScenarioLiteral | None = Query(
        default=None
    ),
    status: Literal["draft", "active", "archived", "needs_review"] | None = Query(
        default=None
    ),
    rule_key: str | None = Query(default=None, max_length=100),
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[AdminRuleItem]:
    items = await list_admin_rules(
        db,
        scenario=scenario,
        status=status,
        rule_key=rule_key,
    )
    return [AdminRuleItem.model_validate(item) for item in items]


@router.post(
    "/rules",
    response_model=AdminRuleItem,
    summary="新建规则或基于指定版本复制草稿",
)
async def post_admin_rule(
    payload: AdminRuleCreateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminRuleItem:
    data = await create_or_clone_rule(
        db,
        admin_user=admin_user,
        base_rule_id=payload.base_rule_id,
        rule_key=payload.rule_key,
        title=payload.title,
        scenario=payload.scenario,
        subject_scope=payload.subject_scope,
        input_schema_json=payload.input_schema_json,
        expression_json=payload.expression_json,
        sources_json=payload.sources_json,
        actions_json=payload.actions_json,
        process_id=payload.process_id,
        process_id_set="process_id" in payload.model_fields_set,
    )
    return AdminRuleItem.model_validate(data)


@router.patch(
    "/rules/{rule_id}",
    response_model=AdminRuleItem,
    summary="编辑草稿或待复核状态规则",
)
async def patch_admin_rule(
    rule_id: int,
    payload: AdminRuleUpdateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminRuleItem:
    updates = {
        field_name: getattr(payload, field_name)
        for field_name in payload.model_fields_set
    }
    data = await update_admin_rule(
        db,
        admin_user=admin_user,
        rule_id=rule_id,
        updates=updates,
    )
    return AdminRuleItem.model_validate(data)


@router.post(
    "/rules/{rule_id}/validate",
    response_model=AdminRuleValidateResponse,
    summary="校验规则定义、来源绑定并试算样例",
)
async def post_validate_admin_rule(
    rule_id: int,
    payload: AdminRuleValidateRequest | None = None,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminRuleValidateResponse:
    data = await validate_admin_rule(
        db,
        rule_id=rule_id,
        sample_inputs=payload.sample_inputs if payload else None,
    )
    return AdminRuleValidateResponse.model_validate(data)


@router.post(
    "/rules/{rule_id}/publish",
    response_model=AdminRuleItem,
    summary="同事务停用旧生效版本并发布新版规则",
)
async def post_publish_admin_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminRuleItem:
    data = await publish_admin_rule(
        db,
        admin_user=admin_user,
        rule_id=rule_id,
    )
    return AdminRuleItem.model_validate(data)


@router.post(
    "/rules/{rule_id}/enable",
    response_model=AdminRuleItem,
    summary="重新启用已停用版本的核对规则",
)
async def post_enable_admin_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminRuleItem:
    data = await enable_admin_rule(
        db,
        admin_user=admin_user,
        rule_id=rule_id,
    )
    return AdminRuleItem.model_validate(data)


@router.post(
    "/rules/{rule_id}/archive",
    response_model=AdminRuleItem,
    summary="停用指定版本核对规则",
)
async def post_archive_admin_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> AdminRuleItem:
    data = await archive_admin_rule(
        db,
        admin_user=admin_user,
        rule_id=rule_id,
    )
    return AdminRuleItem.model_validate(data)


@router.delete(
    "/rules/{rule_id}",
    status_code=204,
    summary="物理删除核对规则并保留历史核对报告",
)
async def delete_admin_rule_endpoint(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> Response:
    await delete_admin_rule(db, rule_id=rule_id)
    return Response(status_code=204)


@router.post(
    "/recheck-sources",
    response_model=AdminSourceRecheckResponse,
    summary="全量复查已激活规则的政策与通知来源状态",
)
async def post_recheck_sources(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_admin),
) -> AdminSourceRecheckResponse:
    data = await recheck_admin_sources(db)
    return AdminSourceRecheckResponse.model_validate(data)
