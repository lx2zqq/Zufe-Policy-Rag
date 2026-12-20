"""Phase 1 政策条件辅助核对与个人办理事项单元测试与集成测试。"""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models.assistance import (
    PersonalTask,
    PolicyEvaluation,
    PolicyEvaluationItem,
    PolicyRule,
)
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.policy_assistance.rule_engine import evaluate_rule
from app.services.policy_assistance.rule_validator import (
    validate_rule_definition,
    validate_user_input,
)
from app.services.policy_assistance.schemas import DISCLAIMER_TEXT, SELF_MANAGED_LABEL
from app.services.policy_assistance.seed_loader import (
    load_seed_payloads,
    seed_policy_rules,
)
from app.services.policy_assistance.task_service import (
    create_personal_task,
    create_task_from_evaluation,
)


@pytest_asyncio.fixture
async def assistance_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def assistance_client(
    assistance_db: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with assistance_db() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()


async def _seed_fixtures(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async with factory() as session:
        stu1 = User(
            username="stu_one",
            password_hash=hash_password("Pass123456"),
            role="student",
            grade="2024",
            student_type="本科生",
            is_active=True,
        )
        stu2 = User(
            username="stu_two",
            password_hash=hash_password("Pass123456"),
            role="student",
            grade="2023",
            student_type="研究生",
            is_active=True,
        )
        session.add_all([stu1, stu2])
        await session.flush()

        qa_s1 = QaSession(user_id=stu1.id, title="缓考咨询")
        qa_s2 = QaSession(user_id=stu2.id, title="他人咨询")
        session.add_all([qa_s1, qa_s2])
        await session.flush()

        qa_r1 = QaRecord(session_id=qa_s1.id, question="缓考怎么申请", answer="考前申请")
        qa_r2 = QaRecord(session_id=qa_s2.id, question="他人问题", answer="他人回答")
        session.add_all([qa_r1, qa_r2])

        doc_311 = PolicyDocument(
            title="浙江财经大学本科生课程考核管理办法",
            doc_number="浙财大〔2026〕311号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26-311.pdf",
            status="effective",
            content_hash="hash_311_effective",
        )
        doc_223 = PolicyDocument(
            title="浙江财经大学研究生课程教学管理办法",
            doc_number="浙财大〔2026〕223号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26233.pdf",
            status="effective",
            content_hash="hash_223_effective",
        )
        session.add_all([doc_311, doc_223])
        await session.flush()

        session.add_all(
            [
                PolicyChunk(
                    document_id=doc_311.id,
                    clause_number="第二十八条",
                    content="第二十八条 因病住院、急诊留院观察者（需提供校医院或二级甲等以上医院证明材料）……",
                    chunk_index=0,
                ),
                PolicyChunk(
                    document_id=doc_311.id,
                    clause_number="第三十条",
                    content="第三十条 除尔雅、标注不参与缓补考等特殊课程外，所有课程由学校统一组织缓补考。",
                    chunk_index=1,
                ),
                PolicyChunk(
                    document_id=doc_223.id,
                    clause_number="第三十条",
                    content="第三十条 研究生因特殊原因不能按时应考的，须事先办理缓考申请……",
                    chunk_index=0,
                ),
                PolicyChunk(
                    document_id=doc_223.id,
                    clause_number="第三十八条",
                    content="第三十八条 本办法适用于全日制研究生课程教学管理，非全日制研究生课程教学可参照执行。",
                    chunk_index=1,
                ),
            ]
        )

        notice_7136 = NoticeSnapshot(
            title="缓考申请注意事项",
            source_portal="jwc",
            notice_type="guide",
            source_url="https://jwc.zufe.edu.cn/info/1051/7136.htm",
            content="身体原因需提供三甲医院医学诊断证明书（病假条）……",
            is_expired=False,
        )
        checklist = ProcessChecklist(
            process_name="缓考申请",
            category="教学事务",
            steps_json={"steps": ["考前登录教务系统申请"], "materials": "诊断证明"},
        )
        session.add_all([notice_7136, checklist])
        await session.commit()

        seed_res = await seed_policy_rules(session, dry_run=False, activate=True)
        defer_report = next(
            item for item in seed_res.items if item.rule_key == "defer_exam"
        )
        assert not defer_report.unbound_sources
        assert defer_report.status == "active"

        return {
            "stu1_id": stu1.id,
            "stu2_id": stu2.id,
            "stu1_token": create_access_token(str(stu1.id), stu1.role)[0],
            "stu2_token": create_access_token(str(stu2.id), stu2.role)[0],
            "qa_r1_id": qa_r1.id,
            "qa_r2_id": qa_r2.id,
            "doc_311_id": doc_311.id,
            "notice_7136_id": notice_7136.id,
            "checklist_id": checklist.id,
        }


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_rule_engine_operators_decimal_and_tristate() -> None:
    input_schema_json = {
        "fields": [
            {"key": "flag", "label": "布尔标记", "type": "boolean"},
            {"key": "score", "label": "最低分", "type": "number"},
            {"key": "rank", "label": "排名", "type": "number"},
            {"key": "c_val", "label": "学年学分", "type": "number"},
            {"key": "t_val", "label": "总学分", "type": "number"},
            {"key": "p_val", "label": "已修学分", "type": "number"},
            {"key": "l_val", "label": "学制", "type": "integer"},
            {"key": "k_val", "label": "学年K", "type": "integer"},
        ]
    }
    sources_json = [
        {
            "source_key": "s1",
            "kind": "policy",
            "title": "测试办法",
            "excerpt": "测试摘录",
        }
    ]
    expression_json = {
        "op": "all",
        "children": [
            {
                "op": "not",
                "condition_key": "not_flag",
                "label": "排除项为否",
                "record_item": True,
                "child": {
                    "op": "eq",
                    "condition_key": "flag_inner",
                    "label": "内部",
                    "field": "flag",
                    "value": True,
                    "record_item": False,
                },
            },
            {
                "op": "gte",
                "condition_key": "score_min",
                "label": "单科最低分",
                "field": "score",
                "value": 75,
            },
            {
                "op": "lte",
                "condition_key": "rank_max",
                "label": "排名上限",
                "field": "rank",
                "value": 10,
            },
            {
                "op": "credit_floor_met",
                "condition_key": "credit_floor",
                "label": "修读学分下限",
                "params": {
                    "C": "c_val",
                    "T": "t_val",
                    "P": "p_val",
                    "L": "l_val",
                    "K": "k_val",
                },
                "source_keys": ["s1"],
            },
        ],
    }
    schema, expr, srcs, actions = validate_rule_definition(
        input_schema_json, expression_json, sources_json, {}
    )

    # 精确小数测试：T=160, P=40, L=4, K=2 -> 剩余 3 年，要求 (160-40)/3 = 40；
    # 取 T=160, P=0, L=3, K=1 -> 160/3 = 53.3333...；C=53.33 应严格不满足，53.34 应满足。
    norm_fail = validate_user_input(
        schema,
        expr,
        {
            "flag": False,
            "score": 75,
            "rank": 0,  # 0 必须被视为有效值而非 missing
            "c_val": "53.33",
            "t_val": 160,
            "p_val": 0,
            "l_val": 3,
            "k_val": 1,
        },
    )
    out_fail = evaluate_rule(
        input_schema=schema,
        expression=expr,
        sources=srcs,
        actions=actions,
        normalized_input=norm_fail,
    )
    assert out_fail.overall_status == "unsatisfied"
    items_map = {item.condition_key: item for item in out_fail.items}
    assert items_map["not_flag"].status == "satisfied"  # flag=False 取反后为 satisfied
    assert items_map["rank_max"].status == "satisfied"  # 0 <= 10 为 satisfied
    assert items_map["credit_floor"].status == "unsatisfied"

    norm_pass = validate_user_input(
        schema,
        expr,
        {
            "flag": False,
            "score": 75,
            "rank": 10,
            "c_val": "53.34",
            "t_val": 160,
            "p_val": 0,
            "l_val": 3,
            "k_val": 1,
        },
    )
    out_pass = evaluate_rule(
        input_schema=schema,
        expression=expr,
        sources=srcs,
        actions=actions,
        normalized_input=norm_pass,
    )
    assert out_pass.overall_status == "satisfied"

    # None 不得默认成 0 或 False
    norm_missing = validate_user_input(schema, expr, {})
    out_missing = evaluate_rule(
        input_schema=schema,
        expression=expr,
        sources=srcs,
        actions=actions,
        normalized_input=norm_missing,
    )
    assert out_missing.overall_status == "incomplete"
    assert set(out_missing.missing_fields) >= {"score", "rank", "c_val"}

    # 矛盾学分输入应报 422
    with pytest.raises(AppError) as exc_info:
        validate_user_input(
            schema,
            expr,
            {"t_val": 100, "p_val": 120, "l_val": 4, "k_val": 2, "c_val": 20},
        )
    assert exc_info.value.status_code == 422


def test_rule_validator_rejects_disallowed_operator() -> None:
    with pytest.raises(AppError) as exc_info:
        validate_rule_definition(
            {"fields": [{"key": "x", "label": "X", "type": "number"}]},
            {
                "op": "eval_python",
                "condition_key": "bad",
                "label": "非法",
                "field": "x",
            },
            [],
            {},
        )
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_defer_exam_all_core_branches_and_auth_isolation(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)

    # 1. 匿名可读取场景目录，但不得访问 Schema / preview / evaluations / tasks
    anon_scenarios = await assistance_client.get("/api/v1/assistance/scenarios")
    assert anon_scenarios.status_code == 200
    assert [item["rule_key"] for item in anon_scenarios.json()] == ["defer_exam"]

    for method, url in (
        ("GET", "/api/v1/assistance/scenarios/defer_exam/schema"),
        ("POST", "/api/v1/assistance/preview"),
        ("GET", "/api/v1/assistance/evaluations"),
        ("GET", "/api/v1/me/tasks"),
    ):
        resp = await assistance_client.request(method, url, json={})
        assert resp.status_code == 401

    h1 = _auth_header(seeded["stu1_token"])
    h2 = _auth_header(seeded["stu2_token"])

    # 2. Schema 默认带入当前用户的 student_type
    schema_resp = await assistance_client.get(
        "/api/v1/assistance/scenarios/defer_exam/schema",
        headers=h1,
    )
    assert schema_resp.status_code == 200
    assert schema_resp.json()["user_defaults"]["student_type"] == "本科生"
    assert schema_resp.json()["disclaimer"] == DISCLAIMER_TEXT

    # 3. 正常医疗缓考（三甲医院）：satisfied + 推荐材料与步骤，无 eligible 字段
    ok_resp = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "medical",
                "medical_proof_level": "tertiary_hospital",
            },
        },
    )
    assert ok_resp.status_code == 200
    ok_data = ok_resp.json()
    assert "eligible" not in ok_data
    assert ok_data["disclaimer"] == DISCLAIMER_TEXT
    assert ok_data["overall_status"] == "satisfied"
    assert ok_data["missing_fields"] == []
    assert any(
        item["item_key"] == "defer_mat_tertiary_cert"
        for item in ok_data["recommended_items"]
    )
    # 未走到的分支条件为 not_applicable，不会追问 has_org_proof
    item_status = {i["condition_key"]: i["status"] for i in ok_data["items"]}
    assert item_status["school_event_proof"] == "not_applicable"

    # 4. 二甲医院证明：触发口径冲突，进入 needs_review 并返回双来源
    conflict_resp = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "medical",
                "medical_proof_level": "secondary_a_hospital",
            },
        },
    )
    assert conflict_resp.status_code == 200
    conflict_data = conflict_resp.json()
    assert conflict_data["overall_status"] == "needs_review"
    assert len(conflict_data["conflicts"]) == 1
    conflict_sources = {s["source_key"] for s in conflict_data["conflicts"][0]["sources"]}
    assert conflict_sources == {"doc_311_art28", "notice_7136"}

    # 5. 已开考且未申请未到场：unsatisfied + 旷考风险提示，生成核查清单而非申请步骤
    truancy_resp = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "started_without_application",
            },
        },
    )
    assert truancy_resp.status_code == 200
    truancy_data = truancy_resp.json()
    assert truancy_data["overall_status"] == "unsatisfied"
    truancy_item_keys = {
        item["item_key"] for item in truancy_data["recommended_items"]
    }
    assert "defer_ug_verify_truancy_risk" in truancy_item_keys
    assert "defer_step_portal_apply" not in truancy_item_keys
    assert any(
        "旷考" in item["explanation"]
        for item in truancy_data["items"]
        if item["condition_key"] == "exam_timing_valid"
    )

    # 6. 考试时间冲突：needs_review
    exam_conflict_resp = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "exam_conflict",
            },
        },
    )
    assert exam_conflict_resp.status_code == 200
    assert exam_conflict_resp.json()["overall_status"] == "needs_review"

    # 7. 未完成输入：仅提示当前可见缺失字段
    incomplete_resp = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
            },
        },
    )
    assert incomplete_resp.status_code == 200
    incomplete_data = incomplete_resp.json()
    assert incomplete_data["overall_status"] == "incomplete"
    assert incomplete_data["missing_fields"] == ["exam_timing"]

    # 8. 保存报告 + qa_record_id 归属校验
    bad_qa_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "qa_record_id": seeded["qa_r2_id"],  # 属于 stu2
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "medical",
                "medical_proof_level": "tertiary_hospital",
            },
        },
    )
    assert bad_qa_resp.status_code == 404

    save_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "qa_record_id": seeded["qa_r1_id"],
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "medical",
                "medical_proof_level": "tertiary_hospital",
            },
        },
    )
    assert save_resp.status_code == 200
    eval_id = save_resp.json()["id"]
    assert save_resp.json()["qa_record_id"] == seeded["qa_r1_id"]

    # 跨用户读取/删除报告返回 404
    assert (
        await assistance_client.get(
            f"/api/v1/assistance/evaluations/{eval_id}", headers=h2
        )
    ).status_code == 404
    assert (
        await assistance_client.delete(
            f"/api/v1/assistance/evaluations/{eval_id}", headers=h2
        )
    ).status_code == 404

    # 9. 幂等生成个人事项 + 子项勾选持久化 + 跨用户隔离
    t1 = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": eval_id},
    )
    t2 = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": eval_id},
    )
    assert t1.status_code == 200
    assert t2.status_code == 200
    assert t1.json()["id"] == t2.json()["id"]
    assert t1.json()["management_mode"] == SELF_MANAGED_LABEL
    task_id = t1.json()["id"]
    first_item_id = t1.json()["items"][0]["id"]

    # 跨用户操作任务返回 404
    assert (
        await assistance_client.get(f"/api/v1/me/tasks/{task_id}", headers=h2)
    ).status_code == 404
    assert (
        await assistance_client.patch(
            f"/api/v1/me/tasks/{task_id}/items/{first_item_id}",
            headers=h2,
            json={"status": "done"},
        )
    ).status_code == 404

    # 本人勾选子项并刷新持久化
    patch_item = await assistance_client.patch(
        f"/api/v1/me/tasks/{task_id}/items/{first_item_id}",
        headers=h1,
        json={"status": "done"},
    )
    assert patch_item.status_code == 200
    assert patch_item.json()["progress"]["done"] == 1

    patch_task = await assistance_client.patch(
        f"/api/v1/me/tasks/{task_id}",
        headers=h1,
        json={"status": "preparing"},
    )
    assert patch_task.status_code == 200
    assert patch_task.json()["status"] == "preparing"

    fetched_task = await assistance_client.get(
        f"/api/v1/me/tasks/{task_id}",
        headers=h1,
    )
    assert fetched_task.status_code == 200
    assert fetched_task.json()["progress"]["done"] == 1
    assert fetched_task.json()["status"] == "preparing"


@pytest.mark.asyncio
async def test_snapshot_immutability_and_source_drift_blocks_new_checks(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    save_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "school_event",
                "has_org_proof": True,
            },
        },
    )
    assert save_resp.status_code == 200
    eval_id = save_resp.json()["id"]
    original_title = save_resp.json()["title"]

    # 修改规则标题与状态：历史快照不得变化；文档废止后规则自动进入 needs_review 并阻断新核对
    async with assistance_db() as session:
        rule = await session.scalar(
            select(PolicyRule).where(PolicyRule.rule_key == "defer_exam")
        )
        assert rule is not None
        rule.title = "管理员修改后的新标题"
        doc = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc is not None
        doc.status = "repealed"
        await session.commit()

    # 新试算应被 409 阻断，且规则自动转为 needs_review
    blocked = await assistance_client.post(
        "/api/v1/assistance/preview",
        headers=h1,
        json={"rule_key": "defer_exam", "inputs": {}},
    )
    assert blocked.status_code == 409

    async with assistance_db() as session:
        rule_after = await session.scalar(
            select(PolicyRule).where(PolicyRule.rule_key == "defer_exam")
        )
        assert rule_after is not None
        assert rule_after.status == "needs_review"

    # 历史报告仍保留旧快照，并提示 source_changed=True
    history = await assistance_client.get(
        f"/api/v1/assistance/evaluations/{eval_id}",
        headers=h1,
    )
    assert history.status_code == 200
    history_data = history.json()
    assert history_data["title"] == original_title
    assert history_data["source_changed"] is True
    assert history_data["source_change_notice"] == "依据已变更，请重新核对"


@pytest.mark.asyncio
async def test_partial_unique_indexes_and_seed_idempotency(
    assistance_db: async_sessionmaker[AsyncSession],
) -> None:
    seeded = await _seed_fixtures(assistance_db)

    async with assistance_db() as session:
        # 幂等重跑 seed_policy_rules 应全部 skipped
        rerun = await seed_policy_rules(session, dry_run=False, activate=True)
        assert all(item.action == "skipped" for item in rerun.items)

        # 同 rule_key 不允许存在两条 active 记录
        payload = load_seed_payloads()[0]
        dup_rule = PolicyRule(
            rule_key="defer_exam",
            revision=2,
            title="重复激活测试",
            scenario="defer_exam",
            input_schema_json=payload["input_schema"],
            expression_json=payload["expression"],
            sources_json=payload["sources"],
            actions_json=payload["actions"],
            status="active",
        )
        session.add(dup_rule)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

        # 同用户同 source_evaluation_id 不允许存在两条 personal_tasks
        ev = PolicyEvaluation(
            user_id=seeded["stu1_id"],
            rule_id=(
                await session.scalar(
                    select(PolicyRule.id).where(PolicyRule.rule_key == "defer_exam")
                )
            ),
            overall_status="satisfied",
            result_summary="ok",
        )
        session.add(ev)
        await session.flush()

        session.add(
            PersonalTask(
                user_id=seeded["stu1_id"],
                process_name="任务1",
                source_evaluation_id=ev.id,
            )
        )
        await session.flush()
        session.add(
            PersonalTask(
                user_id=seeded["stu1_id"],
                process_name="任务2",
                source_evaluation_id=ev.id,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


def test_alembic_0006_upgrade_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_phase1.db"
    backend_dir = Path(__file__).resolve().parents[1]
    migration_path = backend_dir / "alembic" / "versions" / "0006_policy_assistance.py"
    spec = importlib.util.spec_from_file_location("migration_0006", migration_path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    sync_engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(
        sync_engine,
        tables=[
            User.__table__,
            ProcessChecklist.__table__,
            QaSession.__table__,
            QaRecord.__table__,
        ],
    )
    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.upgrade()

    tables_after_up = set(inspect(sync_engine).get_table_names())
    assert {
        "policy_rules",
        "policy_evaluations",
        "policy_evaluation_items",
        "personal_tasks",
        "personal_task_items",
    } <= tables_after_up

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            migration.downgrade()

    tables_after_down = set(inspect(sync_engine).get_table_names())
    assert "policy_rules" not in tables_after_down
    assert "personal_task_items" not in tables_after_down
    sync_engine.dispose()


@pytest.mark.asyncio
async def test_create_task_rejects_incomplete_evaluation_and_reuses_completed(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    # 1. 暂存未填完的核对进度 -> 禁止生成办理事项（400），不得产生空壳事项
    incomplete_eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
            },
        },
    )
    assert incomplete_eval_resp.status_code == 200
    incomplete_eval_data = incomplete_eval_resp.json()
    assert incomplete_eval_data["overall_status"] == "incomplete"
    assert incomplete_eval_data["missing_fields"] == ["exam_timing"]

    rejected_incomplete = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": incomplete_eval_data["id"]},
    )
    assert rejected_incomplete.status_code == 400
    rejected_body = rejected_incomplete.json()
    assert rejected_body["code"] == "EVALUATION_INCOMPLETE"
    assert "请先补全所有必填条件后再生成办理事项" in rejected_body["message"]

    # 2. 即使 overall_status 非 incomplete，只要存在 status='missing' 子项也应拦截 400
    async with assistance_db() as session:
        rule_id = await session.scalar(
            select(PolicyRule.id).where(PolicyRule.rule_key == "defer_exam")
        )
        assert rule_id is not None
        partial_eval = PolicyEvaluation(
            user_id=seeded["stu1_id"],
            rule_id=rule_id,
            overall_status="unsatisfied",
            result_summary="前置不满足且存在未填项",
            rule_snapshot_json={"rule_key": "defer_exam", "title": "缓考核对"},
        )
        session.add(partial_eval)
        await session.flush()
        session.add(
            PolicyEvaluationItem(
                evaluation_id=partial_eval.id,
                condition_key="missing_cond",
                label="未填项条件",
                status="missing",
                explanation="尚未填写",
                sort_order=1,
            )
        )
        await session.commit()
        partial_eval_id = partial_eval.id

    rejected_missing_item = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": partial_eval_id},
    )
    assert rejected_missing_item.status_code == 400
    assert rejected_missing_item.json()["code"] == "EVALUATION_INCOMPLETE"

    async with assistance_db() as session:
        tasks_before = list(
            await session.scalars(
                select(PersonalTask).where(PersonalTask.user_id == seeded["stu1_id"])
            )
        )
        assert tasks_before == []

    # 3. 补全所有条件保存完整核对报告后，连续生成保持幂等防重
    complete_eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
                "defer_reason": "medical",
                "medical_proof_level": "tertiary_hospital",
            },
        },
    )
    assert complete_eval_resp.status_code == 200
    complete_eval_data = complete_eval_resp.json()
    assert complete_eval_data["overall_status"] == "satisfied"
    assert complete_eval_data["missing_fields"] == []
    complete_eval_id = complete_eval_data["id"]

    t1 = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": complete_eval_id},
    )
    t2 = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": complete_eval_id},
    )
    assert t1.status_code == 200
    assert t2.status_code == 200
    assert t1.json()["id"] == t2.json()["id"]

    async with assistance_db() as session:
        stu1 = await session.get(User, seeded["stu1_id"])
        assert stu1 is not None
        direct = await create_task_from_evaluation(
            session, user=stu1, evaluation_id=complete_eval_id
        )
        assert direct["id"] == t1.json()["id"]
        saved_tasks = list(
            await session.scalars(
                select(PersonalTask).where(
                    PersonalTask.user_id == seeded["stu1_id"],
                    PersonalTask.source_evaluation_id == complete_eval_id,
                )
            )
        )
        assert len(saved_tasks) == 1


@pytest.mark.asyncio
async def test_create_task_from_evaluation_adopts_only_direct_import_task(
    assistance_db: async_sessionmaker[AsyncSession],
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    async with assistance_db() as session:
        user = await session.get(User, seeded["stu1_id"])
        assert user is not None
        checklist = await session.get(ProcessChecklist, seeded["checklist_id"])
        assert checklist is not None
        rule = await session.scalar(
            select(PolicyRule).where(
                PolicyRule.rule_key == "defer_exam",
                PolicyRule.status == "active",
            )
        )
        assert rule is not None

        direct_task = await create_personal_task(
            session,
            user=user,
            source_process_id=checklist.id,
        )

        async def _add_evaluation(summary: str) -> PolicyEvaluation:
            evaluation = PolicyEvaluation(
                user_id=user.id,
                rule_id=rule.id,
                overall_status="satisfied",
                result_summary=summary,
                rule_snapshot_json={
                    "rule_key": "defer_exam",
                    "title": "缓考核对",
                    "scenario": "defer_exam",
                    "process_id": checklist.id,
                    "missing_fields": [],
                    "sources": [],
                    "recommended_items": [
                        {
                            "item_key": "eval_step",
                            "item_type": "step",
                            "label": "按核对报告办理",
                            "required": True,
                            "source_keys": [],
                            "sort_order": 10,
                        }
                    ],
                },
            )
            session.add(evaluation)
            await session.commit()
            return evaluation

        first_eval = await _add_evaluation("第一份核对")
        first_task = await create_task_from_evaluation(
            session,
            user=user,
            evaluation_id=first_eval.id,
        )
        # 直接导入的通用事项会被自动原地升级为核对生成事项。
        assert first_task["id"] == direct_task["id"]
        assert first_task["source_evaluation_id"] == first_eval.id
        assert first_task["source_process_id"] == checklist.id

        second_eval = await _add_evaluation("第二份核对")
        second_task = await create_task_from_evaluation(
            session,
            user=user,
            evaluation_id=second_eval.id,
        )
        # 已有核对生成事项不得被静默覆盖；未传 task_id 时新建独立事项。
        assert second_task["id"] != direct_task["id"]
        assert second_task["source_evaluation_id"] == second_eval.id
        assert second_task["source_process_id"] == checklist.id

        await session.refresh(first_eval)
        saved_tasks = list(
            await session.scalars(
                select(PersonalTask)
                .where(
                    PersonalTask.user_id == user.id,
                    PersonalTask.source_process_id == checklist.id,
                )
                .order_by(PersonalTask.id)
            )
        )
        assert len(saved_tasks) == 2
        assert saved_tasks[0].source_evaluation_id == first_eval.id
        assert saved_tasks[1].source_evaluation_id == second_eval.id


@pytest.mark.asyncio
async def test_save_evaluation_reuses_incomplete_draft_and_dedupes_completed(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    # 1. 连续两次暂存同一规则的未完成进度：只保留 1 条记录且内容原地更新
    draft1_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
            },
        },
    )
    assert draft1_resp.status_code == 200
    draft1 = draft1_resp.json()
    assert draft1["overall_status"] == "incomplete"
    assert draft1["missing_fields"] == ["exam_timing"]

    draft2_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "qa_record_id": seeded["qa_r1_id"],
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "before_exam",
            },
        },
    )
    assert draft2_resp.status_code == 200
    draft2 = draft2_resp.json()
    assert draft2["overall_status"] == "incomplete"
    assert draft2["id"] == draft1["id"]
    assert draft2["missing_fields"] == ["defer_reason"]
    assert draft2["qa_record_id"] == seeded["qa_r1_id"]
    assert draft2["input_json"]["exam_timing"] == "before_exam"

    async with assistance_db() as session:
        drafts = list(
            await session.scalars(
                select(PolicyEvaluation).where(
                    PolicyEvaluation.user_id == seeded["stu1_id"],
                    PolicyEvaluation.overall_status == "incomplete",
                )
            )
        )
        assert len(drafts) == 1
        draft_items = list(
            await session.scalars(
                select(PolicyEvaluationItem).where(
                    PolicyEvaluationItem.evaluation_id == draft1["id"]
                )
            )
        )
        assert len(draft_items) == len(draft2["items"])
        exam_item = next(
            item for item in draft_items if item.condition_key == "exam_timing_valid"
        )
        assert exam_item.status == "satisfied"

    # 2. 相同输入重复保存已完成核对报告：返回同一 id，不新增记录
    complete_payload = {
        "rule_key": "defer_exam",
        "inputs": {
            "student_type": "本科生",
            "course_category": "normal_final",
            "exam_timing": "before_exam",
            "defer_reason": "medical",
            "medical_proof_level": "tertiary_hospital",
        },
    }
    done1_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json=complete_payload,
    )
    done2_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json=complete_payload,
    )
    assert done1_resp.status_code == 200
    assert done2_resp.status_code == 200
    assert done1_resp.json()["overall_status"] == "satisfied"
    assert done1_resp.json()["id"] == done2_resp.json()["id"]
    assert len(done1_resp.json()["items"]) == len(done2_resp.json()["items"])

    async with assistance_db() as session:
        completed = list(
            await session.scalars(
                select(PolicyEvaluation).where(
                    PolicyEvaluation.user_id == seeded["stu1_id"],
                    PolicyEvaluation.overall_status == "satisfied",
                )
            )
        )
        assert len(completed) == 1


@pytest.mark.asyncio
async def test_custom_task_create_with_items_and_validation(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    created_resp = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={
            "process_name": "自建材料办理",
            "due_at": "2026-12-30T15:59:00Z",
            "note": "按清单逐项准备",
            "items": [
                {
                    "label": "  准备身份证复印件  ",
                    "item_type": "material",
                    "required": True,
                },
                {"label": "到学院提交申请", "item_type": "step"},
                {
                    "label": "确认受理结果",
                    "item_type": "verify",
                    "required": False,
                },
            ],
        },
    )
    assert created_resp.status_code == 200
    body = created_resp.json()
    assert [item["label"] for item in body["items"]] == [
        "准备身份证复印件",
        "到学院提交申请",
        "确认受理结果",
    ]
    assert [item["item_type"] for item in body["items"]] == [
        "material",
        "step",
        "verify",
    ]
    assert [item["required"] for item in body["items"]] == [True, True, False]
    assert [item["item_key"] for item in body["items"]] == [
        "custom_item_1",
        "custom_item_2",
        "custom_item_3",
    ]
    assert body["progress"] == {
        "total": 3,
        "done": 0,
        "required_total": 2,
        "required_done": 0,
    }

    # 未传 items 时保持旧版单条默认子项兜底。
    fallback_resp = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"process_name": "未填子项的自建事项"},
    )
    assert fallback_resp.status_code == 200
    assert [item["item_key"] for item in fallback_resp.json()["items"]] == [
        "custom_prepare"
    ]

    # 非手动新建来源不允许携带自定义子项。
    not_allowed = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={
            "source_process_id": seeded["checklist_id"],
            "items": [{"label": "不应被接受"}],
        },
    )
    assert not_allowed.status_code == 422
    assert not_allowed.json()["code"] == "CUSTOM_ITEMS_NOT_ALLOWED"

    invalid_payloads = [
        [],
        [{"label": "   "}],
        [{"label": f"子项{i}", "item_type": "step"} for i in range(21)],
        [{"label": "长度超限" * 61}],
    ]
    for bad_items in invalid_payloads:
        bad_resp = await assistance_client.post(
            "/api/v1/me/tasks",
            headers=h1,
            json={"process_name": "校验失败事项", "items": bad_items},
        )
        assert bad_resp.status_code == 422


def _defer_medical_inputs() -> dict[str, Any]:
    return {
        "student_type": "本科生",
        "course_category": "normal_final",
        "exam_timing": "before_exam",
        "defer_reason": "medical",
        "medical_proof_level": "tertiary_hospital",
    }


def _defer_school_event_inputs() -> dict[str, Any]:
    return {
        "student_type": "本科生",
        "course_category": "normal_final",
        "exam_timing": "before_exam",
        "defer_reason": "school_event",
        "has_org_proof": True,
    }


@pytest.mark.asyncio
async def test_recheck_saves_and_updates_task_in_place(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    first_eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={"rule_key": "defer_exam", "inputs": _defer_medical_inputs()},
    )
    assert first_eval_resp.status_code == 200
    first_eval = first_eval_resp.json()

    task_resp = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": first_eval["id"]},
    )
    assert task_resp.status_code == 200
    task = task_resp.json()
    task_id = task["id"]

    patched_task = await assistance_client.patch(
        f"/api/v1/me/tasks/{task_id}",
        headers=h1,
        json={"status": "preparing", "due_at": "2027-01-10T15:59:00Z"},
    )
    assert patched_task.status_code == 200
    first_item_id = task["items"][0]["id"]
    patched_item = await assistance_client.patch(
        f"/api/v1/me/tasks/{task_id}/items/{first_item_id}",
        headers=h1,
        json={"status": "done"},
    )
    assert patched_item.status_code == 200

    # 保存新核对报告时携带 task_id，应原地更新事项并清理旧报告。
    rechecked_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": _defer_school_event_inputs(),
            "task_id": task_id,
        },
    )
    assert rechecked_resp.status_code == 200
    rechecked_eval = rechecked_resp.json()
    assert rechecked_eval["id"] != first_eval["id"]

    fetched = await assistance_client.get(
        f"/api/v1/me/tasks/{task_id}",
        headers=h1,
    )
    assert fetched.status_code == 200
    updated = fetched.json()
    assert updated["id"] == task_id
    assert updated["status"] == "preparing"
    assert updated["due_at"].startswith("2027-01-10")
    assert updated["source_evaluation_id"] == rechecked_eval["id"]
    assert updated["snapshot"]["result_summary"] == rechecked_eval["result_summary"]
    assert [item["item_key"] for item in updated["items"]] == [
        item["item_key"] for item in rechecked_eval["recommended_items"]
    ]
    assert [item["label"] for item in updated["items"]] == [
        item["label"] for item in rechecked_eval["recommended_items"]
    ]

    old_eval = await assistance_client.get(
        f"/api/v1/assistance/evaluations/{first_eval['id']}",
        headers=h1,
    )
    assert old_eval.status_code == 404
    summaries = await assistance_client.get(
        "/api/v1/assistance/evaluations",
        headers=h1,
    )
    assert [item["id"] for item in summaries.json()] == [rechecked_eval["id"]]

    # 通过 POST /me/tasks 传 task_id 同样原地同步，重复调用保持幂等。
    third_eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={"rule_key": "defer_exam", "inputs": _defer_medical_inputs()},
    )
    assert third_eval_resp.status_code == 200
    third_eval = third_eval_resp.json()
    assert third_eval["id"] != rechecked_eval["id"]

    rebound = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": third_eval["id"], "task_id": task_id},
    )
    assert rebound.status_code == 200
    assert rebound.json()["id"] == task_id
    assert rebound.json()["source_evaluation_id"] == third_eval["id"]
    assert (
        await assistance_client.get(
            f"/api/v1/assistance/evaluations/{rechecked_eval['id']}",
            headers=h1,
        )
    ).status_code == 404

    rebound_again = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": third_eval["id"], "task_id": task_id},
    )
    assert rebound_again.status_code == 200
    assert rebound_again.json()["id"] == task_id


@pytest.mark.asyncio
async def test_draft_save_with_task_id_keeps_existing_task(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    first_eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={"rule_key": "defer_exam", "inputs": _defer_medical_inputs()},
    )
    assert first_eval_resp.status_code == 200
    first_eval = first_eval_resp.json()
    assert first_eval["is_draft"] is False

    task_resp = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": first_eval["id"]},
    )
    assert task_resp.status_code == 200
    task = task_resp.json()
    task_id = task["id"]

    # 已有事项 + 不完整输入 + task_id（且该规则无旧草稿）：仅暂存草稿，不触发同步 400
    draft_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
            },
            "task_id": task_id,
        },
    )
    assert draft_resp.status_code == 200
    draft = draft_resp.json()
    assert draft["is_draft"] is True
    assert draft["overall_status"] == "incomplete"
    assert draft["id"] != first_eval["id"]

    # 原事项（含关联报告、快照、子项与时间戳）保持不变
    fetched = await assistance_client.get(
        f"/api/v1/me/tasks/{task_id}",
        headers=h1,
    )
    assert fetched.status_code == 200
    assert fetched.json() == task

    kept_eval = await assistance_client.get(
        f"/api/v1/assistance/evaluations/{first_eval['id']}",
        headers=h1,
    )
    assert kept_eval.status_code == 200


@pytest.mark.asyncio
async def test_delete_task_with_optional_evaluation_cascade(
    assistance_db: async_sessionmaker[AsyncSession],
    assistance_client: AsyncClient,
) -> None:
    seeded = await _seed_fixtures(assistance_db)
    h1 = _auth_header(seeded["stu1_token"])

    eval_resp = await assistance_client.post(
        "/api/v1/assistance/evaluations",
        headers=h1,
        json={"rule_key": "defer_exam", "inputs": _defer_medical_inputs()},
    )
    assert eval_resp.status_code == 200
    evaluation_id = eval_resp.json()["id"]

    first_task = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": evaluation_id},
    )
    assert first_task.status_code == 200
    first_task_id = first_task.json()["id"]

    # 默认不连带删除核对报告。
    deleted_default = await assistance_client.delete(
        f"/api/v1/me/tasks/{first_task_id}",
        headers=h1,
    )
    assert deleted_default.status_code == 204
    assert (
        await assistance_client.get(
            f"/api/v1/assistance/evaluations/{evaluation_id}",
            headers=h1,
        )
    ).status_code == 200

    second_task = await assistance_client.post(
        "/api/v1/me/tasks",
        headers=h1,
        json={"source_evaluation_id": evaluation_id},
    )
    assert second_task.status_code == 200
    second_task_id = second_task.json()["id"]

    deleted_with_eval = await assistance_client.delete(
        f"/api/v1/me/tasks/{second_task_id}?delete_evaluation=true",
        headers=h1,
    )
    assert deleted_with_eval.status_code == 204
    assert (
        await assistance_client.get(
            f"/api/v1/assistance/evaluations/{evaluation_id}",
            headers=h1,
        )
    ).status_code == 404
    assert (await assistance_client.get("/api/v1/me/tasks", headers=h1)).json() == []

    async with assistance_db() as session:
        remaining_items = list(
            await session.scalars(
                select(PolicyEvaluationItem).where(
                    PolicyEvaluationItem.evaluation_id == evaluation_id
                )
            )
        )
        assert remaining_items == []
