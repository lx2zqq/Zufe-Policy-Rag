"""Phase 2 补考、优秀学生奖学金、来源复查与管理端 API 参数化测试。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models.assistance import PolicyRule
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.user import User
from app.services.policy_assistance.seed_loader import seed_policy_rules


@pytest_asyncio.fixture
async def phase2_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
async def phase2_client(
    phase2_db: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with phase2_db() as session:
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


async def _seed_all_p0_corpus(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async with factory() as session:
        admin = User(
            username="admin_p2",
            password_hash=hash_password("AdminPass123"),
            role="admin",
            student_type="本科生",
            is_active=True,
        )
        student = User(
            username="stu_p2",
            password_hash=hash_password("StuPass123"),
            role="student",
            grade="2024",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([admin, student])
        await session.flush()

        doc_311 = PolicyDocument(
            title="浙江财经大学本科生课程考核管理办法",
            doc_number="浙财大〔2026〕311号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26-311.pdf",
            status="effective",
            content_hash="hash_311_p2",
        )
        doc_302 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number="浙财大〔2025〕302号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2025-302.pdf",
            status="effective",
            content_hash="hash_302_p2",
        )
        doc_223 = PolicyDocument(
            title="浙江财经大学研究生课程教学管理办法",
            doc_number="浙财大〔2026〕223号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26233.pdf",
            status="effective",
            content_hash="hash_223_p2",
        )
        doc_298 = PolicyDocument(
            title="浙江财经大学研究生国家奖学金评审办法",
            doc_number="浙财大〔2023〕298号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2023-298.pdf",
            status="effective",
            content_hash="hash_298_p2",
        )
        doc_299 = PolicyDocument(
            title="浙江财经大学研究生学业奖学金管理办法",
            doc_number="浙财大〔2023〕299号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2023-299.pdf",
            status="effective",
            content_hash="hash_299_p2",
        )
        doc_lixin = PolicyDocument(
            title="浙江财经大学研究生励学奖学金管理办法",
            doc_number="浙财大〔2025〕62号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2025-62.pdf",
            status="effective",
            content_hash="hash_lixin_p2",
        )
        session.add_all([doc_311, doc_302, doc_223, doc_298, doc_299, doc_lixin])
        await session.flush()

        session.add_all(
            [
                PolicyChunk(
                    document_id=doc_311.id,
                    clause_number="第二十八条",
                    content="第二十八条 缓考条款……",
                    chunk_index=0,
                ),
                PolicyChunk(
                    document_id=doc_311.id,
                    clause_number="第二十九条",
                    content="第二十九条 补考条款……",
                    chunk_index=1,
                ),
                PolicyChunk(
                    document_id=doc_311.id,
                    clause_number="第三十条",
                    content="第三十条 统一缓补考组织……",
                    chunk_index=2,
                ),
                *[
                    PolicyChunk(
                        document_id=doc_302.id,
                        clause_number=clause,
                        content=f"{clause} 奖学金条款……",
                        chunk_index=idx,
                    )
                    for idx, clause in enumerate(
                        [
                            "第二条",
                            "第五条",
                            "第六条",
                            "第十条",
                            "第二十二条",
                            "第二十四条",
                            "第二十五条",
                            "第二十七条",
                        ]
                    )
                ],
                *[
                    PolicyChunk(
                        document_id=doc_223.id,
                        clause_number=clause,
                        content=f"{clause} 研究生课程条款……",
                        chunk_index=idx,
                    )
                    for idx, clause in enumerate(
                        ["第三十条", "第三十一条", "第三十二条", "第三十四条", "第三十八条"]
                    )
                ],
                *[
                    PolicyChunk(
                        document_id=doc_298.id,
                        clause_number=clause,
                        content=f"{clause} 研究生国家奖学金条款……",
                        chunk_index=idx,
                    )
                    for idx, clause in enumerate(
                        [
                            "第二条",
                            "第五条",
                            "第六条",
                            "第七条",
                            "第八条",
                            "第十一条",
                            "第十九条",
                            "第二十一条",
                        ]
                    )
                ],
                *[
                    PolicyChunk(
                        document_id=doc_299.id,
                        clause_number=clause,
                        content=f"{clause} 研究生学业奖学金条款……",
                        chunk_index=idx,
                    )
                    for idx, clause in enumerate(
                        [
                            "第二条",
                            "第四条",
                            "第五条",
                            "第六条",
                            "第八条",
                            "第九条",
                            "第十一条",
                            "第十六条",
                            "第十七条",
                        ]
                    )
                ],
                *[
                    PolicyChunk(
                        document_id=doc_lixin.id,
                        clause_number=clause,
                        content=f"{clause} 研究生励学奖学金条款……",
                        chunk_index=idx,
                    )
                    for idx, clause in enumerate(
                        [
                            "第二条",
                            "第三条",
                            "第四条",
                            "第七条",
                            "第八条",
                            "第十条",
                            "第十四条",
                            "第十五条",
                            "第十七条",
                            "第二十条",
                        ]
                    )
                ],
            ]
        )

        notice_7136 = NoticeSnapshot(
            title="缓考申请注意事项",
            source_portal="jwc",
            notice_type="guide",
            source_url="https://jwc.zufe.edu.cn/info/1051/7136.htm",
            content="缓考注意事项正文……",
            is_expired=False,
        )
        p_defer = ProcessChecklist(process_name="缓考申请", category="教学事务")
        p_makeup = ProcessChecklist(process_name="补考与重修办理", category="教学事务")
        p_sch = ProcessChecklist(process_name="奖助学金申请", category="学生资助")
        session.add_all([notice_7136, p_defer, p_makeup, p_sch])
        await session.commit()

        res = await seed_policy_rules(session, dry_run=False, activate=True)
        p0_keys = {
            "defer_exam",
            "makeup_exam",
            "scholarship_excellent_student",
        }
        p0_reports = [item for item in res.items if item.rule_key in p0_keys]
        assert {item.rule_key for item in p0_reports} == p0_keys
        assert all(not item.unbound_sources and item.status == "active" for item in p0_reports)

        return {
            "admin_token": create_access_token(str(admin.id), admin.role)[0],
            "stu_token": create_access_token(str(student.id), student.role)[0],
            "doc_311_id": doc_311.id,
            "doc_302_id": doc_302.id,
            "notice_7136_id": notice_7136.id,
        }


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _base_makeup_inputs() -> dict[str, Any]:
    return {
        "student_type": "本科生",
        "course_category": "normal_final",
        "is_final_failed": True,
        "is_absent_without_leave": False,
        "is_exam_violation": False,
        "is_disqualified": False,
        "is_retake_course": False,
        "is_deferred_exam": False,
    }


def _base_scholarship_inputs(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "student_type": "本科生",
        "is_graduating_year": False,
        "has_disciplinary_penalty": False,
        "has_unpaid_tuition": False,
        "has_academic_warning": False,
        "has_failed_course": False,
        "program_length_years": 4,
        "study_year_k": 2,
        "program_total_credits": 160,
        "prior_completed_credits": 40,
        "current_year_credits": 40,
        "pe_test_level": "good",
        "dorm_grade": "B",
        "target_tier": "first",
        "ranking_percent": 10,
        "min_course_score": 75,
    }
    payload.update(overrides)
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "expected_status", "expected_items_nonempty"),
    [
        ({}, "satisfied", True),
        ({"is_absent_without_leave": True}, "unsatisfied", True),
        ({"is_exam_violation": True}, "unsatisfied", True),
        ({"is_disqualified": True}, "unsatisfied", True),
        ({"is_retake_course": True}, "unsatisfied", True),
        ({"is_deferred_exam": True}, "unsatisfied", True),
        ({"is_final_failed": False}, "unsatisfied", True),
        ({"course_category": "special_course"}, "unsatisfied", True),
        ({"student_type": "研究生"}, "incomplete", False),
        ({"is_absent_without_leave": None}, "incomplete", False),
        ({"is_deferred_exam": None}, "incomplete", False),
    ],
)
async def test_makeup_exam_exclusions_and_missing_fields(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
    override: dict[str, Any],
    expected_status: str,
    expected_items_nonempty: bool,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    inputs = _base_makeup_inputs()
    inputs.update(override)

    resp = await phase2_client.post(
        "/api/v1/assistance/preview",
        headers=_auth(seeded["stu_token"]),
        json={"rule_key": "makeup_exam", "inputs": inputs},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "eligible" not in data
    assert data["overall_status"] == expected_status
    if expected_items_nonempty:
        assert len(data["recommended_items"]) >= 2
    else:
        assert data["recommended_items"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tier", "ranking", "min_score", "expected_status"),
    [
        ("first", 10, 75, "satisfied"),
        ("first", 10.0, 75.0, "satisfied"),
        ("first", 10.01, 75, "unsatisfied"),
        ("first", 10, 74.99, "unsatisfied"),
        ("second", 20, 70, "satisfied"),
        ("second", 20.01, 70, "unsatisfied"),
        ("second", 20, 69.99, "unsatisfied"),
        ("third", 40, 65, "satisfied"),
        ("third", 40.01, 65, "unsatisfied"),
        ("third", 40, 64.99, "unsatisfied"),
    ],
)
async def test_scholarship_tier_closed_interval_boundaries(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
    tier: str,
    ranking: float,
    min_score: float,
    expected_status: str,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    inputs = _base_scholarship_inputs(
        target_tier=tier,
        ranking_percent=ranking,
        min_course_score=min_score,
    )
    resp = await phase2_client.post(
        "/api/v1/assistance/preview",
        headers=_auth(seeded["stu_token"]),
        json={"rule_key": "scholarship_excellent_student", "inputs": inputs},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "eligible" not in data
    assert data["overall_status"] == expected_status

    note_keys = {note["note_key"] for note in data["advisory_notes"]}
    assert {
        "qualitative_review_art5",
        "non_concurrent_art27",
        "publicity_and_approval_art24_25",
    } <= note_keys


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "expected_status", "expected_http"),
    [
        # L=4, K=2, T=160, P=40 -> N=40
        ({"current_year_credits": 40}, "satisfied", 200),
        ({"current_year_credits": 39.99}, "unsatisfied", 200),
        # L=4, K=2, T=160, P=50 -> 110/3=36.6666... Decimal 精确比较
        ({"prior_completed_credits": 50, "current_year_credits": "36.66"}, "unsatisfied", 200),
        ({"prior_completed_credits": 50, "current_year_credits": "36.67"}, "satisfied", 200),
        # 专升本 L=2, K=1, T=80, P=0 -> N=40
        (
            {
                "program_length_years": 2,
                "study_year_k": 1,
                "program_total_credits": 80,
                "prior_completed_credits": 0,
                "current_year_credits": 40,
            },
            "satisfied",
            200,
        ),
        (
            {
                "program_length_years": 2,
                "study_year_k": 1,
                "program_total_credits": 80,
                "prior_completed_credits": 0,
                "current_year_credits": 39.5,
            },
            "unsatisfied",
            200,
        ),
        # 非法/矛盾参数拦截 422
        ({"study_year_k": 5, "program_length_years": 4}, "", 422),
        ({"prior_completed_credits": 180, "program_total_credits": 160}, "", 422),
        # 共同排除项与体测免测
        ({"has_disciplinary_penalty": True}, "unsatisfied", 200),
        ({"has_unpaid_tuition": True}, "unsatisfied", 200),
        ({"has_academic_warning": True}, "unsatisfied", 200),
        ({"has_failed_course": True}, "unsatisfied", 200),
        ({"is_graduating_year": True}, "unsatisfied", 200),
        ({"dorm_grade": "below_B"}, "unsatisfied", 200),
        ({"pe_test_level": "pass_or_below"}, "unsatisfied", 200),
        ({"pe_test_level": "exempt"}, "satisfied", 200),
        ({"current_year_credits": None}, "incomplete", 200),
    ],
)
async def test_scholarship_credit_formula_and_exclusions(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
    overrides: dict[str, Any],
    expected_status: str,
    expected_http: int,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    inputs = _base_scholarship_inputs(**overrides)
    resp = await phase2_client.post(
        "/api/v1/assistance/preview",
        headers=_auth(seeded["stu_token"]),
        json={"rule_key": "scholarship_excellent_student", "inputs": inputs},
    )
    assert resp.status_code == expected_http
    if expected_http == 200:
        assert resp.json()["overall_status"] == expected_status


@pytest.mark.asyncio
async def test_admin_assistance_workflow_permissions_and_source_recheck(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    admin_h = _auth(seeded["admin_token"])
    stu_h = _auth(seeded["stu_token"])

    # 1. 非管理员访问管理端接口返回 403，匿名返回 401
    for method, url in (
        ("GET", "/api/v1/admin/assistance/rules"),
        ("POST", "/api/v1/admin/assistance/rules"),
        ("POST", "/api/v1/admin/assistance/recheck-sources"),
    ):
        assert (await phase2_client.request(method, url, json={})).status_code == 401
        assert (
            await phase2_client.request(method, url, headers=stu_h, json={})
        ).status_code == 403

    # 2. 学生先保存一份补考历史核对报告
    saved = await phase2_client.post(
        "/api/v1/assistance/evaluations",
        headers=stu_h,
        json={"rule_key": "makeup_exam", "inputs": _base_makeup_inputs()},
    )
    assert saved.status_code == 200
    eval_id = saved.json()["id"]

    # 3. 模拟政策正文修订（content_hash 变化）：管理员一键复查来源
    async with phase2_db() as session:
        doc_311 = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc_311 is not None
        doc_311.content_hash = "hash_311_revised_v2"
        await session.commit()

    recheck = await phase2_client.post(
        "/api/v1/admin/assistance/recheck-sources",
        headers=admin_h,
    )
    assert recheck.status_code == 200
    recheck_data = recheck.json()
    assert recheck_data["checked_count"] == 3
    # defer_exam 与 makeup_exam 绑定了 doc_311，均应标为 needs_review；scholarship_excellent_student 保持 ok
    flagged_keys = {item["rule_key"] for item in recheck_data["flagged_rules"]}
    assert flagged_keys == {"defer_exam", "makeup_exam"}

    # 学生新试算被 409 阻断，历史报告仍可读且提示 source_changed=True
    assert (
        await phase2_client.post(
            "/api/v1/assistance/preview",
            headers=stu_h,
            json={"rule_key": "makeup_exam", "inputs": _base_makeup_inputs()},
        )
    ).status_code == 409
    hist = await phase2_client.get(
        f"/api/v1/assistance/evaluations/{eval_id}",
        headers=stu_h,
    )
    assert hist.status_code == 200
    assert hist.json()["source_changed"] is True

    # 4. 管理员列出规则，尝试直接 PATCH active 规则（奖学金）应返回 409
    rules_resp = await phase2_client.get(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
    )
    assert rules_resp.status_code == 200
    rules_by_key = {item["rule_key"]: item for item in rules_resp.json()}
    sch_rule = rules_by_key["scholarship_excellent_student"]
    makeup_rule = rules_by_key["makeup_exam"]
    assert makeup_rule["status"] == "needs_review"
    assert (
        await phase2_client.patch(
            f"/api/v1/admin/assistance/rules/{sch_rule['id']}",
            headers=admin_h,
            json={"title": "不允许直接改 active"},
        )
    ).status_code == 409

    # 5. 管理员基于 makeup_exam 复制草稿（revision 2）-> 修正来源 hash -> 校验试算 -> 发布新版
    clone_resp = await phase2_client.post(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
        json={"base_rule_id": makeup_rule["id"]},
    )
    assert clone_resp.status_code == 200
    cloned = clone_resp.json()
    assert cloned["revision"] == 2
    assert cloned["status"] == "draft"

    updated_sources = []
    for src in cloned["sources_json"]:
        copy_src = dict(src)
        if copy_src.get("document_id") == seeded["doc_311_id"]:
            copy_src["content_hash"] = "hash_311_revised_v2"
        updated_sources.append(copy_src)

    patch_resp = await phase2_client.patch(
        f"/api/v1/admin/assistance/rules/{cloned['id']}",
        headers=admin_h,
        json={
            "title": "本科普通课程补考资格辅助核对（修订复核版）",
            "sources_json": updated_sources,
        },
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["source_check_ok"] is True

    val_resp = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{cloned['id']}/validate",
        headers=admin_h,
        json={"sample_inputs": _base_makeup_inputs()},
    )
    assert val_resp.status_code == 200
    val_data = val_resp.json()
    assert val_data["definition_ok"] is True
    assert val_data["sources_ok"] is True
    assert val_data["sample_preview"]["overall_status"] == "satisfied"

    pub_resp = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{cloned['id']}/publish",
        headers=admin_h,
    )
    assert pub_resp.status_code == 200
    assert pub_resp.json()["status"] == "active"

    # 新版发布后学生恢复核对
    resumed = await phase2_client.post(
        "/api/v1/assistance/preview",
        headers=stu_h,
        json={"rule_key": "makeup_exam", "inputs": _base_makeup_inputs()},
    )
    assert resumed.status_code == 200
    assert resumed.json()["revision"] == 2
    assert resumed.json()["overall_status"] == "satisfied"

    # 6. 验证从 active 复制草稿并直接发布可原子归档旧 active
    sch_clone = await phase2_client.post(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
        json={"base_rule_id": sch_rule["id"], "title": "奖学金新版"},
    )
    assert sch_clone.status_code == 200
    sch_pub = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{sch_clone.json()['id']}/publish",
        headers=admin_h,
    )
    assert sch_pub.status_code == 200
    assert sch_pub.json()["status"] == "active"

    async with phase2_db() as session:
        old_sch = await session.get(PolicyRule, sch_rule["id"])
        assert old_sch is not None
        assert old_sch.status == "archived"

    # 7. 归档新版后，场景目录中不再包含该规则
    arch = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{sch_pub.json()['id']}/archive",
        headers=admin_h,
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"

    catalog = await phase2_client.get("/api/v1/assistance/scenarios")
    assert catalog.status_code == 200
    assert "scholarship_excellent_student" not in {
        item["rule_key"] for item in catalog.json()
    }

    # 确认通知过期也会触发来源复查告警
    async with phase2_db() as session:
        notice = await session.get(NoticeSnapshot, seeded["notice_7136_id"])
        assert notice is not None
        notice.is_expired = True
        defer_rule = await session.scalar(
            select(PolicyRule).where(PolicyRule.rule_key == "defer_exam")
        )
        assert defer_rule is not None
        # 复原 doc_311 hash 并重新激活 defer_exam，单独测试通知过期触发 needs_review
        doc_311 = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc_311 is not None
        for src in defer_rule.sources_json:
            if src.get("document_id") == doc_311.id:
                src["content_hash"] = doc_311.content_hash
        defer_rule.status = "active"
        await session.commit()

    recheck_notice = await phase2_client.post(
        "/api/v1/admin/assistance/recheck-sources",
        headers=admin_h,
    )
    assert recheck_notice.status_code == 200
    assert any(
        item["rule_key"] == "defer_exam"
        for item in recheck_notice.json()["flagged_rules"]
    )


@pytest.mark.asyncio
async def test_custom_task_create_with_note_and_due_at(
    phase2_client: AsyncClient,
    phase2_db: async_sessionmaker[AsyncSession],
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    stu_h = _auth(seeded["stu_token"])

    created = await phase2_client.post(
        "/api/v1/me/tasks",
        headers=stu_h,
        json={
            "process_name": "自建期末缓考材料准备",
            "due_at": "2026-12-31T15:59:00Z",
            "note": "先去校医院开具证明",
        },
    )
    assert created.status_code == 200
    body = created.json()
    assert body["process_name"] == "自建期末缓考材料准备"
    assert body["due_at"] is not None
    assert body["snapshot"]["custom"] is True
    assert body["snapshot"]["note"] == "先去校医院开具证明"

    task_id = body["id"]
    patched = await phase2_client.patch(
        f"/api/v1/me/tasks/{task_id}",
        headers=stu_h,
        json={"due_at": "2027-01-15T15:59:00Z"},
    )
    assert patched.status_code == 200
    assert patched.json()["due_at"].startswith("2027-01-15")

    cleared = await phase2_client.patch(
        f"/api/v1/me/tasks/{task_id}",
        headers=stu_h,
        json={"due_at": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["due_at"] is None


@pytest.mark.asyncio
async def test_enable_archived_rule_lifecycle_conflicts_and_source_checks(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    admin_h = _auth(seeded["admin_token"])
    stu_h = _auth(seeded["stu_token"])

    rules_resp = await phase2_client.get(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
    )
    assert rules_resp.status_code == 200
    rules_by_key = {item["rule_key"]: item for item in rules_resp.json()}
    makeup_v1 = rules_by_key["makeup_exam"]
    defer_rule = rules_by_key["defer_exam"]

    # 1. 鉴权：匿名 401 / 学生 403
    enable_url = f"/api/v1/admin/assistance/rules/{makeup_v1['id']}/enable"
    assert (await phase2_client.post(enable_url)).status_code == 401
    assert (await phase2_client.post(enable_url, headers=stu_h)).status_code == 403

    # 2. 对 active 规则调用 enable 返回 409
    active_err = await phase2_client.post(enable_url, headers=admin_h)
    assert active_err.status_code == 409
    assert active_err.json()["code"] == "RULE_ALREADY_ACTIVE"

    # 3. 对 draft 规则调用 enable 返回 409 RULE_NOT_ARCHIVED
    clone_resp = await phase2_client.post(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
        json={"base_rule_id": makeup_v1["id"], "title": "补考规则第2版"},
    )
    assert clone_resp.status_code == 200
    makeup_v2 = clone_resp.json()
    draft_err = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{makeup_v2['id']}/enable",
        headers=admin_h,
    )
    assert draft_err.status_code == 409
    assert draft_err.json()["code"] == "RULE_NOT_ARCHIVED"

    # 4. 停用 makeup_v1 后重新启用 -> 恢复 active 并重新出现在学生场景目录
    arch_v1 = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{makeup_v1['id']}/archive",
        headers=admin_h,
    )
    assert arch_v1.status_code == 200
    assert arch_v1.json()["status"] == "archived"

    re_enabled = await phase2_client.post(enable_url, headers=admin_h)
    assert re_enabled.status_code == 200, re_enabled.text
    assert re_enabled.json()["status"] == "active"

    catalog = await phase2_client.get("/api/v1/assistance/scenarios")
    assert "makeup_exam" in {item["rule_key"] for item in catalog.json()}

    # 5. 同 rule_key 已有 active 时启用另一 archived 版本 -> 409 RULE_ACTIVE_CONFLICT
    pub_v2 = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{makeup_v2['id']}/publish",
        headers=admin_h,
    )
    assert pub_v2.status_code == 200
    conflict = await phase2_client.post(enable_url, headers=admin_h)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "RULE_ACTIVE_CONFLICT"
    assert "补考规则第2版" in conflict.json()["message"]

    # 6. 绑定政策被废止时拒绝重新启用，且消息友好不含原始英文状态词
    await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{makeup_v2['id']}/archive",
        headers=admin_h,
    )
    async with phase2_db() as session:
        doc_311 = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc_311 is not None
        doc_311.status = "repealed"
        await session.commit()

    repealed_err = await phase2_client.post(enable_url, headers=admin_h)
    assert repealed_err.status_code == 409
    assert repealed_err.json()["code"] == "RULE_SOURCES_INVALID"
    assert "已废止" in repealed_err.json()["message"]
    assert "repealed" not in repealed_err.json()["message"]

    async with phase2_db() as session:
        still_archived = await session.get(PolicyRule, makeup_v1["id"])
        assert still_archived is not None
        assert still_archived.status == "archived"

        # 恢复 doc_311，改为测试关联通知过期（keep_forever=False 拒绝，keep_forever=True 放行）
        doc_311 = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc_311 is not None
        doc_311.status = "effective"
        notice = await session.get(NoticeSnapshot, seeded["notice_7136_id"])
        assert notice is not None
        notice.is_expired = True
        notice.keep_forever = False
        await session.commit()

    await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{defer_rule['id']}/archive",
        headers=admin_h,
    )
    notice_expired_err = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{defer_rule['id']}/enable",
        headers=admin_h,
    )
    assert notice_expired_err.status_code == 409
    assert notice_expired_err.json()["code"] == "RULE_SOURCES_INVALID"
    assert "已归入往期归档" in notice_expired_err.json()["message"]

    async with phase2_db() as session:
        notice = await session.get(NoticeSnapshot, seeded["notice_7136_id"])
        assert notice is not None
        notice.keep_forever = True
        await session.commit()

    keep_forever_ok = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{defer_rule['id']}/enable",
        headers=admin_h,
    )
    assert keep_forever_ok.status_code == 200, keep_forever_ok.text
    assert keep_forever_ok.json()["status"] == "active"

    # 7. 规则结构损坏时返回 422 且保持 archived
    async with phase2_db() as session:
        broken_rule = await session.get(PolicyRule, makeup_v1["id"])
        assert broken_rule is not None
        broken_rule.expression_json = {"op": "unknown_op"}
        await session.commit()

    broken_err = await phase2_client.post(enable_url, headers=admin_h)
    assert broken_err.status_code == 422
    assert "规则结构校验未通过" in broken_err.json()["message"]


@pytest.mark.asyncio
async def test_validate_rule_returns_is_draft_and_supports_date_fields(
    phase2_db: async_sessionmaker[AsyncSession],
    phase2_client: AsyncClient,
) -> None:
    seeded = await _seed_all_p0_corpus(phase2_db)
    admin_h = _auth(seeded["admin_token"])

    rules_resp = await phase2_client.get(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
    )
    makeup = next(
        item for item in rules_resp.json() if item["rule_key"] == "makeup_exam"
    )

    # sample_inputs={} 返回 sample_preview 且包含 is_draft=True
    empty_val = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{makeup['id']}/validate",
        headers=admin_h,
        json={"sample_inputs": {}},
    )
    assert empty_val.status_code == 200, empty_val.text
    preview = empty_val.json()["sample_preview"]
    assert preview is not None
    assert preview["is_draft"] is True
    assert preview["overall_status"] == "incomplete"
    assert preview["items"]

    # 创建含 date 字段的规则并验证日期解析/校验
    date_rule_resp = await phase2_client.post(
        "/api/v1/admin/assistance/rules",
        headers=admin_h,
        json={
            "rule_key": "date_trial_rule",
            "title": "日期字段试算测试规则",
            "scenario": "defer_exam",
            "input_schema_json": {
                "fields": [
                    {
                        "key": "apply_date",
                        "label": "申请日期",
                        "type": "date",
                        "required": True,
                    }
                ]
            },
            "expression_json": {
                "op": "eq",
                "condition_key": "check_date",
                "label": "申请日期为指定日",
                "field": "apply_date",
                "value": "2026-12-24",
                "source_keys": ["s1"],
            },
            "sources_json": [
                {
                    "source_key": "s1",
                    "kind": "policy",
                    "document_id": seeded["doc_311_id"],
                    "title": "浙江财经大学本科生课程考核管理办法",
                    "clause_number": "第二十八条",
                    "excerpt": "第二十八条 测试节选",
                }
            ],
            "actions_json": {},
        },
    )
    assert date_rule_resp.status_code == 200, date_rule_resp.text
    date_rule_id = date_rule_resp.json()["id"]

    ok_val = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{date_rule_id}/validate",
        headers=admin_h,
        json={"sample_inputs": {"apply_date": "2026-12-24"}},
    )
    assert ok_val.status_code == 200
    assert ok_val.json()["sample_preview"]["overall_status"] == "satisfied"
    assert ok_val.json()["sample_preview"]["is_draft"] is False

    bad_val = await phase2_client.post(
        f"/api/v1/admin/assistance/rules/{date_rule_id}/validate",
        headers=admin_h,
        json={"sample_inputs": {"apply_date": "not-a-date"}},
    )
    assert bad_val.status_code == 422
    assert "有效日期" in bad_val.json()["message"]
