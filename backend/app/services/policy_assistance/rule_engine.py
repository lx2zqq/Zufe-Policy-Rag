"""确定性规则求值引擎（禁止动态代码执行与大模型参与计算）。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, Overflow
from typing import Any

from app.core.errors import AppError
from app.services.policy_assistance.schemas import (
    AdvisoryNoteOut,
    ConditionNode,
    ConflictDetail,
    EngineEvaluationOutput,
    EvaluatedConditionItem,
    RecommendedActionItem,
    RuleActionsSpec,
    RuleInputSchema,
    RuleSourceSpec,
    VisibilityPredicate,
)

DEFAULT_EXPLANATIONS = {
    "satisfied": "已核对，符合该项条件。",
    "unsatisfied": "不符合该项条件，请对照依据条款核实。",
    "missing": "该项条件尚未填写。",
    "needs_review": "该项存在规则口径差异或需人工核实，请按依据指引联系学院或教务处确认。",
    "not_applicable": "当前所选情形不涉及该项条件。",
}

DEFAULT_SUMMARY_TEMPLATES = {
    "satisfied": "已核对的公开可计算条件均符合规则要求，请按提示准备材料并关注学校正式通知与审批。",
    "unsatisfied": "存在未通过的公开政策条件，请查看未通过项说明与依据条款。",
    "incomplete": "仍有条件未填写，补全后可查看完整核对结果。",
    "needs_review": "存在口径差异或需人工核实情形，请先对照依据说明联系学院或相关部门确认。",
}


def _predicates_match(
    predicates: list[VisibilityPredicate],
    input_data: dict[str, Any],
) -> bool:
    for pred in predicates:
        actual = input_data.get(pred.field)
        if actual is None:
            return False
        if pred.op == "eq" and actual != pred.value:
            return False
        if pred.op == "neq" and actual == pred.value:
            return False
        if pred.op == "in" and actual not in pred.value:
            return False
    return True


def _compare_numeric(actual: Any, expected: Any, op: str) -> bool:
    actual_dec = Decimal(str(actual))
    expected_dec = Decimal(str(expected))
    if op == "gte":
        return actual_dec >= expected_dec
    if op == "lte":
        return actual_dec <= expected_dec
    return False


def _evaluate_credit_floor(
    params: dict[str, str],
    input_data: dict[str, Any],
) -> tuple[str, dict[str, Any], dict[str, Any], str | None]:
    raw_values = {param: input_data.get(field_key) for param, field_key in params.items()}
    if any(value is None for value in raw_values.values()):
        return "missing", raw_values, {"formula": "C * (L - K + 1) >= T - P"}, None

    try:
        c_val = Decimal(str(raw_values["C"]))
        t_val = Decimal(str(raw_values["T"]))
        p_val = Decimal(str(raw_values["P"]))
        l_val = Decimal(str(raw_values["L"]))
        k_val = Decimal(str(raw_values["K"]))
        if not all(
            value.is_finite() for value in (c_val, t_val, p_val, l_val, k_val)
        ):
            raise InvalidOperation
        remaining_years = l_val - k_val + Decimal("1")
        if remaining_years <= 0 or t_val <= 0 or p_val < 0 or c_val < 0 or p_val > t_val:
            raise AppError(422, "INVALID_CREDIT_INPUT", "学分公式参数不合法")

        lhs = c_val * remaining_years
        rhs = t_val - p_val
        required_n = (rhs / remaining_years).quantize(Decimal("0.01"))
    except (InvalidOperation, Overflow, ValueError, TypeError) as exc:
        raise AppError(422, "INVALID_CREDIT_INPUT", "学分公式参数不合法") from exc
    satisfied = lhs >= rhs
    status = "satisfied" if satisfied else "unsatisfied"

    detail_msg = (
        f"第 {k_val} 学年修读学分 C={c_val}，按剩余学年 {remaining_years} 年计算："
        f"N = ({t_val} - {p_val}) ÷ {remaining_years} ≈ {required_n} 学分"
        f"（精确等价校验：C×(L-K+1)={lhs} {'≥' if satisfied else '<'} T-P={rhs}）。"
    )
    return (
        status,
        {**raw_values, "lhs": str(lhs), "rhs": str(rhs)},
        {"formula": "C * (L - K + 1) >= T - P", "required_floor_approx": str(required_n)},
        detail_msg,
    )


def _node_explanation(
    node: ConditionNode,
    status: str,
    override_msg: str | None = None,
) -> str:
    if override_msg:
        template = node.explanations.get(status)
        if template:
            return f"{template} {override_msg}"
        return override_msg
    return node.explanations.get(status) or DEFAULT_EXPLANATIONS.get(status, "")


def _mark_subtree_not_applicable(
    node: ConditionNode,
    collected_items: list[EvaluatedConditionItem],
) -> None:
    if node.op in {"all", "any"}:
        if node.record_item and node.condition_key and node.label:
            collected_items.append(
                EvaluatedConditionItem(
                    condition_key=node.condition_key,
                    label=node.label,
                    status="not_applicable",
                    actual_value=None,
                    expected_value=node.value,
                    source_keys=list(node.source_keys),
                    explanation=_node_explanation(node, "not_applicable"),
                    sort_order=node.sort_order,
                )
            )
        for child in node.children:
            _mark_subtree_not_applicable(child, collected_items)
        return
    if node.op == "not" and node.child is not None:
        _mark_subtree_not_applicable(node.child, collected_items)
        return

    if node.record_item is not False and node.condition_key and node.label:
        collected_items.append(
            EvaluatedConditionItem(
                condition_key=node.condition_key,
                label=node.label,
                status="not_applicable",
                actual_value=None,
                expected_value=node.value,
                source_keys=list(node.source_keys),
                explanation=_node_explanation(node, "not_applicable"),
                sort_order=node.sort_order,
            )
        )


def _combine_all(statuses: list[str]) -> str:
    active = [status for status in statuses if status != "not_applicable"]
    if not active:
        return "not_applicable"
    if "unsatisfied" in active:
        return "unsatisfied"
    if "needs_review" in active:
        return "needs_review"
    if "missing" in active:
        return "missing"
    return "satisfied"


def _combine_any(statuses: list[str]) -> str:
    active = [status for status in statuses if status != "not_applicable"]
    if not active:
        return "not_applicable"
    if "satisfied" in active:
        return "satisfied"
    if "needs_review" in active:
        return "needs_review"
    if "missing" in active:
        return "missing"
    return "unsatisfied"


def _invert_status(status: str) -> str:
    if status == "satisfied":
        return "unsatisfied"
    if status == "unsatisfied":
        return "satisfied"
    return status


def _eval_node(
    node: ConditionNode,
    input_data: dict[str, Any],
    sources_by_key: dict[str, RuleSourceSpec],
    collected_items: list[EvaluatedConditionItem],
    missing_fields: list[str],
    conflicts: list[ConflictDetail],
) -> str:
    if node.when and not _predicates_match(node.when, input_data):
        _mark_subtree_not_applicable(node, collected_items)
        return "not_applicable"

    if node.op == "all":
        child_statuses = [
            _eval_node(
                child,
                input_data,
                sources_by_key,
                collected_items,
                missing_fields,
                conflicts,
            )
            for child in node.children
        ]
        status = _combine_all(child_statuses)
        if node.record_item and node.condition_key and node.label:
            collected_items.append(
                EvaluatedConditionItem(
                    condition_key=node.condition_key,
                    label=node.label,
                    status=status,
                    source_keys=list(node.source_keys),
                    explanation=_node_explanation(node, status),
                    sort_order=node.sort_order,
                )
            )
        return status

    if node.op == "any":
        branch_results: list[
            tuple[str, list[EvaluatedConditionItem], list[str], list[ConflictDetail]]
        ] = []
        for child in node.children:
            branch_items: list[EvaluatedConditionItem] = []
            branch_missing: list[str] = []
            branch_conflicts: list[ConflictDetail] = []
            child_status = _eval_node(
                child,
                input_data,
                sources_by_key,
                branch_items,
                branch_missing,
                branch_conflicts,
            )
            branch_results.append(
                (child_status, branch_items, branch_missing, branch_conflicts)
            )
        child_statuses = [item[0] for item in branch_results]
        status = _combine_any(child_statuses)
        selected = (
            [item for item in branch_results if item[0] == "satisfied"]
            if "satisfied" in child_statuses
            else branch_results
        )
        for _, branch_items, branch_missing, branch_conflicts in selected:
            collected_items.extend(branch_items)
            for field_key in branch_missing:
                if field_key not in missing_fields:
                    missing_fields.append(field_key)
            conflicts.extend(branch_conflicts)
        if node.record_item and node.condition_key and node.label:
            collected_items.append(
                EvaluatedConditionItem(
                    condition_key=node.condition_key,
                    label=node.label,
                    status=status,
                    source_keys=list(node.source_keys),
                    explanation=_node_explanation(node, status),
                    sort_order=node.sort_order,
                )
            )
        return status

    if node.op == "not" and node.child is not None:
        inner_status = _eval_node(
            node.child,
            input_data,
            sources_by_key,
            collected_items,
            missing_fields,
            conflicts,
        )
        status = _invert_status(inner_status)
        if node.record_item and node.condition_key and node.label:
            collected_items.append(
                EvaluatedConditionItem(
                    condition_key=node.condition_key,
                    label=node.label,
                    status=status,
                    source_keys=list(node.source_keys),
                    explanation=_node_explanation(node, status),
                    sort_order=node.sort_order,
                )
            )
        return status

    # 叶子节点
    actual_val: Any = input_data.get(node.field) if node.field else None
    expected_val: Any = node.value
    override_msg: str | None = None

    if node.op == "manual_review":
        status = "needs_review"
    elif node.op == "credit_floor_met":
        status, actual_val, expected_val, override_msg = _evaluate_credit_floor(
            node.params, input_data
        )
        if status == "missing":
            for field_key in node.params.values():
                if input_data.get(field_key) is None and field_key not in missing_fields:
                    missing_fields.append(field_key)
    else:
        assert node.field is not None
        if actual_val is None:
            status = "missing"
            if node.field not in missing_fields:
                missing_fields.append(node.field)
        elif node.op == "eq":
            status = "satisfied" if actual_val == expected_val else "unsatisfied"
        elif node.op == "in":
            status = "satisfied" if actual_val in expected_val else "unsatisfied"
        elif node.op in {"gte", "lte"}:
            status = (
                "satisfied"
                if _compare_numeric(actual_val, expected_val, node.op)
                else "unsatisfied"
            )
        else:  # pragma: no cover - validator 已限制算子白名单
            raise AppError(422, "INVALID_RULE_DEFINITION", f"未知算子：{node.op}")

    explanation = _node_explanation(node, status, override_msg=override_msg)

    if node.record_item is not False and node.condition_key and node.label:
        collected_items.append(
            EvaluatedConditionItem(
                condition_key=node.condition_key,
                label=node.label,
                status=status,
                actual_value=actual_val,
                expected_value=expected_val,
                source_keys=list(node.source_keys),
                explanation=explanation,
                sort_order=node.sort_order,
            )
        )

    if status == "needs_review" and node.conflict_source_keys and node.condition_key and node.label:
        conflict_sources = [
            sources_by_key[key]
            for key in node.conflict_source_keys
            if key in sources_by_key
        ]
        if conflict_sources:
            conflicts.append(
                ConflictDetail(
                    condition_key=node.condition_key,
                    label=node.label,
                    summary=explanation,
                    sources=conflict_sources,
                )
            )

    return status


def _branch_matches(
    branch_when_overall: list[str],
    branch_when_inputs: list[VisibilityPredicate],
    branch_when_conditions: dict[str, str],
    *,
    overall_status: str,
    input_data: dict[str, Any],
    item_status_map: dict[str, str],
) -> bool:
    if branch_when_overall and overall_status not in branch_when_overall:
        return False
    if branch_when_inputs and not _predicates_match(branch_when_inputs, input_data):
        return False
    for cond_key, expected_status in branch_when_conditions.items():
        if item_status_map.get(cond_key) != expected_status:
            return False
    return True


def evaluate_rule(
    *,
    input_schema: RuleInputSchema,
    expression: ConditionNode,
    sources: list[RuleSourceSpec],
    actions: RuleActionsSpec,
    normalized_input: dict[str, Any],
) -> EngineEvaluationOutput:
    """执行确定性规则树评估，产出逐项结论、冲突来源、缺失字段与推荐办理清单。"""

    del input_schema  # 已在校验阶段完成强校验
    sources_by_key = {src.source_key: src for src in sources}
    collected_items: list[EvaluatedConditionItem] = []
    missing_fields: list[str] = []
    conflicts: list[ConflictDetail] = []

    root_status = _eval_node(
        expression,
        normalized_input,
        sources_by_key,
        collected_items,
        missing_fields,
        conflicts,
    )
    overall_status = (
        "incomplete" if root_status in {"missing", "not_applicable"} else root_status
    )
    is_draft = overall_status == "incomplete" or bool(missing_fields)

    collected_items.sort(key=lambda item: (item.sort_order, item.condition_key))
    item_status_map = {item.condition_key: item.status for item in collected_items}

    recommended_map: dict[str, RecommendedActionItem] = {}
    notes_map: dict[str, AdvisoryNoteOut] = {
        note.note_key: AdvisoryNoteOut(
            note_key=note.note_key,
            title=note.title,
            content=note.content,
            source_keys=list(note.source_keys),
        )
        for note in actions.advisory_notes
    }
    branch_summary: str | None = None

    for branch in actions.branches:
        if not _branch_matches(
            branch.when_overall,
            branch.when_inputs,
            branch.when_conditions,
            overall_status=overall_status,
            input_data=normalized_input,
            item_status_map=item_status_map,
        ):
            continue
        if branch.summary:
            branch_summary = branch.summary
        for item in branch.items:
            if item.item_key not in recommended_map:
                recommended_map[item.item_key] = RecommendedActionItem(
                    item_key=item.item_key,
                    item_type=item.item_type,
                    label=item.label,
                    required=item.required,
                    source_keys=list(item.source_keys),
                    sort_order=item.sort_order,
                )
        for note in branch.advisory_notes:
            if note.note_key not in notes_map:
                notes_map[note.note_key] = AdvisoryNoteOut(
                    note_key=note.note_key,
                    title=note.title,
                    content=note.content,
                    source_keys=list(note.source_keys),
                )

    recommended_items = sorted(
        recommended_map.values(),
        key=lambda item: (item.sort_order, item.item_key),
    )
    summary = (
        branch_summary
        or actions.summary_templates.get(overall_status)
        or DEFAULT_SUMMARY_TEMPLATES[overall_status]
    )

    return EngineEvaluationOutput(
        overall_status=overall_status,
        is_draft=is_draft,
        result_summary=summary,
        items=collected_items,
        missing_fields=missing_fields,
        conflicts=conflicts,
        advisory_notes=list(notes_map.values()),
        recommended_items=recommended_items,
        normalized_input=normalized_input,
    )
