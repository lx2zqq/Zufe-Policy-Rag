"""规则定义与用户输入严格校验器。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import ValidationError

from app.core.errors import AppError
from app.services.policy_assistance.schemas import (
    ALLOWED_LEAF_OPS,
    ALLOWED_LOGIC_OPS,
    ConditionNode,
    InputFieldSpec,
    RuleActionsSpec,
    RuleInputSchema,
    RuleSourceSpec,
    VisibilityPredicate,
)

CREDIT_FLOOR_REQUIRED_PARAMS = ("C", "T", "P", "L", "K")
# 限制数值字段量级与有效数字位数，避免极端输入进入 Decimal 运算导致异常。
MAX_DECIMAL_ADJUSTED = 12
MAX_DECIMAL_DIGITS = 20
_OP_LABELS = {
    "all": "全部满足",
    "any": "任一满足",
    "not": "不满足",
    "eq": "等于",
    "in": "属于",
    "gte": "大于等于",
    "lte": "小于等于",
    "manual_review": "人工复核",
    "credit_floor_met": "学分下限核验",
}


def _op_label(op: str) -> str:
    return _OP_LABELS.get(op, "未知条件")


def _condition_context(node: ConditionNode) -> str:
    return f"核对条件「{node.condition_key or _op_label(node.op)}」"


def _raise_rule_error(message: str, detail: Any = None) -> None:
    raise AppError(422, "INVALID_RULE_DEFINITION", message, detail=detail)


def _format_pydantic_errors(exc: ValidationError) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "rule"
        items.append({"field": loc, "message": str(err.get("msg", "格式校验失败"))})
    return items


def validate_rule_definition(
    input_schema_json: dict[str, Any],
    expression_json: dict[str, Any],
    sources_json: list[dict[str, Any]],
    actions_json: dict[str, Any],
) -> tuple[RuleInputSchema, ConditionNode, list[RuleSourceSpec], RuleActionsSpec]:
    """校验规则填写项配置、核对条件、来源清单与结果提示的完整性。"""

    try:
        input_schema = RuleInputSchema.model_validate(input_schema_json)
    except ValidationError as exc:
        _raise_rule_error("表单填写项配置校验失败", _format_pydantic_errors(exc))

    try:
        expression = ConditionNode.model_validate(expression_json)
    except ValidationError as exc:
        _raise_rule_error("核对条件配置校验失败", _format_pydantic_errors(exc))

    if not isinstance(sources_json, list):
        _raise_rule_error("关联政策与通知配置格式不正确，应为列表")
    sources: list[RuleSourceSpec] = []
    for idx, raw_source in enumerate(sources_json):
        try:
            sources.append(RuleSourceSpec.model_validate(raw_source))
        except ValidationError as exc:
            _raise_rule_error(
                f"第 {idx + 1} 条来源定义校验失败",
                _format_pydantic_errors(exc),
            )

    try:
        actions = RuleActionsSpec.model_validate(actions_json)
    except ValidationError as exc:
        _raise_rule_error("核对结果与提示配置校验失败", _format_pydantic_errors(exc))

    field_keys: set[str] = set()
    field_map: dict[str, InputFieldSpec] = {}
    for field in input_schema.fields:
        if field.key in field_keys:
            _raise_rule_error(f"表单填写项标识重复：{field.key}")
        field_keys.add(field.key)
        field_map[field.key] = field
        if field.type == "select" and not field.options:
            _raise_rule_error(f"下拉字段「{field.key}」缺少可选项")

    for field in input_schema.fields:
        _validate_predicates(
            field.visible_when,
            field_keys,
            context=f"表单填写项「{field.key}」",
        )

    source_keys: set[str] = set()
    for src in sources:
        if src.source_key in source_keys:
            _raise_rule_error(f"来源标识重复：{src.source_key}")
        source_keys.add(src.source_key)

    seen_condition_keys: set[str] = set()
    credit_param_sets: list[dict[str, str]] = []
    _validate_condition_node(
        expression,
        field_map=field_map,
        source_keys=source_keys,
        seen_condition_keys=seen_condition_keys,
        credit_param_sets=credit_param_sets,
    )

    for branch in actions.branches:
        _validate_predicates(
            branch.when_inputs,
            field_keys,
            context=f"结果分支「{branch.branch_key}」",
        )
        for cond_key in branch.when_conditions:
            if cond_key not in seen_condition_keys:
                _raise_rule_error(
                    f"结果分支「{branch.branch_key}」引用了未知条件标识：{cond_key}"
                )
        for item in branch.items:
            _ensure_sources_exist(
                item.source_keys,
                source_keys,
                context=f"结果项「{item.item_key}」",
            )
        for note in branch.advisory_notes:
            _ensure_sources_exist(
                note.source_keys,
                source_keys,
                context=f"补充提示「{note.note_key}」",
            )

    for note in actions.advisory_notes:
        _ensure_sources_exist(
            note.source_keys,
            source_keys,
            context=f"补充提示「{note.note_key}」",
        )

    return input_schema, expression, sources, actions


def _validate_predicates(
    predicates: list[VisibilityPredicate],
    field_keys: set[str],
    *,
    context: str,
) -> None:
    for pred in predicates:
        if pred.field not in field_keys:
            _raise_rule_error(f"{context} 引用了未定义的表单项：{pred.field}")
        if pred.op == "in" and not isinstance(pred.value, list):
            _raise_rule_error(f"{context} 的属于判断要求填写多个可选值：{pred.field}")


def _ensure_sources_exist(
    keys: list[str],
    source_keys: set[str],
    *,
    context: str,
) -> None:
    for key in keys:
        if key not in source_keys:
            _raise_rule_error(f"{context} 引用了未关联的来源：{key}")


def _validate_condition_node(
    node: ConditionNode,
    *,
    field_map: dict[str, InputFieldSpec],
    source_keys: set[str],
    seen_condition_keys: set[str],
    credit_param_sets: list[dict[str, str]],
) -> None:
    condition_context = _condition_context(node)
    _validate_predicates(
        node.when,
        set(field_map),
        context=condition_context,
    )
    _ensure_sources_exist(
        node.source_keys,
        source_keys,
        context=condition_context,
    )
    _ensure_sources_exist(
        node.conflict_source_keys,
        source_keys,
        context=f"{condition_context}的冲突来源",
    )

    if node.condition_key:
        if node.condition_key in seen_condition_keys:
            _raise_rule_error(f"条件标识重复：{node.condition_key}")
        seen_condition_keys.add(node.condition_key)

    if node.op in ALLOWED_LOGIC_OPS:
        if node.op in {"all", "any"}:
            if not node.children:
                _raise_rule_error(
                    f"逻辑组合「{_op_label(node.op)}」必须包含至少一个子条件"
                )
            if node.child is not None:
                _raise_rule_error(
                    f"逻辑组合「{_op_label(node.op)}」应使用子条件列表，不能填写单一子条件"
                )
            for child in node.children:
                _validate_condition_node(
                    child,
                    field_map=field_map,
                    source_keys=source_keys,
                    seen_condition_keys=seen_condition_keys,
                    credit_param_sets=credit_param_sets,
                )
        else:
            if node.child is None:
                _raise_rule_error("逻辑组合「不满足」必须包含单一子条件")
            if node.children:
                _raise_rule_error("逻辑组合「不满足」不能同时配置多个子条件")
            _validate_condition_node(
                node.child,
                field_map=field_map,
                source_keys=source_keys,
                seen_condition_keys=seen_condition_keys,
                credit_param_sets=credit_param_sets,
            )
        return

    if node.op not in ALLOWED_LEAF_OPS:
        _raise_rule_error(f"不支持的核对条件类型：{node.op}")

    if not node.condition_key or not node.label:
        _raise_rule_error(
            f"单项核对条件「{_op_label(node.op)}」必须填写条件标识与条件名称"
        )

    if node.op == "manual_review":
        if node.field is not None and node.field not in field_map:
            _raise_rule_error(f"{condition_context}引用了未定义的表单项：{node.field}")
        return

    if node.op == "credit_floor_met":
        missing_params = [k for k in CREDIT_FLOOR_REQUIRED_PARAMS if k not in node.params]
        if missing_params:
            _raise_rule_error(
                f"{condition_context}缺少必要参数：{'、'.join(missing_params)}"
            )
        for param_name, field_key in node.params.items():
            if param_name not in CREDIT_FLOOR_REQUIRED_PARAMS:
                _raise_rule_error(
                    f"{condition_context}包含未识别参数：{param_name}"
                )
            if field_key not in field_map:
                _raise_rule_error(
                    f"{condition_context}引用了未定义的表单项：{field_key}"
                )
        credit_param_sets.append(dict(node.params))
        return

    if not node.field or node.field not in field_map:
        _raise_rule_error(f"{condition_context}引用了未定义的表单项：{node.field}")
    if node.op == "in" and not isinstance(node.value, list):
        _raise_rule_error(f"{condition_context}的属于判断要求填写多个可选值")
    if node.op in {"gte", "lte"}:
        try:
            Decimal(str(node.value))
        except (InvalidOperation, ValueError, TypeError) as exc:
            _raise_rule_error(f"{condition_context}的上下限判断要求填写数值")
            raise exc


def _to_decimal(value: Any, *, field_label: str, field_key: str) -> Decimal:
    if isinstance(value, bool):
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field_label}」必须为数值",
            detail=[{"field": field_key, "message": "不能传入布尔值"}],
        )
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field_label}」必须为合法数字",
            detail=[{"field": field_key, "message": "必须为合法数字"}],
        ) from exc
    if not dec.is_finite():
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field_label}」数值无效",
            detail=[{"field": field_key, "message": "不能为无穷大或 NaN"}],
        )
    if dec != 0 and (
        abs(dec.adjusted()) > MAX_DECIMAL_ADJUSTED
        or len(dec.as_tuple().digits) > MAX_DECIMAL_DIGITS
    ):
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field_label}」数值超出允许范围",
            detail=[{"field": field_key, "message": "数值量级或位数超出允许范围"}],
        )
    return dec


def _find_credit_param_sets(node: ConditionNode) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if node.op == "credit_floor_met":
        found.append(dict(node.params))
    for child in node.children:
        found.extend(_find_credit_param_sets(child))
    if node.child is not None:
        found.extend(_find_credit_param_sets(node.child))
    return found


def validate_user_input(
    input_schema: RuleInputSchema,
    expression: ConditionNode,
    raw_input: dict[str, Any],
    *,
    rule_key: str | None = None,
) -> dict[str, Any]:
    """严格校验学生填写条件，区分 False / 0 / None，拦截非法与矛盾数据。"""

    if not isinstance(raw_input, dict):
        raise AppError(422, "INVALID_INPUT", "填写内容格式不正确")

    field_map = {field.key: field for field in input_schema.fields}
    unknown = [key for key in raw_input if key not in field_map]
    if unknown:
        raise AppError(
            422,
            "INVALID_INPUT",
            f"存在未定义的填写项：{'、'.join(unknown)}",
            detail=[{"field": key, "message": "不允许的字段"} for key in unknown],
        )

    normalized: dict[str, Any] = {}
    for field in input_schema.fields:
        if field.key not in raw_input:
            normalized[field.key] = None
            continue
        raw_val = raw_input[field.key]
        if raw_val is None or (isinstance(raw_val, str) and raw_val.strip() == ""):
            normalized[field.key] = None
            continue

        if field.type == "boolean":
            if not isinstance(raw_val, bool):
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」必须为布尔值",
                    detail=[{"field": field.key, "message": "必须为布尔值"}],
                )
            normalized[field.key] = raw_val
        elif field.type == "select":
            allowed_values = [opt.value for opt in field.options]
            if isinstance(raw_val, bool) or raw_val not in allowed_values:
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」取值不在允许范围内",
                    detail=[{"field": field.key, "message": "取值不在允许范围内"}],
                )
            normalized[field.key] = raw_val
        elif field.type == "integer":
            if isinstance(raw_val, bool) or not isinstance(raw_val, int):
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」必须为整数",
                    detail=[{"field": field.key, "message": "必须为整数"}],
                )
            dec = _to_decimal(raw_val, field_label=field.label, field_key=field.key)
            _check_numeric_bounds(field, dec)
            normalized[field.key] = raw_val
        elif field.type == "number":
            dec = _to_decimal(raw_val, field_label=field.label, field_key=field.key)
            _check_numeric_bounds(field, dec)
            normalized[field.key] = str(dec)
        elif field.type == "date":
            if not isinstance(raw_val, str):
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」必须为有效日期（YYYY-MM-DD）",
                    detail=[{"field": field.key, "message": "必须为有效日期（YYYY-MM-DD）"}],
                )
            try:
                parsed_date = date.fromisoformat(raw_val.strip())
            except ValueError as exc:
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」必须为有效日期（YYYY-MM-DD）",
                    detail=[{"field": field.key, "message": "必须为有效日期（YYYY-MM-DD）"}],
                ) from exc
            normalized[field.key] = parsed_date.isoformat()
        else:
            if not isinstance(raw_val, str):
                raise AppError(
                    422,
                    "INVALID_INPUT",
                    f"字段「{field.label}」必须为文本",
                    detail=[{"field": field.key, "message": "必须为字符串"}],
                )
            normalized[field.key] = raw_val.strip()

    for params in _find_credit_param_sets(expression):
        validate_credit_params(params, normalized, field_map)

    if rule_key == "work_study" or (
        rule_key is None and "semester_max" in field_map and "total_failed" in field_map
    ):
        _validate_work_study_consistency(normalized)

    return normalized


def _validate_work_study_consistency(normalized: dict[str, Any]) -> None:
    """校验勤工助学单学期最高不及格门数不得大于在校累计不及格门数。"""

    semester_max = normalized.get("semester_max")
    total_failed = normalized.get("total_failed")
    if (
        isinstance(semester_max, int)
        and not isinstance(semester_max, bool)
        and isinstance(total_failed, int)
        and not isinstance(total_failed, bool)
        and semester_max > total_failed
    ):
        raise AppError(
            422,
            "INVALID_INPUT",
            "单学期最高不及格门数不能大于在校累计不及格门数",
            detail=[
                {
                    "field": "semester_max",
                    "message": "单学期最高不及格门数不能大于在校累计不及格门数",
                }
            ],
        )


def _check_numeric_bounds(field: InputFieldSpec, value: Decimal) -> None:
    if field.min_value is not None and value < Decimal(str(field.min_value)):
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field.label}」不能小于 {field.min_value}",
            detail=[{"field": field.key, "message": f"不能小于 {field.min_value}"}],
        )
    if field.max_value is not None and value > Decimal(str(field.max_value)):
        raise AppError(
            422,
            "INVALID_INPUT",
            f"字段「{field.label}」不能大于 {field.max_value}",
            detail=[{"field": field.key, "message": f"不能大于 {field.max_value}"}],
        )


def validate_credit_params(
    params: dict[str, str],
    normalized: dict[str, Any],
    field_map: dict[str, InputFieldSpec],
) -> None:
    """校验学分公式 C*(L-K+1) >= T-P 的跨字段一致性。"""

    def _dec(param: str) -> Decimal | None:
        key = params[param]
        val = normalized.get(key)
        if val is None:
            return None
        return _to_decimal(val, field_label=field_map[key].label, field_key=key)

    c_val = _dec("C")
    t_val = _dec("T")
    p_val = _dec("P")
    l_val = _dec("L")
    k_val = _dec("K")

    if t_val is not None and t_val <= 0:
        raise AppError(422, "INVALID_CREDIT_INPUT", "培养计划规定总学分必须大于 0")
    if p_val is not None and p_val < 0:
        raise AppError(422, "INVALID_CREDIT_INPUT", "已修课程学分数不能为负数")
    if c_val is not None and c_val < 0:
        raise AppError(422, "INVALID_CREDIT_INPUT", "参评学年修读学分数不能为负数")
    if l_val is not None and l_val < 1:
        raise AppError(422, "INVALID_CREDIT_INPUT", "基本学制学年数不能小于 1")
    if k_val is not None and k_val < 1:
        raise AppError(422, "INVALID_CREDIT_INPUT", "参评学年序号 K 不能小于 1")
    if k_val is not None and l_val is not None and k_val > l_val:
        raise AppError(
            422,
            "INVALID_CREDIT_INPUT",
            "参评学年序号 K 不能大于基本学制学年数",
        )
    if p_val is not None and t_val is not None and p_val > t_val:
        raise AppError(
            422,
            "INVALID_CREDIT_INPUT",
            "前 (K-1) 学年已修课程学分不能超过培养计划规定总学分",
        )
