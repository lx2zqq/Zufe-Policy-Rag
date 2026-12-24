"""阶段 2 回归测试：条件核对止血项、个人事项闭环与通知来源漂移。"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1 import admin as admin_module
from app.core.database import get_db
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password
from app.main import create_app
from app.models.assistance import (
    PersonalTask,
    PolicyEvaluation,
    PolicyRule,
)
from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument
from app.models.qa import QaRecord, QaSession
from app.models.user import User
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.notice_hash import compute_notice_content_hash
from app.services.policy_assistance.rule_engine import (
    _evaluate_credit_floor,
    evaluate_rule,
)
from app.services.policy_assistance.rule_validator import (
    validate_rule_definition,
    validate_user_input,
)
from app.services.policy_assistance.seed_loader import (
    load_seed_payloads,
    seed_policy_rules,
)
from app.services.policy_assistance.source_checker import (
    check_snapshot_source_changed,
    check_sources_payload,
    recheck_all_active_rules,
)
from app.services.policy_assistance.task_service import _persist_personal_task

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_migration(name: str, filename: str) -> Any:
    migration_path = REPO_ROOT / "backend" / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(name, migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest_asyncio.fixture
async def regression_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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
async def regression_client(
    regression_db: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with regression_db() as session:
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


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed_p0_corpus(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    async with factory() as session:
        admin = User(
            username="admin_p2_r",
            password_hash=hash_password("AdminPass123"),
            role="admin",
            student_type="本科生",
            is_active=True,
        )
        student = User(
            username="stu_p2_r",
            password_hash=hash_password("StuPass123"),
            role="student",
            grade="2024",
            student_type="本科生",
            is_active=True,
        )
        session.add_all([admin, student])
        await session.flush()

        qa_session = QaSession(user_id=student.id, title="缓考咨询")
        session.add(qa_session)
        await session.flush()
        qa_record = QaRecord(
            session_id=qa_session.id,
            question="缓考怎么申请",
            answer="考前申请",
        )
        session.add(qa_record)
        await session.flush()

        doc_311 = PolicyDocument(
            title="浙江财经大学本科生课程考核管理办法",
            doc_number="浙财大〔2026〕311号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26-311.pdf",
            status="effective",
            content_hash="hash_311_p2r",
        )
        doc_302 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number="浙财大〔2025〕302号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2025-302.pdf",
            status="effective",
            content_hash="hash_302_p2r",
        )
        doc_223 = PolicyDocument(
            title="浙江财经大学研究生课程教学管理办法",
            doc_number="浙财大〔2026〕223号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/26233.pdf",
            status="effective",
            content_hash="hash_223_p2r",
        )
        doc_298 = PolicyDocument(
            title="浙江财经大学研究生国家奖学金评审办法",
            doc_number="浙财大〔2023〕298号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2023-298.pdf",
            status="effective",
            content_hash="hash_298_p2r",
        )
        doc_299 = PolicyDocument(
            title="浙江财经大学研究生学业奖学金管理办法",
            doc_number="浙财大〔2023〕299号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2023-299.pdf",
            status="effective",
            content_hash="hash_299_p2r",
        )
        doc_lixin = PolicyDocument(
            title="浙江财经大学研究生励学奖学金管理办法",
            doc_number="浙财大〔2025〕62号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/2025-62.pdf",
            status="effective",
            content_hash="hash_lixin_p2r",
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

        notice = NoticeSnapshot(
            title="缓考申请注意事项",
            source_portal="jwc",
            notice_type="guide",
            source_url="https://jwc.zufe.edu.cn/info/1051/7136.htm",
            content="缓考注意事项正文……",
            is_expired=False,
        )
        p_defer = ProcessChecklist(process_name="缓考申请", category="教学事务")
        p_sch = ProcessChecklist(process_name="奖助学金申请", category="学生资助")
        session.add_all([notice, p_defer, p_sch])
        await session.commit()

        result = await seed_policy_rules(session, dry_run=False, activate=True)
        p0_reports = [
            item
            for item in result.items
            if item.rule_key
            in {"defer_exam", "makeup_exam", "scholarship_excellent_student"}
        ]
        assert all(
            not item.unbound_sources and item.status == "active" for item in p0_reports
        )
        return {
            "admin_id": admin.id,
            "student_id": student.id,
            "admin_token": create_access_token(str(admin.id), admin.role)[0],
            "student_token": create_access_token(str(student.id), student.role)[0],
            "qa_record_id": qa_record.id,
            "doc_311_id": doc_311.id,
            "doc_302_id": doc_302.id,
            "notice_id": notice.id,
            "checklist_id": p_defer.id,
            "scholarship_checklist_id": p_sch.id,
        }


def _complete_defer_inputs(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "student_type": "本科生",
        "course_category": "normal_final",
        "exam_timing": "before_exam",
        "defer_reason": "medical",
        "medical_proof_level": "tertiary_hospital",
    }
    payload.update(overrides)
    return payload


def _scholarship_inputs(**overrides: Any) -> dict[str, Any]:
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
async def test_draft_flag_idempotency_cleanup_and_qa_link_preserved(
    regression_db: async_sessionmaker[AsyncSession],
    regression_client: AsyncClient,
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    headers = _auth(seeded["student_token"])

    # 1. 部分填写但整体为 needs_review + missing_fields，应落为草稿而不是最终报告
    partial_resp = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={
            "rule_key": "defer_exam",
            "qa_record_id": seeded["qa_record_id"],
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
                "exam_timing": "started_pending_approval",
                "defer_reason": "medical",
            },
        },
    )
    assert partial_resp.status_code == 200
    partial = partial_resp.json()
    assert partial["overall_status"] == "needs_review"
    assert partial["is_draft"] is True
    assert partial["missing_fields"] == ["medical_proof_level"]
    draft_id = partial["id"]

    # 2. 覆盖草稿时未传 qa_record_id 应保留原对话关联，同时更新 overall_status
    overwrite_resp = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={
            "rule_key": "defer_exam",
            "inputs": {
                "student_type": "本科生",
                "course_category": "normal_final",
            },
        },
    )
    assert overwrite_resp.status_code == 200
    overwritten = overwrite_resp.json()
    assert overwritten["id"] == draft_id
    assert overwritten["overall_status"] == "incomplete"
    assert overwritten["is_draft"] is True
    assert overwritten["qa_record_id"] == seeded["qa_record_id"]

    # 3. 未完成草稿不可生成个人事项
    rejected_task = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_evaluation_id": draft_id},
    )
    assert rejected_task.status_code == 400
    assert rejected_task.json()["code"] == "EVALUATION_INCOMPLETE"

    # 4. 补全提交为正式报告后应清理同规则旧草稿
    complete_resp = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={"rule_key": "defer_exam", "inputs": _complete_defer_inputs()},
    )
    assert complete_resp.status_code == 200
    complete = complete_resp.json()
    assert complete["is_draft"] is False
    assert complete["overall_status"] == "satisfied"
    # 本次请求未传 qa_record_id，应继承被清理草稿上的原对话关联
    assert complete["qa_record_id"] == seeded["qa_record_id"]
    formal_id = complete["id"]

    async with regression_db() as session:
        drafts = list(
            await session.scalars(
                select(PolicyEvaluation).where(
                    PolicyEvaluation.user_id == seeded["student_id"],
                    PolicyEvaluation.is_draft.is_(True),
                )
            )
        )
        assert drafts == []
        formal_rows = list(
            await session.scalars(
                select(PolicyEvaluation).where(
                    PolicyEvaluation.user_id == seeded["student_id"]
                )
            )
        )
        assert len(formal_rows) == 1
        assert formal_rows[0].is_draft is False
        assert formal_rows[0].overall_status == "satisfied"
        assert formal_rows[0].qa_record_id == seeded["qa_record_id"]

    # 5. 报告 -> 草稿 -> 同输入报告：幂等命中正式报告，并清理新草稿
    after_formal_draft = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={
            "rule_key": "defer_exam",
            "inputs": {"student_type": "本科生", "course_category": "normal_final"},
        },
    )
    assert after_formal_draft.status_code == 200
    assert after_formal_draft.json()["is_draft"] is True
    assert after_formal_draft.json()["id"] != formal_id

    repeat_resp = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={"rule_key": "defer_exam", "inputs": _complete_defer_inputs()},
    )
    assert repeat_resp.status_code == 200
    assert repeat_resp.json()["id"] == formal_id
    assert repeat_resp.json()["is_draft"] is False

    async with regression_db() as session:
        rows = list(
            await session.scalars(
                select(PolicyEvaluation).where(
                    PolicyEvaluation.user_id == seeded["student_id"]
                )
            )
        )
        assert len(rows) == 1
        assert rows[0].id == formal_id
        assert rows[0].is_draft is False

    summaries = await regression_client.get(
        "/api/v1/assistance/evaluations", headers=headers
    )
    assert summaries.status_code == 200
    assert len(summaries.json()) == 1
    assert summaries.json()[0]["is_draft"] is False


@pytest.mark.asyncio
async def test_persist_task_integrity_error_rollback_fallback_no_missing_greenlet(
    regression_db: async_sessionmaker[AsyncSession],
    regression_client: AsyncClient,
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    headers = _auth(seeded["student_token"])
    complete_resp = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={"rule_key": "defer_exam", "inputs": _complete_defer_inputs()},
    )
    assert complete_resp.status_code == 200
    evaluation_id = complete_resp.json()["id"]

    first_task = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_evaluation_id": evaluation_id},
    )
    assert first_task.status_code == 200
    existing_id = first_task.json()["id"]

    async with regression_db() as session:
        user = await session.get(User, seeded["student_id"])
        assert user is not None
        result = await _persist_personal_task(
            session,
            user=user,
            resolved_name="并发兜底任务",
            resolved_scenario="defer_exam",
            due_at=None,
            source_evaluation_id=evaluation_id,
            source_process_id=None,
            task_snapshot={},
            item_templates=[
                {
                    "item_key": "fallback_item",
                    "item_type": "step",
                    "label": "兜底子项",
                    "required": True,
                    "source_keys": [],
                    "sort_order": 10,
                }
            ],
        )
        assert result["id"] == existing_id


@pytest.mark.asyncio
async def test_task_process_fk_fallback_source_drift_and_existing_access(
    regression_db: async_sessionmaker[AsyncSession],
    regression_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    headers = _auth(seeded["student_token"])

    # 1. 历史快照 process_id 已不存在：降级为 None，不触发外键错误
    deleted_process_eval = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={"rule_key": "defer_exam", "inputs": _complete_defer_inputs()},
    )
    assert deleted_process_eval.status_code == 200
    deleted_process_eval_id = deleted_process_eval.json()["id"]
    async with regression_db() as session:
        evaluation = await session.get(PolicyEvaluation, deleted_process_eval_id)
        assert evaluation is not None
        snapshot = dict(evaluation.rule_snapshot_json or {})
        snapshot["process_id"] = 999999
        evaluation.rule_snapshot_json = snapshot
        await session.commit()

    created = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_evaluation_id": deleted_process_eval_id},
    )
    assert created.status_code == 200
    assert created.json()["source_process_id"] is None
    existing_task_id = created.json()["id"]

    # 2. 显式传入不存在的 source_process_id 仍返回 404
    missing_process = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={
            "source_evaluation_id": deleted_process_eval_id,
            "source_process_id": 999999,
        },
    )
    assert missing_process.status_code == 404
    assert missing_process.json()["code"] == "PROCESS_NOT_FOUND"

    # 3. 再保存一份不同输入的报告（尚无关联事项），随后制造来源漂移
    other_eval = await regression_client.post(
        "/api/v1/assistance/evaluations",
        headers=headers,
        json={
            "rule_key": "defer_exam",
            "inputs": _complete_defer_inputs(
                defer_reason="school_event",
                has_org_proof=True,
                medical_proof_level=None,
            ),
        },
    )
    assert other_eval.status_code == 200
    other_eval_id = other_eval.json()["id"]

    async with regression_db() as session:
        doc = await session.get(PolicyDocument, seeded["doc_311_id"])
        assert doc is not None
        doc.status = "repealed"
        await session.commit()

    history = await regression_client.get(
        f"/api/v1/assistance/evaluations/{deleted_process_eval_id}",
        headers=headers,
    )
    assert history.status_code == 200
    assert history.json()["source_changed"] is True

    # 已有事项允许正常查看（返回原事项而非 409）
    existing_view = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_evaluation_id": deleted_process_eval_id},
    )
    assert existing_view.status_code == 200
    assert existing_view.json()["id"] == existing_task_id

    # 尚无事项且来源已变更时返回 409
    blocked = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_evaluation_id": other_eval_id},
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "SOURCE_CHANGED"

    # 管理员删除政策时同步清理流程 source_doc_ids（重新赋值触发 JSON 追踪）
    async with regression_db() as session:
        extra_doc = PolicyDocument(
            title="待删除测试政策",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/to-delete.pdf",
            status="effective",
            content_hash="hash_delete_me",
        )
        session.add(extra_doc)
        await session.flush()
        checklist = await session.get(ProcessChecklist, seeded["checklist_id"])
        assert checklist is not None
        checklist.source_doc_ids = [extra_doc.id, seeded["doc_311_id"]]
        await session.commit()
        extra_doc_id = extra_doc.id

    async def _noop_rebuild(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(
        admin_module,
        "bm25_index",
        SimpleNamespace(rebuild_from_db=_noop_rebuild),
    )
    deleted = await regression_client.delete(
        f"/api/v1/admin/policies/{extra_doc_id}",
        headers=_auth(seeded["admin_token"]),
    )
    assert deleted.status_code == 204
    async with regression_db() as session:
        checklist = await session.get(ProcessChecklist, seeded["checklist_id"])
        assert checklist is not None
        assert checklist.source_doc_ids == [seeded["doc_311_id"]]

    patched_notice = await regression_client.patch(
        f"/api/v1/admin/notices/{seeded['notice_id']}",
        headers=_auth(seeded["admin_token"]),
        json={"content": "管理员修订后的通知正文"},
    )
    assert patched_notice.status_code == 200
    async with regression_db() as session:
        notice = await session.get(NoticeSnapshot, seeded["notice_id"])
        assert notice is not None
        assert notice.content_hash == compute_notice_content_hash(
            notice.title,
            "管理员修订后的通知正文",
            notice.attachment_links,
        )


@pytest.mark.asyncio
async def test_process_import_idempotent_preserves_source_note_and_item_timestamp(
    regression_db: async_sessionmaker[AsyncSession],
    regression_client: AsyncClient,
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    headers = _auth(seeded["student_token"])

    first = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={
            "source_process_id": seeded["checklist_id"],
            "note": "从流程导入的备注",
        },
    )
    assert first.status_code == 200
    body = first.json()
    assert body["source_process_id"] == seeded["checklist_id"]
    assert body["snapshot"]["process_id"] == seeded["checklist_id"]
    assert body["snapshot"]["process_name"] == "缓考申请"
    assert body["snapshot"]["note"] == "从流程导入的备注"
    assert len(body["items"]) >= 1

    second = await regression_client.post(
        "/api/v1/me/tasks",
        headers=headers,
        json={"source_process_id": seeded["checklist_id"], "note": "不应新建"},
    )
    assert second.status_code == 200
    assert second.json()["id"] == body["id"]

    # 到期时间以 UTC 序列化返回，SQLite 不再丢失时区
    due_resp = await regression_client.patch(
        f"/api/v1/me/tasks/{body['id']}",
        headers=headers,
        json={"due_at": "2026-12-31T15:59:00Z"},
    )
    assert due_resp.status_code == 200
    due_value = due_resp.json()["due_at"]
    assert due_value is not None
    parsed_due = datetime.fromisoformat(due_value.replace("Z", "+00:00"))
    assert parsed_due.utcoffset() == timedelta(0)
    assert parsed_due.hour == 15

    # 子项勾选时显式刷新 PersonalTask.updated_at
    async with regression_db() as session:
        task = await session.get(PersonalTask, body["id"])
        assert task is not None
        task.updated_at = datetime(2020, 1, 1, tzinfo=UTC)
        await session.commit()

    item_id = body["items"][0]["id"]
    toggled = await regression_client.patch(
        f"/api/v1/me/tasks/{body['id']}/items/{item_id}",
        headers=headers,
        json={"status": "done"},
    )
    assert toggled.status_code == 200
    assert toggled.json()["items"][0]["status"] == "done"
    updated_at = datetime.fromisoformat(
        toggled.json()["updated_at"].replace("Z", "+00:00")
    )
    assert updated_at.year > 2020
    assert updated_at.utcoffset() == timedelta(0)


def test_study_suspension_other_special_medical_branch_and_required_fields() -> None:
    seeds = {str(item["rule_key"]): item for item in load_seed_payloads()}
    raw = seeds["study_suspension"]
    fields = {field["key"]: field for field in raw["input_schema"]["fields"]}
    for key in (
        "hospital_proof",
        "campus_opinion",
        "medical_hospital_proof",
        "medical_campus_opinion",
    ):
        assert fields[key]["required"] is True

    schema, expression, sources, actions = validate_rule_definition(
        raw["input_schema"], raw["expression"], raw["sources"], raw["actions"]
    )
    base = {
        "student_type": "undergraduate",
        "ug_scope": "ug_2021_plus",
        "ug_reason": "other_special",
        "ug_medical": True,
        "written": True,
        "ug_period": "within_2y",
        "ug_limit": "within_limit",
    }

    missing_inputs = validate_user_input(
        schema,
        expression,
        base,
        rule_key="study_suspension",
    )
    missing_output = evaluate_rule(
        input_schema=schema,
        expression=expression,
        sources=sources,
        actions=actions,
        normalized_input=missing_inputs,
    )
    assert missing_output.is_draft is True
    assert set(missing_output.missing_fields) == {
        "medical_hospital_proof",
        "medical_campus_opinion",
    }

    complete_inputs = validate_user_input(
        schema,
        expression,
        {
            **base,
            "medical_hospital_proof": True,
            "medical_campus_opinion": True,
        },
        rule_key="study_suspension",
    )
    complete_output = evaluate_rule(
        input_schema=schema,
        expression=expression,
        sources=sources,
        actions=actions,
        normalized_input=complete_inputs,
    )
    assert complete_output.overall_status == "needs_review"
    assert complete_output.is_draft is False
    assert complete_output.missing_fields == []
    recommended_keys = {item.item_key for item in complete_output.recommended_items}
    assert "ss_ug_mat_hospital_and_campus" in recommended_keys
    statuses = {item.condition_key: item.status for item in complete_output.items}
    assert statuses["ss_ug_hospital_proof_branch"] == "satisfied"
    assert statuses["ss_ug_campus_opinion_branch"] == "satisfied"


def test_scholarship_credit_bounds_and_decimal_422() -> None:
    seeds = {str(item["rule_key"]): item for item in load_seed_payloads()}
    raw = seeds["scholarship_excellent_student"]
    fields = {field["key"]: field for field in raw["input_schema"]["fields"]}
    for key in (
        "program_total_credits",
        "prior_completed_credits",
        "current_year_credits",
    ):
        assert fields[key]["max_value"] == 500

    schema, expression, _, _ = validate_rule_definition(
        raw["input_schema"], raw["expression"], raw["sources"], raw["actions"]
    )
    for bad_value in ("1e309", "123456789012345678901234567890", 501):
        with pytest.raises(AppError) as exc_info:
            validate_user_input(
                schema,
                expression,
                _scholarship_inputs(program_total_credits=bad_value),
                rule_key="scholarship_excellent_student",
            )
        assert exc_info.value.status_code == 422

    with pytest.raises(AppError) as credit_exc:
        _evaluate_credit_floor(
            {"C": "c", "T": "t", "P": "p", "L": "l", "K": "k"},
            {
                "c": "1000000000000000000000000000000",
                "t": "1000000000000000000000000000000",
                "p": "0",
                "l": 4,
                "k": 2,
            },
        )
    assert credit_exc.value.status_code == 422
    assert credit_exc.value.code == "INVALID_CREDIT_INPUT"

    # 非法 Decimal 字符串解析也要收敛为 422，不能抛未捕获异常
    with pytest.raises(AppError) as parse_exc:
        _evaluate_credit_floor(
            {"C": "c", "T": "t", "P": "p", "L": "l", "K": "k"},
            {"c": "not-a-decimal", "t": 160, "p": 0, "l": 4, "k": 2},
        )
    assert parse_exc.value.status_code == 422
    assert parse_exc.value.code == "INVALID_CREDIT_INPUT"


@pytest.mark.asyncio
async def test_scholarship_preview_extreme_numbers_return_422(
    regression_db: async_sessionmaker[AsyncSession],
    regression_client: AsyncClient,
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    headers = _auth(seeded["student_token"])
    for bad_value in ("1e309", "123456789012345678901234567890"):
        resp = await regression_client.post(
            "/api/v1/assistance/preview",
            headers=headers,
            json={
                "rule_key": "scholarship_excellent_student",
                "inputs": _scholarship_inputs(program_total_credits=bad_value),
            },
        )
        assert resp.status_code == 422


def test_rule_engine_any_discards_unselected_branch_missing_and_conflicts() -> None:
    input_schema = {
        "fields": [
            {"key": "a", "label": "条件 A", "type": "boolean"},
            {"key": "b", "label": "条件 B", "type": "boolean"},
        ]
    }
    sources = [
        {
            "source_key": "s1",
            "kind": "policy",
            "title": "测试办法",
            "excerpt": "测试依据",
        }
    ]
    expression = {
        "op": "any",
        "condition_key": "root_any",
        "label": "任一满足",
        "children": [
            {
                "op": "eq",
                "condition_key": "branch_ok",
                "label": "A 为真",
                "field": "a",
                "value": True,
                "source_keys": ["s1"],
                "sort_order": 10,
            },
            {
                "op": "manual_review",
                "condition_key": "branch_conflict",
                "label": "人工复核分支",
                "field": "b",
                "source_keys": ["s1"],
                "conflict_source_keys": ["s1"],
                "sort_order": 20,
            },
            {
                "op": "eq",
                "condition_key": "branch_missing",
                "label": "B 为假",
                "field": "b",
                "value": False,
                "source_keys": ["s1"],
                "sort_order": 30,
            },
        ],
    }
    schema, expr, source_specs, actions = validate_rule_definition(
        input_schema, expression, sources, {}
    )
    normalized = validate_user_input(schema, expr, {"a": True, "b": None})
    output = evaluate_rule(
        input_schema=schema,
        expression=expr,
        sources=source_specs,
        actions=actions,
        normalized_input=normalized,
    )
    assert output.overall_status == "satisfied"
    assert output.missing_fields == []
    assert output.conflicts == []
    # 未选中分支的 missing 项也不得进入最终结果，避免生成个人事项时误报 400
    assert [item.condition_key for item in output.items] == ["branch_ok"]
    assert all(item.status != "missing" for item in output.items)


@pytest.mark.asyncio
async def test_notice_content_hash_binding_drift_and_legacy_none_compat(
    regression_db: async_sessionmaker[AsyncSession],
) -> None:
    seeded = await _seed_p0_corpus(regression_db)
    async with regression_db() as session:
        notice = await session.get(NoticeSnapshot, seeded["notice_id"])
        assert notice is not None
        expected_hash = compute_notice_content_hash(
            notice.title, notice.content, notice.attachment_links
        )
        assert notice.content_hash == expected_hash

        rule = await session.scalar(
            select(PolicyRule).where(PolicyRule.rule_key == "defer_exam")
        )
        assert rule is not None
        notice_sources = [
            src for src in rule.sources_json if src.get("kind") == "notice"
        ]
        assert notice_sources
        assert notice_sources[0]["content_hash"] == expected_hash

        # 仅 fetched_at 变化不改变哈希
        notice.fetched_at = datetime(2027, 1, 1, tzinfo=UTC)
        await session.commit()
        assert compute_notice_content_hash(
            notice.title, notice.content, notice.attachment_links
        ) == expected_hash
        source_check = await check_sources_payload(db=session, sources=rule.sources_json)
        assert source_check.ok is True

        # 正文变化触发通知哈希漂移
        notice.content = "缓考注意事项正文已修订……"
        await session.commit()
        drifted = await check_sources_payload(db=session, sources=rule.sources_json)
        assert drifted.ok is False
        assert any("正文内容已更新" in reason for reason in drifted.reasons)
        assert all("content_hash" not in reason for reason in drifted.reasons)

        # 历史规则来源 content_hash 为 None 时兼容放行
        legacy_sources = []
        for src in rule.sources_json:
            copied = dict(src)
            if copied.get("kind") == "notice":
                copied["content_hash"] = None
            legacy_sources.append(copied)
        legacy_check = await check_sources_payload(db=session, sources=legacy_sources)
        assert legacy_check.ok is True
        changed, reasons = await check_snapshot_source_changed(
            session, {"sources": legacy_sources}
        )
        assert changed is False
        assert reasons == []

        recheck = await recheck_all_active_rules(session)
        assert any(
            item["rule_key"] == "defer_exam" for item in recheck["flagged_rules"]
        )


@pytest.mark.asyncio
async def test_notice_ingest_content_hash_excludes_fetched_at(
    regression_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "notices.json"
    base_item = {
        "title": "缓考申请注意事项",
        "source_portal": "jwc",
        "notice_type": "guide",
        "source_url": "https://jwc.zufe.edu.cn/info/1051/hash-test.htm",
        "publish_date": "2025-03-05",
        "attachment_links": ["https://jwc.zufe.edu.cn/a.pdf"],
        "is_expired": False,
        "content": "第一版正文。",
    }
    write_manifest_json(manifest, [{**base_item, "fetched_at": "2026-11-29T01:02:03+00:00"}])
    async with regression_db() as session:
        first = await ingest_corpus(
            session, notices_manifest=manifest, project_root=tmp_path
        )
        await session.commit()
        assert first.notices_new == 1
        notice = await session.scalar(select(NoticeSnapshot))
        assert notice is not None
        hash_v1 = notice.content_hash
        assert hash_v1 == compute_notice_content_hash(
            base_item["title"], base_item["content"], base_item["attachment_links"]
        )

    write_manifest_json(manifest, [{**base_item, "fetched_at": "2026-12-01T00:00:00+00:00"}])
    async with regression_db() as session:
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()
        notice = await session.scalar(select(NoticeSnapshot))
        assert notice is not None
        assert notice.content_hash == hash_v1

    write_manifest_json(
        manifest,
        [
            {
                **base_item,
                "fetched_at": "2026-12-01T00:00:00+00:00",
                "content": "第二版正文。",
            }
        ],
    )
    async with regression_db() as session:
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()
        notice = await session.scalar(select(NoticeSnapshot))
        assert notice is not None
        assert notice.content_hash != hash_v1
        assert notice.content_hash == compute_notice_content_hash(
            base_item["title"], "第二版正文。", base_item["attachment_links"]
        )


def test_alembic_0008_upgrade_backfill_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0008.db"
    m0006 = _load_migration("migration_0006_p2", "0006_policy_assistance.py")
    m0007 = _load_migration(
        "migration_0007_p2", "0007_expand_policy_rule_scenarios.py"
    )
    m0008 = _load_migration(
        "migration_0008_p2", "0008_policy_evaluation_draft.py"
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
        conn.execute(
            text(
                "INSERT INTO policy_rules "
                "(id, rule_key, revision, title, scenario, subject_scope, "
                "input_schema_json, expression_json, sources_json, actions_json, status) "
                "VALUES (1, 'defer_exam', 1, '缓考', 'defer_exam', '{}', '{}', '{}', "
                "'[]', '{}', 'active')"
            )
        )
        evaluations = [
            (1, "incomplete", {"missing_fields": ["exam_timing"]}),
            (2, "needs_review", {"missing_fields": ["medical_proof_level"]}),
            (3, "satisfied", {"missing_fields": []}),
        ]
        for eval_id, status, snapshot in evaluations:
            conn.execute(
                text(
                    "INSERT INTO policy_evaluations "
                    "(id, user_id, rule_id, input_json, overall_status, "
                    "result_summary, rule_snapshot_json) "
                    "VALUES (:id, 1, 1, '{}', :status, '', :snapshot)"
                ),
                {
                    "id": eval_id,
                    "status": status,
                    "snapshot": json.dumps(snapshot, ensure_ascii=False),
                },
            )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m0008.upgrade()

    columns = {column["name"] for column in inspect(sync_engine).get_columns("policy_evaluations")}
    assert "is_draft" in columns
    with sync_engine.begin() as conn:
        rows = dict(
            conn.execute(
                text("SELECT id, is_draft FROM policy_evaluations ORDER BY id")
            ).all()
        )
        assert bool(rows[1]) is True
        assert bool(rows[2]) is True
        assert bool(rows[3]) is False
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO policy_evaluations "
                    "(id, user_id, rule_id, input_json, overall_status, is_draft, "
                    "result_summary, rule_snapshot_json) "
                    "VALUES (4, 1, 1, '{}', 'incomplete', false, '', '{}')"
                )
            )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m0008.downgrade()

    columns_after = {
        column["name"] for column in inspect(sync_engine).get_columns("policy_evaluations")
    }
    assert "is_draft" not in columns_after
    sync_engine.dispose()


def test_alembic_0009_upgrade_backfill_and_downgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0009.db"
    m0009 = _load_migration(
        "migration_0009_p2", "0009_notice_snapshot_content_hash.py"
    )
    sync_engine = create_engine(f"sqlite:///{db_file}")
    with sync_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE notice_snapshots ("
                "id INTEGER PRIMARY KEY, title VARCHAR(500) NOT NULL, "
                "content TEXT, attachment_links JSON NOT NULL DEFAULT '[]')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO notice_snapshots (id, title, content, attachment_links) "
                "VALUES (1, :title, :content, :links)"
            ),
            {
                "title": "通知标题",
                "content": "通知正文",
                "links": json.dumps(["https://example.com/a.pdf"], ensure_ascii=False),
            },
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m0009.upgrade()

    with sync_engine.begin() as conn:
        row = conn.execute(
            text("SELECT content_hash FROM notice_snapshots WHERE id = 1")
        ).one()
        assert row[0] == compute_notice_content_hash(
            "通知标题", "通知正文", ["https://example.com/a.pdf"]
        )

    with sync_engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            m0009.downgrade()

    columns_after = {
        column["name"] for column in inspect(sync_engine).get_columns("notice_snapshots")
    }
    assert "content_hash" not in columns_after
    sync_engine.dispose()
