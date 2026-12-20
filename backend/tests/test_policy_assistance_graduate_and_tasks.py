"""Phase 3 研究生核对分支、未满足核查清单与直接导入裁剪测试。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.security import hash_password
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyDocument
from app.models.user import User
from app.services.ingestion.process_defaults import MISSING_VALUE
from app.services.policy_assistance.rule_engine import evaluate_rule
from app.services.policy_assistance.rule_validator import (
    validate_rule_definition,
    validate_user_input,
)
from app.services.policy_assistance.seed_loader import load_seed_payloads
from app.services.policy_assistance.task_service import (
    _items_from_process,
    create_personal_task,
)


@pytest_asyncio.fixture
async def task_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


def _evaluate(rule_key: str, inputs: dict[str, Any]):
    raw = {str(item["rule_key"]): item for item in load_seed_payloads()}[rule_key]
    schema, expression, sources, actions = validate_rule_definition(
        raw["input_schema"],
        raw["expression"],
        raw["sources"],
        raw["actions"],
    )
    normalized = validate_user_input(
        schema,
        expression,
        inputs,
        rule_key=rule_key,
    )
    return evaluate_rule(
        input_schema=schema,
        expression=expression,
        sources=sources,
        actions=actions,
        normalized_input=normalized,
    )


def _item_keys(output) -> set[str]:
    return {item.item_key for item in output.recommended_items}


def _note_keys(output) -> set[str]:
    return {note.note_key for note in output.advisory_notes}


def test_graduate_scholarship_national_academic_and_lixin_branches() -> None:
    national = {
        "student_type": "研究生",
        "grad_category": "national",
        "grad_degree_level": "master",
        "grad_scope_ok": True,
        "grad_disqualified": "none",
        "grad_national_master_achievement": "met",
        "grad_national_graduating": False,
        "grad_national_fresh_achievements": True,
    }
    output = _evaluate("scholarship_excellent_student", national)
    assert output.overall_status == "satisfied"
    assert {"sch_grad_nat_step_submit", "sch_grad_nat_verify_publicity"} <= _item_keys(output)
    assert "grad_national_rule_note" in _note_keys(output)
    assert "qualitative_review_art5" not in _note_keys(output)

    unsat = _evaluate(
        "scholarship_excellent_student",
        {**national, "grad_national_master_achievement": "not_met"},
    )
    assert unsat.overall_status == "unsatisfied"
    assert "sch_grad_verify_unmet_conditions" in _item_keys(unsat)

    review = _evaluate(
        "scholarship_excellent_student",
        {**national, "grad_disqualified": "unclear"},
    )
    assert review.overall_status == "needs_review"
    assert "sch_grad_verify_center" in _item_keys(review)

    graduating = _evaluate(
        "scholarship_excellent_student",
        {**national, "grad_national_graduating": True},
    )
    assert graduating.overall_status == "unsatisfied"

    academic = {
        "student_type": "研究生",
        "grad_category": "academic",
        "grad_degree_level": "master",
        "grad_scope_ok": True,
        "grad_disqualified": "none",
        "grad_academic_stage": "new_student",
    }
    academic_out = _evaluate("scholarship_excellent_student", academic)
    assert academic_out.overall_status == "satisfied"
    assert "sch_grad_acad_step_submit" in _item_keys(academic_out)
    assert "grad_academic_rule_note" in _note_keys(academic_out)

    lixin = {
        "student_type": "研究生",
        "grad_category": "lixin",
        "grad_degree_level": "master",
        "grad_scope_ok": True,
        "grad_lixin_category": "research",
        "grad_lixin_disqualified": "none",
        "grad_lixin_research_met": "met",
    }
    lixin_out = _evaluate("scholarship_excellent_student", lixin)
    assert lixin_out.overall_status == "satisfied"
    assert "sch_grad_lixin_step_submit" in _item_keys(lixin_out)
    assert "grad_lixin_rule_note" in _note_keys(lixin_out)

    special = {
        **{k: v for k, v in lixin.items() if k != "grad_lixin_research_met"},
        "grad_lixin_category": "special_honor",
    }
    special_out = _evaluate("scholarship_excellent_student", special)
    assert special_out.overall_status == "needs_review"
    assert "sch_grad_verify_center" in _item_keys(special_out)


def test_graduate_makeup_exam_and_retake_branches() -> None:
    base = {
        "student_type": "研究生",
        "grad_scope": "full_time",
        "grad_course_type": "required",
        "grad_is_failed": True,
        "grad_exclusion_status": "none",
        "grad_retake_path": "not_needed",
    }
    output = _evaluate("makeup_exam", base)
    assert output.overall_status == "satisfied"
    assert "makeup_grad_step_attend" in _item_keys(output)
    assert "makeup_verify_roster" not in _item_keys(output)

    absent = _evaluate(
        "makeup_exam",
        {**base, "grad_exclusion_status": "absent", "grad_retake_path": None},
    )
    assert absent.overall_status == "unsatisfied"
    assert "makeup_grad_verify_unmet" in _item_keys(absent)

    review = _evaluate(
        "makeup_exam",
        {**base, "grad_exclusion_status": "unclear", "grad_retake_path": None},
    )
    assert review.overall_status == "needs_review"
    assert "makeup_grad_verify_center" in _item_keys(review)

    expired = _evaluate("makeup_exam", {**base, "grad_retake_path": "expired"})
    assert expired.overall_status == "unsatisfied"
    assert "makeup_grad_verify_unmet" in _item_keys(expired)

    part_time = _evaluate(
        "makeup_exam",
        {**base, "grad_scope": "part_time"},
    )
    assert part_time.overall_status == "needs_review"
    assert "makeup_grad_verify_center" in _item_keys(part_time)


def test_graduate_defer_exam_branches() -> None:
    base = {
        "student_type": "研究生",
        "grad_scope": "full_time",
        "grad_defer_stage": "before_exam",
        "grad_special_reason": "with_reason",
    }
    output = _evaluate("defer_exam", base)
    assert output.overall_status == "satisfied"
    assert "defer_grad_step_apply" in _item_keys(output)
    assert "defer_step_portal_apply" not in _item_keys(output)

    pending = _evaluate(
        "defer_exam",
        {**base, "grad_defer_stage": "pending_approval"},
    )
    assert pending.overall_status == "needs_review"
    assert "defer_grad_verify_pending" in _item_keys(pending)

    absent = _evaluate(
        "defer_exam",
        {
            "student_type": "研究生",
            "grad_scope": "full_time",
            "grad_defer_stage": "absent_without_leave",
        },
    )
    assert absent.overall_status == "unsatisfied"
    assert "defer_grad_verify_absent" in _item_keys(absent)

    no_reason = _evaluate(
        "defer_exam",
        {**base, "grad_special_reason": "no_reason"},
    )
    assert no_reason.overall_status == "unsatisfied"

    part_time = _evaluate(
        "defer_exam",
        {**base, "grad_scope": "part_time"},
    )
    assert part_time.overall_status == "needs_review"
    assert "defer_grad_verify_scope" in _item_keys(part_time)


def test_graduate_work_study_sanzhu_yifu_branches() -> None:
    base = {
        "student_type": "graduate",
        "grad_scope": "full_time_grad",
        "grad_position": "assistant_admin",
        "grad_conduct_ok": "yes",
        "grad_failed_course": False,
        "grad_advisor_consent": "obtained",
        "grad_single_post": 1,
        "grad_previous_assessment": "none_or_pass",
    }
    output = _evaluate("work_study", base)
    assert output.overall_status == "satisfied"
    assert "ws_grad_step_check_notice" in _item_keys(output)
    assert "ws_priority_and_no_guarantee" not in _note_keys(output)
    assert "ws_grad_scope_and_priority" in _note_keys(output)

    counselor = _evaluate(
        "work_study",
        {
            **base,
            "grad_position": "part_time_counselor",
            "grad_cpc_member": False,
        },
    )
    assert counselor.overall_status == "unsatisfied"
    assert "ws_grad_verify_unmet" in _item_keys(counselor)

    teacher = _evaluate(
        "work_study",
        {
            **base,
            "grad_position": "assistant_teacher",
            "grad_major_match": False,
        },
    )
    assert teacher.overall_status == "unsatisfied"

    pending_scope = _evaluate("work_study", {**base, "grad_scope": "pending"})
    assert pending_scope.overall_status == "needs_review"
    assert "ws_grad_verify_center" in _item_keys(pending_scope)

    failed_course = _evaluate("work_study", {**base, "grad_failed_course": True})
    assert failed_course.overall_status == "unsatisfied"


def test_undergraduate_unsatisfied_branches_return_concrete_items() -> None:
    defer = _evaluate(
        "defer_exam",
        {
            "student_type": "本科生",
            "course_category": "normal_final",
            "exam_timing": "started_without_application",
        },
    )
    assert defer.overall_status == "unsatisfied"
    assert "defer_ug_verify_unmet_condition" in _item_keys(defer)
    assert "defer_step_portal_apply" not in _item_keys(defer)

    makeup = _evaluate(
        "makeup_exam",
        {
            "student_type": "本科生",
            "course_category": "normal_final",
            "is_final_failed": True,
            "is_absent_without_leave": True,
            "is_exam_violation": False,
            "is_disqualified": False,
            "is_retake_course": False,
            "is_deferred_exam": False,
        },
    )
    assert makeup.overall_status == "unsatisfied"
    assert "makeup_ug_verify_unmet_conditions" in _item_keys(makeup)

    scholarship = _evaluate(
        "scholarship_excellent_student",
        {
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
            "dorm_grade": "A",
            "target_tier": "first",
            "ranking_percent": 10.01,
            "min_course_score": 75,
        },
    )
    assert scholarship.overall_status == "unsatisfied"
    assert "sch_ug_verify_unmet_conditions" in _item_keys(scholarship)


def test_items_from_process_filters_audience_and_falls_back() -> None:
    checklist = ProcessChecklist(
        process_name="奖助学金申请",
        steps_json={
            "steps": [
                "【本科生（2021级起）】本科步骤：向学院提交申请",
                "【研究生】研究生步骤：填写研究生申请表",
                "【体育课程】通用步骤：按通知办理",
            ],
            "materials": "【本科生】本科材料；【研究生】研究生材料；【通用】通用材料",
            "location": "【本科生】学院教学办；【研究生】研究生院；【通用】行政楼",
            "deadline": "【本科生】开学前办理；【研究生】提前一个月办理",
            "basis_clauses": MISSING_VALUE,
        },
    )
    ug_items = _items_from_process(checklist, user_student_type="本科生")
    ug_labels = [item["label"] for item in ug_items]
    assert any("本科步骤" in label for label in ug_labels)
    assert any("通用步骤" in label for label in ug_labels)
    assert all("研究生步骤" not in label for label in ug_labels)
    assert any("本科材料" in label for label in ug_labels)
    assert any("通用材料" in label for label in ug_labels)
    assert all("研究生材料" not in label for label in ug_labels)
    ug_verify = next(
        item for item in ug_items if item["item_key"] == "proc_verify_time_loc"
    )
    assert "学院教学办" in ug_verify["label"]
    assert "行政楼" in ug_verify["label"]
    assert "研究生院" not in ug_verify["label"]
    assert "开学前办理" in ug_verify["label"]
    assert "提前一个月办理" not in ug_verify["label"]

    grad_items = _items_from_process(checklist, user_student_type="硕士研究生")
    grad_labels = [item["label"] for item in grad_items]
    assert any("研究生步骤" in label for label in grad_labels)
    assert all("本科步骤" not in label for label in grad_labels)
    assert any("研究生材料" in label for label in grad_labels)
    assert all("本科材料" not in label for label in grad_labels)
    grad_verify = next(
        item for item in grad_items if item["item_key"] == "proc_verify_time_loc"
    )
    assert "研究生院" in grad_verify["label"]
    assert "行政楼" in grad_verify["label"]
    assert "学院教学办" not in grad_verify["label"]
    assert "提前一个月办理" in grad_verify["label"]
    assert "开学前办理" not in grad_verify["label"]

    fallback_checklist = ProcessChecklist(
        process_name="研究生专属流程",
        steps_json={
            "steps": ["【研究生】仅研究生适用的步骤"],
            "materials": MISSING_VALUE,
            "location": "【研究生】研究生院",
            "deadline": "【研究生】提前一个月办理",
            "basis_clauses": MISSING_VALUE,
        },
    )
    fallback_items = _items_from_process(fallback_checklist, user_student_type="本科生")
    assert any("仅研究生适用的步骤" in item["label"] for item in fallback_items)
    fallback_verify = next(
        item for item in fallback_items if item["item_key"] == "proc_verify_time_loc"
    )
    assert "研究生院" in fallback_verify["label"]
    assert "提前一个月办理" in fallback_verify["label"]


@pytest.mark.asyncio
async def test_process_import_snapshot_sources_and_audience_crop(
    task_db: async_sessionmaker[AsyncSession],
) -> None:
    async with task_db() as session:
        ug_user = User(
            username="task_ug",
            password_hash=hash_password("StuPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        grad_user = User(
            username="task_grad",
            password_hash=hash_password("StuPass123"),
            role="student",
            student_type="研究生",
            is_active=True,
        )
        doc = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number="浙财大〔2025〕302号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2025-302.pdf",
            status="effective",
            content_hash="hash_task_302",
        )
        notice = NoticeSnapshot(
            title="奖助学金申请通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/notice-1",
            content="奖助学金申请通知正文",
            is_expired=False,
        )
        session.add_all([ug_user, grad_user, doc, notice])
        await session.flush()
        checklist = ProcessChecklist(
            process_name="奖助学金申请",
            category="学生资助",
            steps_json={
                "steps": [
                    "【本科生】本科步骤：向学院提交申请",
                    "【研究生】研究生步骤：向学院（研究院）提交申请",
                    "【通用】通用步骤：关注评审公示",
                ],
                "materials": "【本科生】本科材料；【研究生】研究生材料",
                "location": "所在学院",
                "deadline": MISSING_VALUE,
                "basis_clauses": "浙江财经大学本科学生奖学金评审办法",
            },
            source_doc_ids=[doc.id],
            source_notice_ids=[notice.id],
        )
        session.add(checklist)
        await session.commit()

        ug_task = await create_personal_task(
            session,
            user=ug_user,
            source_process_id=checklist.id,
        )
        assert ug_task["snapshot"]["source_docs"] == [
            {"id": doc.id, "title": doc.title}
        ]
        assert ug_task["snapshot"]["source_notices"] == [
            {"id": notice.id, "title": notice.title}
        ]
        ug_labels = [item["label"] for item in ug_task["items"]]
        assert any("本科步骤" in label for label in ug_labels)
        assert any("通用步骤" in label for label in ug_labels)
        assert all("研究生步骤" not in label for label in ug_labels)
        assert all("研究生材料" not in label for label in ug_labels)

        grad_task = await create_personal_task(
            session,
            user=grad_user,
            source_process_id=checklist.id,
        )
        grad_labels = [item["label"] for item in grad_task["items"]]
        assert any("研究生步骤" in label for label in grad_labels)
        assert all("本科步骤" not in label for label in grad_labels)
        assert any("研究生材料" in label for label in grad_labels)
        assert all("本科材料" not in label for label in grad_labels)
        # 唯一来源被身份过滤裁空时回退保留原值，避免政策来源丢失。
        assert grad_task["snapshot"]["source_docs"] == [
            {"id": doc.id, "title": doc.title}
        ]
        assert grad_task["snapshot"]["source_notices"] == [
            {"id": notice.id, "title": notice.title}
        ]


@pytest.mark.asyncio
async def test_process_import_snapshot_sources_filter_by_dual_audience_docs(
    task_db: async_sessionmaker[AsyncSession],
) -> None:
    async with task_db() as session:
        ug_user = User(
            username="dual_ug",
            password_hash=hash_password("StuPass123"),
            role="student",
            student_type="本科生",
            is_active=True,
        )
        grad_user = User(
            username="dual_grad",
            password_hash=hash_password("StuPass123"),
            role="student",
            student_type="硕士研究生",
            is_active=True,
        )
        ug_doc = PolicyDocument(
            title="浙江财经大学本科学生综合测评办法",
            source_portal="open",
            applicable_student_types=["本科生"],
            status="effective",
            content_hash="hash_dual_ug",
        )
        grad_doc = PolicyDocument(
            title="浙江财经大学研究生荣誉称号评定办法",
            source_portal="open",
            applicable_student_types=["研究生"],
            status="effective",
            content_hash="hash_dual_grad",
        )
        general_doc = PolicyDocument(
            title="浙江财经大学学生违纪处分规定",
            source_portal="open",
            applicable_student_types=["本科生"],
            status="effective",
            content_hash="hash_dual_general",
        )
        ug_notice = NoticeSnapshot(
            title="关于开展本科生综合测评的通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/dual-ug-notice",
            content="本科生综合测评通知",
            is_expired=False,
        )
        grad_notice = NoticeSnapshot(
            title="关于开展研究生荣誉称号评选的通知",
            source_portal="xsgl",
            notice_type="notice",
            source_url="https://xsgl.zufe.edu.cn/dual-grad-notice",
            content="研究生荣誉称号通知",
            is_expired=False,
        )
        session.add_all(
            [ug_user, grad_user, ug_doc, grad_doc, general_doc, ug_notice, grad_notice]
        )
        await session.flush()
        checklist = ProcessChecklist(
            process_name="综合测评与评优",
            category="学生工作",
            steps_json={
                "steps": [
                    "【本科生·综合测评】本科步骤：班级测评并公示",
                    "【研究生·综合素质测评】研究生步骤：提交成果材料",
                ],
                "materials": "【本科生】本科材料；【研究生】研究生材料",
                "location": "【本科生】所在学院；【研究生】研究生院",
                "deadline": "【本科生】每学年9月；【研究生】每年10月",
                "basis_clauses": (
                    "《浙江财经大学本科学生综合测评办法》第二条；"
                    "《浙江财经大学研究生荣誉称号评定办法》第二条；"
                    "《浙江财经大学学生违纪处分规定》第二条"
                ),
            },
            source_doc_ids=[ug_doc.id, grad_doc.id, general_doc.id],
            source_notice_ids=[ug_notice.id, grad_notice.id],
        )
        session.add(checklist)
        await session.commit()

        grad_task = await create_personal_task(
            session,
            user=grad_user,
            source_process_id=checklist.id,
        )
        grad_doc_ids = [item["id"] for item in grad_task["snapshot"]["source_docs"]]
        assert grad_doc_ids == [grad_doc.id, general_doc.id]
        assert [item["id"] for item in grad_task["snapshot"]["source_notices"]] == [
            grad_notice.id
        ]

        ug_task = await create_personal_task(
            session,
            user=ug_user,
            source_process_id=checklist.id,
        )
        ug_doc_ids = [item["id"] for item in ug_task["snapshot"]["source_docs"]]
        assert ug_doc_ids == [ug_doc.id, general_doc.id]
        assert [item["id"] for item in ug_task["snapshot"]["source_notices"]] == [
            ug_notice.id
        ]
