"""Phase 3 办事清单核验同步、5 项新核对规则与评测集全量回归测试。"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.ingestion.process_defaults import (
    DEFAULT_PROCESS_CHECKLISTS,
    MISSING_VALUE,
    is_complete_checklist,
    normalize_checklist_fields,
)
from app.services.policy_assistance.rule_validator import validate_rule_definition
from app.services.policy_assistance.schemas import SCENARIOS
from app.services.policy_assistance.seed_loader import load_seed_payloads, seed_policy_rules
from app.services.policy_assistance.source_checker import recheck_all_active_rules
from app.services.qa.process_matcher import match_process_checklists

REPO_ROOT = Path(__file__).resolve().parents[2]
NEW_RULE_KEYS = (
    "work_study",
    "discipline_appeal",
    "study_suspension",
    "resume_study",
    "major_transfer",
)
ALLOWED_NEW_OPS = {"all", "any", "not", "eq", "in", "gte", "lte", "manual_review"}
SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest_asyncio.fixture
async def phase3_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
async def phase3_client(
    phase3_db: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with phase3_db() as session:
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


def _collect_ops(node: dict[str, Any]) -> set[str]:
    ops = {str(node.get("op"))}
    for child in node.get("children") or []:
        ops.update(_collect_ops(child))
    if node.get("child"):
        ops.update(_collect_ops(node["child"]))
    return ops


def _visible_field_keys(
    fields: list[dict[str, Any]],
    inputs: dict[str, Any],
) -> set[str]:
    """与前端 isFieldVisible 保持一致的字段显隐判定，用于回归断言。"""

    def _matches(predicate: dict[str, Any]) -> bool:
        actual = inputs.get(predicate["field"])
        if actual is None:
            return False
        if predicate["op"] == "eq":
            return actual == predicate["value"]
        if predicate["op"] == "neq":
            return actual != predicate["value"]
        if predicate["op"] == "in":
            return actual in predicate["value"]
        raise AssertionError(f"未支持的显隐谓词：{predicate['op']}")

    return {
        field["key"]
        for field in fields
        if all(_matches(predicate) for predicate in field.get("visible_when") or [])
    }


async def _seed_all_eight_rules_corpus(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async with factory() as session:
        ug_user = User(
            username="ug_p3",
            password_hash=hash_password("StuPass123"),
            role="student",
            grade="2025",
            student_type="本科生",
            is_active=True,
        )
        grad_user = User(
            username="grad_p3",
            password_hash=hash_password("StuPass123"),
            role="student",
            grade="2025",
            student_type="研究生",
            is_active=True,
        )
        admin_user = User(
            username="admin_p3",
            password_hash=hash_password("AdminPass123"),
            role="admin",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([ug_user, grad_user, admin_user])
        await session.flush()

        # 从全部 8 个种子汇总所需的文档、条号和通知快照，构造完整绑定测试语料。
        payloads = load_seed_payloads()
        docs_by_identity: dict[tuple[str | None, str], PolicyDocument] = {}
        clauses_by_doc: dict[tuple[str | None, str], set[str]] = {}
        notices_by_title: dict[str, tuple[str | None, str | None]] = {}

        for raw in payloads:
            for src in raw.get("sources") or []:
                hint = src.get("bind_hint") or {}
                if src.get("kind") == "policy":
                    doc_num = hint.get("doc_number") or src.get("doc_number")
                    title = str(hint.get("title") or src.get("title"))
                    key = (doc_num, title)
                    if key not in docs_by_identity:
                        doc = PolicyDocument(
                            title=title,
                            doc_number=doc_num,
                            source_portal="open",
                            source_url=f"https://open.zufe.edu.cn/{len(docs_by_identity) + 1}.pdf",
                            status="effective",
                            content_hash=f"hash_{len(docs_by_identity) + 1}",
                        )
                        docs_by_identity[key] = doc
                        clauses_by_doc[key] = set()
                    clause = hint.get("clause_number") or src.get("clause_number")
                    if clause:
                        clauses_by_doc[key].add(str(clause))
                else:
                    title = str(hint.get("title") or src.get("title"))
                    url_frag = hint.get("source_url_contains")
                    ntype = hint.get("notice_type") or "notice"
                    notices_by_title.setdefault(title, (url_frag, ntype))

        for doc in docs_by_identity.values():
            session.add(doc)
        await session.flush()

        for key, doc in docs_by_identity.items():
            clauses = sorted(clauses_by_doc[key]) or [None]
            for idx, clause in enumerate(clauses):
                session.add(
                    PolicyChunk(
                        document_id=doc.id,
                        clause_number=clause,
                        content=f"{clause or '附表'} 测试原文……",
                        chunk_index=idx,
                    )
                )

        for idx, (title, (url_frag, ntype)) in enumerate(notices_by_title.items(), start=1):
            suffix = url_frag or f"notice-{idx}"
            session.add(
                NoticeSnapshot(
                    title=title,
                    source_portal="jwc",
                    notice_type=ntype or "notice",
                    source_url=f"https://jwc.zufe.edu.cn/{suffix}",
                    content=f"{title} 正文……",
                    is_expired=False,
                )
            )

        for name in (
            "缓考申请",
            "勤工助学申请",
            "成绩证明开具",
            "休学办理",
            "复学办理",
            "奖助学金申请",
            "转专业申请",
            "综合测评与评优",
            "学生违纪申诉",
            "补考与重修办理",
        ):
            session.add(ProcessChecklist(process_name=name, category="综合事务"))

        await session.commit()

        seed_res = await seed_policy_rules(session, dry_run=False, activate=True)
        assert not seed_res.has_unbound
        assert len(seed_res.items) == 8
        assert all(item.status == "active" for item in seed_res.items)

        recheck = await recheck_all_active_rules(session)
        assert recheck == {
            "checked_count": 8,
            "ok_count": 8,
            "flagged_count": 0,
            "flagged_rules": [],
        }

        return {
            "ug_token": create_access_token(str(ug_user.id), ug_user.role)[0],
            "grad_token": create_access_token(str(grad_user.id), grad_user.role)[0],
            "admin_token": create_access_token(str(admin_user.id), admin_user.role)[0],
        }


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_alembic_0007_upgrade_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0007.db"
    backend_dir = Path(__file__).resolve().parents[1]
    m0006 = _load_module(
        "migration_0006_p3",
        backend_dir / "alembic" / "versions" / "0006_policy_assistance.py",
    )
    m0007 = _load_module(
        "migration_0007_p3",
        backend_dir / "alembic" / "versions" / "0007_expand_policy_rule_scenarios.py",
    )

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
            m0006.upgrade()
            m0007.upgrade()

    with sync_engine.begin() as conn:
        for idx, scenario in enumerate(SCENARIOS, start=1):
            conn.execute(
                text(
                    "INSERT INTO policy_rules "
                    "(rule_key, revision, title, scenario, subject_scope, input_schema_json, "
                    "expression_json, sources_json, actions_json, status) "
                    "VALUES (:rk, 1, :title, :sc, '{}', '{}', '{}', '[]', '{}', 'draft')"
                ),
                {"rk": f"rk_{idx}", "title": f"title_{idx}", "sc": scenario},
            )
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO policy_rules "
                    "(rule_key, revision, title, scenario, subject_scope, input_schema_json, "
                    "expression_json, sources_json, actions_json, status) "
                    "VALUES ('bad', 1, 'bad', 'unknown_scene', '{}', '{}', '{}', '[]', '{}', 'draft')"
                )
            )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m0007.downgrade()

    with sync_engine.begin() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM policy_rules")).scalar()
        assert count == 3
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO policy_rules "
                    "(rule_key, revision, title, scenario, subject_scope, input_schema_json, "
                    "expression_json, sources_json, actions_json, status) "
                    "VALUES ('ws', 1, 'ws', 'work_study', '{}', '{}', '{}', '[]', '{}', 'draft')"
                )
            )

    sync_engine.dispose()


@pytest.mark.asyncio
async def test_checklist_script_keywords_filter_and_apply_verified(
    phase3_db: async_sessionmaker[AsyncSession],
) -> None:
    module = _load_module(
        "p3_build_process_checklists",
        REPO_ROOT / "scripts" / "build_process_checklists.py",
    )

    assert {"准入", "转换专业"} <= set(module._keywords_for("转专业申请"))
    assert {"应聘", "登记表"} <= set(module._keywords_for("勤工助学申请"))
    assert "申诉申请书" in module._keywords_for("学生违纪申诉")
    assert "评审程序" in module._keywords_for("奖助学金申请")
    assert "评审程序" in module._keywords_for("综合测评与评优")

    now = datetime(2026, 12, 18, tzinfo=UTC)
    excluded_course = NoticeSnapshot(
        id=22,
        title="关于实施2026年通识课程“引培计划”立项的通知",
        source_portal="jwc",
        notice_type="notice",
        source_url="https://jwc.zufe.edu.cn/n22",
        fetched_at=now,
        content="每门建设课程资助经费为2-4万元，资助经费分建设经费和追加经费……",
        is_expired=False,
    )
    excluded_book = NoticeSnapshot(
        id=30,
        title="关于公布2026年“新财经战略”系列建设教材及重点建设教材立项名单的通知",
        source_portal="jwc",
        notice_type="notice",
        source_url="https://jwc.zufe.edu.cn/n30",
        fetched_at=now,
        content="学校给予获得立项的新编教材每部10万元的经费资助……",
        is_expired=False,
    )
    valid_guide = NoticeSnapshot(
        id=99,
        title="奖学金与资助申请指南",
        source_portal="xsgl",
        notice_type="guide",
        source_url="https://xsgl.zufe.edu.cn/n99",
        fetched_at=now,
        content="奖助学金申请评审程序与时间安排如下……",
        is_expired=False,
    )
    items = module._collect_notice_evidence(
        [excluded_course, excluded_book, valid_guide],
        module._keywords_for("奖助学金申请"),
        process_name="奖助学金申请",
    )
    assert [item.record_id for item in items] == [99]

    async with phase3_db() as session:
        for name in module.VERIFIED_CHECKLISTS:
            session.add(
                ProcessChecklist(
                    process_name=name,
                    category="测试分类",
                    steps_json=normalize_checklist_fields({}),
                )
            )
        await session.commit()

        processes = list(
            await session.scalars(select(ProcessChecklist).order_by(ProcessChecklist.id))
        )
        rc = await module._apply_verified_checklists(session, processes, dry_run=False)
        assert rc == 0

        # 验证幂等性：再次执行无更新
        rc2 = await module._apply_verified_checklists(session, processes, dry_run=False)
        assert rc2 == 0

        refreshed = list(
            await session.scalars(select(ProcessChecklist).order_by(ProcessChecklist.id))
        )
        pending_fields: dict[str, list[str]] = {}
        for row in refreshed:
            sj = row.steps_json
            missing = [
                key
                for key in ("materials", "location", "deadline", "basis_clauses")
                if MISSING_VALUE in str(sj.get(key, ""))
            ]
            steps_missing = any(MISSING_VALUE in str(s) for s in sj.get("steps", []))
            if missing or steps_missing:
                pending_fields[row.process_name] = missing

        assert len(refreshed) == len(module.VERIFIED_CHECKLISTS) == 11
        assert pending_fields == {}
        assert all(is_complete_checklist(row.steps_json) for row in refreshed)


def test_default_process_checklists_match_verified_checklists() -> None:
    module = _load_module(
        "p3_build_process_checklists_for_defaults",
        REPO_ROOT / "scripts" / "build_process_checklists.py",
    )
    defaults = {
        item["process_name"]: item["category"] for item in DEFAULT_PROCESS_CHECKLISTS
    }
    assert set(defaults) == set(module.VERIFIED_CHECKLISTS)
    assert defaults["毕业与学位资格审核"] == "学籍管理"


def test_graduation_degree_checklist_keywords_match_questions() -> None:
    checklists = [
        ProcessChecklist(
            id=index,
            process_name=item["process_name"],
            category=item["category"],
            steps_json={},
        )
        for index, item in enumerate(DEFAULT_PROCESS_CHECKLISTS, start=1)
    ]
    for question in (
        "学士学位怎么申请",
        "延期授予学位流程",
        "毕业资格怎么审核",
        "延长学制怎么申请",
        "结业换发怎么办理",
    ):
        matched = match_process_checklists(
            checklists,
            question=question,
            policy_topic=None,
            student_type="本科生",
        )
        assert [item.process_name for item in matched] == ["毕业与学位资格审核"], question


def test_five_new_seed_schemas_ops_snake_case_and_sources() -> None:
    payloads = {str(p["rule_key"]): p for p in load_seed_payloads()}
    assert set(NEW_RULE_KEYS) <= set(payloads)

    for rule_key in NEW_RULE_KEYS:
        raw = payloads[rule_key]
        assert raw["scenario"] == rule_key
        schema, expr, _, _ = validate_rule_definition(
            raw["input_schema"],
            raw["expression"],
            raw["sources"],
            raw["actions"],
        )
        ops = _collect_ops(raw["expression"])
        assert ops <= ALLOWED_NEW_OPS, (rule_key, ops - ALLOWED_NEW_OPS)
        assert "credit_floor_met" not in ops
        assert expr.op == "all"

        for field in schema.fields:
            if field.type == "select":
                for opt in field.options:
                    assert isinstance(opt.value, str) and SNAKE_CASE_RE.match(opt.value), (
                        rule_key,
                        field.key,
                        opt.value,
                    )

    # D7 无文号绑定校验（禁止回填旧文号），D12/D16 表格禁止伪造条号
    for src in payloads["work_study"]["sources"]:
        if src["title"] == "浙江财经大学本科学生勤工助学管理办法":
            assert src["doc_number"] is None
    for src in payloads["major_transfer"]["sources"]:
        if "实施方案" in src["title"]:
            assert src["clause_number"] is None


@pytest.mark.asyncio
async def test_all_eight_rules_seed_defaults_and_five_new_rules_branches(
    phase3_db: async_sessionmaker[AsyncSession],
    phase3_client: AsyncClient,
) -> None:
    tokens = await _seed_all_eight_rules_corpus(phase3_db)
    ug_h = _auth(tokens["ug_token"])
    grad_h = _auth(tokens["grad_token"])

    catalog = await phase3_client.get("/api/v1/assistance/scenarios")
    assert catalog.status_code == 200
    assert {item["rule_key"] for item in catalog.json()} == {
        "defer_exam",
        "makeup_exam",
        "scholarship_excellent_student",
        *NEW_RULE_KEYS,
    }

    # 验证 user.student_type 中文值自动映射到英文 snake_case 默认值
    ws_schema = await phase3_client.get(
        "/api/v1/assistance/scenarios/work_study/schema",
        headers=ug_h,
    )
    assert ws_schema.status_code == 200
    assert ws_schema.json()["user_defaults"]["student_type"] == "undergraduate"

    rs_grad_schema = await phase3_client.get(
        "/api/v1/assistance/scenarios/resume_study/schema",
        headers=grad_h,
    )
    assert rs_grad_schema.status_code == 200
    assert rs_grad_schema.json()["user_defaults"]["student_type"] == "graduate"

    # 1. work_study 分支与 422 跨字段一致性校验
    ws_ok = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "work_study",
            "inputs": {
                "student_type": "undergraduate",
                "profile": "full_time_ug",
                "post_type": "campus_organized",
                "aid": "aided",
                "aid_bar": "none",
                "count_verified": True,
                "semester_max": 2,
                "total_failed": 4,
                "posts": 1,
                "basic_conduct_met": "yes",
            },
        },
    )
    assert ws_ok.status_code == 200
    assert ws_ok.json()["overall_status"] == "satisfied"
    assert any(
        item["item_type"] == "step" for item in ws_ok.json()["recommended_items"]
    )

    ws_cross_fail = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "work_study",
            "inputs": {
                "student_type": "undergraduate",
                "profile": "full_time_ug",
                "post_type": "campus_organized",
                "aid": "aided",
                "aid_bar": "none",
                "count_verified": True,
                "semester_max": 2,
                "total_failed": 1,
                "posts": 1,
                "basic_conduct_met": "yes",
            },
        },
    )
    assert ws_cross_fail.status_code == 422
    assert "单学期最高不及格门数不能大于在校累计不及格门数" in json.dumps(
        ws_cross_fail.json(), ensure_ascii=False
    )

    # 2. discipline_appeal 分支：缺失附件走 needs_review（无冲突），延长问题走冲突 needs_review
    da_missing_att = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "discipline_appeal",
            "inputs": {
                "student_type": "undergraduate",
                "coverage": "both_covered",
                "matter": "personal_discipline",
                "province_filed": False,
                "court_filed": False,
                "same_reason_event": False,
                "receipt": "confirmed",
                "day_index": 10,
                "petition": True,
                "petition_content_complete": True,
                "decision_attached": False,
            },
        },
    )
    assert da_missing_att.status_code == 200
    assert da_missing_att.json()["overall_status"] == "needs_review"
    assert da_missing_att.json()["conflicts"] == []

    da_conflict = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "discipline_appeal",
            "inputs": {
                "student_type": "undergraduate",
                "coverage": "both_covered",
                "matter": "personal_discipline",
                "province_filed": False,
                "court_filed": False,
                "same_reason_event": False,
                "receipt": "confirmed",
                "day_index": 10,
                "petition": True,
                "petition_content_complete": True,
                "decision_attached": True,
                "extension_issue": True,
            },
        },
    )
    assert da_conflict.status_code == 200
    assert da_conflict.json()["overall_status"] == "needs_review"
    assert len(da_conflict.json()["conflicts"]) == 1

    # 3. study_suspension 分支：本科创业 2-3 年冲突 R；研究生病假恰一月半 U
    ss_venture_conflict = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "study_suspension",
            "inputs": {
                "student_type": "undergraduate",
                "ug_scope": "ug_2021_plus",
                "ug_reason": "venture",
                "written": True,
                "ug_period": "between_2_and_3y",
                "venture_proof": True,
            },
        },
    )
    assert ss_venture_conflict.status_code == 200
    assert ss_venture_conflict.json()["overall_status"] == "needs_review"
    assert len(ss_venture_conflict.json()["conflicts"]) == 1

    # 4. resume_study 分支：本科复查待定普通 R，研究生双时点冲突 R，已退学研究生 U
    rs_grad_withdrawn = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=grad_h,
        json={
            "rule_key": "resume_study",
            "inputs": {
                "student_type": "graduate",
                "grad_scope": "grad_standard",
                "grad_state": "withdrawn",
            },
        },
    )
    assert rs_grad_withdrawn.status_code == 200
    assert rs_grad_withdrawn.json()["overall_status"] == "unsatisfied"

    rs_pending = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "resume_study",
            "inputs": {
                "student_type": "undergraduate",
                "ug_scope": "ug_2021_plus",
                "ug_state": "term_end_apply",
                "ug_cause": "medical",
                "before_start": "before_start",
                "documents": True,
                "serious": "none_verified",
                "recovery": "recovered_cert",
                "campus_check": "pending",
            },
        },
    )
    assert rs_pending.status_code == 200
    assert rs_pending.json()["overall_status"] == "needs_review"
    assert rs_pending.json()["conflicts"] == []

    # 5. major_transfer 分支：只看系统得普通 R，2026 第 4 学期得冲突 R
    mt_sys_only = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=ug_h,
        json={
            "rule_key": "major_transfer",
            "inputs": {
                "student_type": "undergraduate",
                "route": "admission",
                "cohort": "cohort_2025",
                "excluded": "none",
                "status_block": "none",
                "count_clear": True,
                "changes": 0,
                "semester": 4,
                "senior": False,
                "wishes": 2,
                "path": "regular",
                "old_target": "interested_with_quota",
                "target": "system_only_or_unverified",
            },
        },
    )
    assert mt_sys_only.status_code == 200
    assert mt_sys_only.json()["overall_status"] == "needs_review"
    assert mt_sys_only.json()["conflicts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule_key", "inputs"),
    [
        (
            "work_study",
            {
                "student_type": "undergraduate",
                "profile": "full_time_ug",
                "post_type": "campus_organized",
                "aid": "aided",
                "aid_bar": "none",
                "count_verified": True,
                "semester_max": -1,
                "total_failed": 0,
                "posts": 1,
                "basic_conduct_met": "yes",
            },
        ),
        (
            "work_study",
            {
                "student_type": "undergraduate",
                "profile": "full_time_ug",
                "post_type": "campus_organized",
                "aid": "aided",
                "aid_bar": "none",
                "count_verified": True,
                "semester_max": 1,
                "total_failed": 2,
                "posts": True,
                "basic_conduct_met": "yes",
            },
        ),
        (
            "discipline_appeal",
            {
                "student_type": "undergraduate",
                "coverage": "both_covered",
                "matter": "personal_discipline",
                "province_filed": False,
                "court_filed": False,
                "same_reason_event": False,
                "receipt": "confirmed",
                "day_index": 10.5,
                "petition": True,
                "petition_content_complete": True,
                "decision_attached": True,
            },
        ),
        (
            "resume_study",
            {
                "student_type": "graduate",
                "grad_scope": "grad_standard",
                "grad_state": "term_end_apply",
                "grad_cause": "venture",
                "month_ok": "yes",
                "two_weeks_ok": "yes",
                "startup_doc": True,
                "grad_recheck": "no_known_failure",
            },
        ),
        (
            "major_transfer",
            {
                "student_type": "graduate",
                "grad_scope": "grad_standard",
                "reason": "advisor_change",
                "restricted": "no",
                "prior_applications": -1,
                "same_type": True,
                "same_mode": True,
                "exam_subjects": "same_or_similar",
            },
        ),
        (
            "study_suspension",
            {
                "student_type": "undergraduate",
                "ug_scope": "invalid_enum_value",
            },
        ),
        (
            "work_study",
            {
                "student_type": "undergraduate",
                "unknown_extra_field": 1,
            },
        ),
    ],
)
async def test_five_new_rules_reject_invalid_inputs_422(
    phase3_db: async_sessionmaker[AsyncSession],
    phase3_client: AsyncClient,
    rule_key: str,
    inputs: dict[str, Any],
) -> None:
    tokens = await _seed_all_eight_rules_corpus(phase3_db)
    resp = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=_auth(tokens["ug_token"]),
        json={"rule_key": rule_key, "inputs": inputs},
    )
    assert resp.status_code == 422


def test_offline_eval_dataset_all_35_cases_exact_match() -> None:
    compare_mod = _load_module(
        "p3_compare_rag_vs_rules",
        REPO_ROOT / "eval" / "compare_rag_vs_rules.py",
    )
    dataset_path = REPO_ROOT / "eval" / "dataset" / "assistance_cases.jsonl"
    cases = compare_mod._load_cases(dataset_path)
    assert len(cases) == 35
    assert [case["id"] for case in cases] == [f"ASSIST-{i:02d}" for i in range(1, 36)]

    results = compare_mod.evaluate_rules_offline(cases)
    assert len(results) == 35
    assert all(item["passed"] for item in results), [r for r in results if not r["passed"]]

    cases_by_id = {case["id"]: case for case in cases}
    for res in results:
        expected_missing = list(cases_by_id[res["id"]].get("expected_missing_fields") or [])
        assert res["actual_missing_fields"] == expected_missing, (
            res["id"],
            res["actual_missing_fields"],
            expected_missing,
        )


def test_work_study_validator_error_type() -> None:
    raw = {str(p["rule_key"]): p for p in load_seed_payloads()}["work_study"]
    schema, expr, _, _ = validate_rule_definition(
        raw["input_schema"], raw["expression"], raw["sources"], raw["actions"]
    )
    from app.services.policy_assistance.rule_validator import validate_user_input

    with pytest.raises(AppError) as exc_info:
        validate_user_input(
            schema,
            expr,
            {"semester_max": 3, "total_failed": 2},
            rule_key="work_study",
        )
    assert exc_info.value.status_code == 422
    assert "单学期最高不及格门数不能大于在校累计不及格门数" in exc_info.value.message


@pytest.mark.asyncio
async def test_study_suspension_visible_fields_and_medical_proofs(
    phase3_db: async_sessionmaker[AsyncSession],
    phase3_client: AsyncClient,
) -> None:
    tokens = await _seed_all_eight_rules_corpus(phase3_db)
    headers = _auth(tokens["grad_token"])

    schema_resp = await phase3_client.get(
        "/api/v1/assistance/scenarios/study_suspension/schema",
        headers=headers,
    )
    assert schema_resp.status_code == 200
    fields = schema_resp.json()["input_schema"]["fields"]

    # 研究生创业分支：由 venture_degree / venture_total_limit 承接，
    # degree / total_limit 不重复显示，count_dispute=true 时也不残留。
    grad_venture = {
        "student_type": "graduate",
        "grad_scope": "grad_standard",
        "grad_reason": "venture",
        "count_dispute": False,
    }
    grad_venture_visible = _visible_field_keys(fields, grad_venture)
    assert {"venture_degree", "venture_total_limit"} <= grad_venture_visible
    assert {"degree", "total_limit"}.isdisjoint(grad_venture_visible)

    grad_dispute_visible = _visible_field_keys(
        fields,
        {**grad_venture, "count_dispute": True},
    )
    assert {
        "degree",
        "total_limit",
        "venture_degree",
        "venture_total_limit",
    }.isdisjoint(grad_dispute_visible)

    # 本科创业分支：创业休学不计入在校学习年限，不显示 ug_limit。
    ug_venture = {
        "student_type": "undergraduate",
        "ug_scope": "ug_2021_plus",
        "ug_reason": "venture",
        "written": True,
        "ug_period": "within_2y",
    }
    ug_venture_visible = _visible_field_keys(fields, ug_venture)
    assert "venture_proof" in ug_venture_visible
    assert "ug_limit" not in ug_venture_visible

    # 本科病事假累计：非因病时不显示任何医院证明字段，也不参与校验。
    right_headers = _auth(tokens["ug_token"])
    ug_leave_base = {
        "student_type": "undergraduate",
        "ug_scope": "ug_2021_plus",
        "ug_reason": "leave_accumulated",
        "hour_share": "over_third",
        "written": True,
        "ug_period": "within_2y",
        "ug_limit": "within_limit",
    }
    hospital_fields = {
        "hospital_proof",
        "campus_opinion",
        "medical_hospital_proof",
        "medical_campus_opinion",
    }
    non_medical_inputs = {**ug_leave_base, "ug_medical": False}
    assert hospital_fields.isdisjoint(_visible_field_keys(fields, non_medical_inputs))

    non_medical_resp = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=right_headers,
        json={"rule_key": "study_suspension", "inputs": non_medical_inputs},
    )
    assert non_medical_resp.status_code == 200
    non_medical_body = non_medical_resp.json()
    assert non_medical_body["overall_status"] == "satisfied"
    assert set(non_medical_body["missing_fields"]).isdisjoint(hospital_fields)
    non_medical_item_keys = {
        item["item_key"] for item in non_medical_body["recommended_items"]
    }
    assert "ss_ug_mat_hospital_and_campus" not in non_medical_item_keys

    # 本科病事假累计且因病：显示新医院证明字段并参与校验。
    medical_inputs = {**ug_leave_base, "ug_medical": True}
    medical_visible = _visible_field_keys(fields, medical_inputs)
    assert {"medical_hospital_proof", "medical_campus_opinion"} <= medical_visible
    assert {"hospital_proof", "campus_opinion"}.isdisjoint(medical_visible)

    missing_resp = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=right_headers,
        json={"rule_key": "study_suspension", "inputs": medical_inputs},
    )
    assert missing_resp.status_code == 200
    missing_body = missing_resp.json()
    assert missing_body["overall_status"] == "incomplete"
    assert set(missing_body["missing_fields"]) == {
        "medical_hospital_proof",
        "medical_campus_opinion",
    }

    complete_inputs = {
        **medical_inputs,
        "medical_hospital_proof": True,
        "medical_campus_opinion": True,
    }
    complete_resp = await phase3_client.post(
        "/api/v1/assistance/preview",
        headers=right_headers,
        json={"rule_key": "study_suspension", "inputs": complete_inputs},
    )
    assert complete_resp.status_code == 200
    complete_body = complete_resp.json()
    assert complete_body["overall_status"] == "satisfied"
    assert complete_body["missing_fields"] == []
    complete_item_keys = {
        item["item_key"] for item in complete_body["recommended_items"]
    }
    assert "ss_ug_mat_hospital_and_campus" in complete_item_keys
    statuses_by_key = {
        item["condition_key"]: item["status"] for item in complete_body["items"]
    }
    assert statuses_by_key["ss_ug_hospital_proof_branch"] == "satisfied"
    assert statuses_by_key["ss_ug_campus_opinion_branch"] == "satisfied"


@pytest.mark.asyncio
async def test_graduate_specific_student_type_defaults_for_cn_and_en_rules(
    phase3_db: async_sessionmaker[AsyncSession],
    phase3_client: AsyncClient,
) -> None:
    await _seed_all_eight_rules_corpus(phase3_db)

    async with phase3_db() as session:
        users = [
            User(
                username="master_p3",
                password_hash=hash_password("StuPass123"),
                role="student",
                grade="2025",
                student_type="硕士研究生",
                is_active=True,
            ),
            User(
                username="phd_p3",
                password_hash=hash_password("StuPass123"),
                role="student",
                grade="2025",
                student_type="博士研究生",
                is_active=True,
            ),
            User(
                username="ug_default_p3",
                password_hash=hash_password("StuPass123"),
                role="student",
                grade="2025",
                student_type="本科生",
                is_active=True,
            ),
            User(
                username="cont_p3",
                password_hash=hash_password("StuPass123"),
                role="student",
                grade="2025",
                student_type="继续教育本科生",
                is_active=True,
            ),
        ]
        session.add_all(users)
        await session.commit()
        headers_by_type = {
            user.student_type: _auth(create_access_token(str(user.id), user.role)[0])
            for user in users
        }

    cn_rules = ("defer_exam", "makeup_exam", "scholarship_excellent_student")
    en_rules = ("work_study", "resume_study", "major_transfer")

    expected_cn = {
        "硕士研究生": "研究生",
        "博士研究生": "研究生",
        "本科生": "本科生",
        "继续教育本科生": "其他",
    }
    expected_en = {
        "硕士研究生": "graduate",
        "博士研究生": "graduate",
        "本科生": "undergraduate",
        "继续教育本科生": "other",
    }

    for student_type, headers in headers_by_type.items():
        for rule_key in cn_rules:
            resp = await phase3_client.get(
                f"/api/v1/assistance/scenarios/{rule_key}/schema",
                headers=headers,
            )
            assert resp.status_code == 200
            assert resp.json()["user_defaults"]["student_type"] == expected_cn[student_type]

        for rule_key in en_rules:
            resp = await phase3_client.get(
                f"/api/v1/assistance/scenarios/{rule_key}/schema",
                headers=headers,
            )
            assert resp.status_code == 200
            assert resp.json()["user_defaults"]["student_type"] == expected_en[student_type]
