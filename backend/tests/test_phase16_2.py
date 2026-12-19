"""Phase 16.2：身份过滤修复（锚定绕过、流程清单、继续教育隔离）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import ProcessChecklist
from app.models.policy import PolicyDocument
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.qa.process_matcher import (
    _checklist_matches_student_type,
    load_process_context,
    match_process_checklists,
)
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import QuerySlots, RetrievalBundle, VersionContext
from app.services.retrieval.version_resolver import (
    VersionResolver,
    _student_type_value_matches,
)


@pytest_asyncio.fixture
async def db_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


class CapturingRetriever:
    """记录检索前最终锚定集合的假检索器。"""

    def __init__(self) -> None:
        self.anchors: list[int] = []

    async def retrieve_policy_only(
        self,
        _question: str,
        _slots: QuerySlots,
        version_context: VersionContext,
        *,
        top_k: int | None = None,
        original_question: str | None = None,
    ) -> RetrievalBundle:
        self.anchors = list(version_context.anchor_doc_ids)
        return RetrievalBundle(trace={"mode": "fake_policy_only"})


async def _seed_policy(
    factory: async_sessionmaker[AsyncSession],
    *,
    title: str,
    student_types: list[str],
    hash_char: str,
) -> int:
    async with factory() as session:
        document = PolicyDocument(
            title=title,
            doc_number=None,
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/test.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=student_types,
            content_hash=hash_char * 64,
        )
        session.add(document)
        await session.commit()
        return document.id


@pytest.mark.asyncio
async def test_undergraduate_cannot_anchor_graduate_doc_id(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    undergrad_id = await _seed_policy(
        db_factory,
        title="浙江财经大学本科生奖学金评定办法",
        student_types=["本科生"],
        hash_char="a",
    )
    graduate_id = await _seed_policy(
        db_factory,
        title="浙江财经大学研究生奖学金评定办法",
        student_types=["研究生"],
        hash_char="b",
    )
    retriever = CapturingRetriever()
    state = AgentState(
        question="本科生奖学金申请条件是什么？",
        slots=QuerySlots(student_type="本科生"),
    )

    async with db_factory() as session:
        context = ToolContext(
            db=session,
            retriever=retriever,
            version_resolver=VersionResolver(),
        )
        result = await build_default_registry().execute(
            "search_policy",
            {
                "query": "奖学金申请条件",
                "doc_id": graduate_id,
                "student_type": "本科生",
            },
            state=state,
            context=context,
        )

    assert result.version_context is not None
    assert undergrad_id in result.version_context.valid_doc_ids
    assert graduate_id not in result.version_context.valid_doc_ids
    # 旧实现会回查 status=effective 并放行研究生文档，这里必须为空。
    assert retriever.anchors == []
    assert result.version_context.anchor_doc_ids == []


@pytest.mark.asyncio
async def test_effective_doc_id_can_anchor_when_version_filter_disabled(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    document_id = await _seed_policy(
        db_factory,
        title="浙江财经大学研究生奖学金评定办法",
        student_types=["研究生"],
        hash_char="c",
    )
    retriever = CapturingRetriever()
    state = AgentState(
        question="奖学金申请条件是什么？",
        slots=QuerySlots(student_type="本科生"),
    )

    async with db_factory() as session:
        context = ToolContext(
            db=session,
            retriever=retriever,
            version_resolver=VersionResolver(),
            disable_version_filter=True,
        )
        await build_default_registry().execute(
            "search_policy",
            {"query": "奖学金申请条件", "doc_id": document_id},
            state=state,
            context=context,
        )

    assert retriever.anchors == [document_id]


def _checklist(process_name: str, basis_clauses: Any = "未在公开材料中找到") -> ProcessChecklist:
    return ProcessChecklist(
        process_name=process_name,
        category="学籍",
        steps_json={
            "steps": ["未在公开材料中找到"],
            "basis_clauses": basis_clauses,
        },
    )


def test_process_checklist_matching_filters_student_type() -> None:
    checklists = [
        _checklist("研究生休学办理", "《浙江财经大学研究生学籍管理规定》"),
        _checklist("研究生复学办理", "《浙江财经大学研究生学籍管理规定》"),
        _checklist("本科生休学办理", "《浙江财经大学本科生学籍管理规定》"),
        _checklist("本科生复学办理", "《浙江财经大学本科生学籍管理规定》"),
    ]

    undergraduate_suspend = match_process_checklists(
        checklists,
        question="休学怎么办理",
        policy_topic="休学",
        student_type="本科生",
    )
    undergraduate_names = [item.process_name for item in undergraduate_suspend]
    assert "本科生休学办理" in undergraduate_names
    assert "研究生休学办理" not in undergraduate_names

    graduate_suspend = match_process_checklists(
        checklists,
        question="休学怎么办理",
        policy_topic="休学",
        student_type="研究生",
    )
    graduate_names = [item.process_name for item in graduate_suspend]
    assert "研究生休学办理" in graduate_names
    assert "本科生休学办理" not in graduate_names

    graduate_resume = match_process_checklists(
        checklists,
        question="复学怎么办理",
        policy_topic="复学",
        student_type="硕士研究生",
    )
    assert "研究生复学办理" in [item.process_name for item in graduate_resume]

    undergraduate_resume = match_process_checklists(
        checklists,
        question="复学怎么办理",
        policy_topic="复学",
        student_type="本科生",
    )
    assert "研究生复学办理" not in [
        item.process_name for item in undergraduate_resume
    ]


def test_checklist_scope_uses_basis_clauses() -> None:
    graduate_by_basis = _checklist(
        "学籍异动办理",
        "《浙江财经大学研究生学籍管理规定》",
    )

    assert _checklist_matches_student_type(graduate_by_basis, "研究生") is True
    assert _checklist_matches_student_type(graduate_by_basis, "本科生") is False
    assert _checklist_matches_student_type(graduate_by_basis, None) is True


@pytest.mark.asyncio
async def test_load_process_context_respects_student_type(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        session.add_all(
            [
                ProcessChecklist(
                    process_name="研究生休学办理",
                    category="学籍",
                    steps_json={"basis_clauses": "《浙江财经大学研究生学籍管理规定》"},
                ),
                ProcessChecklist(
                    process_name="本科生休学办理",
                    category="学籍",
                    steps_json={"basis_clauses": "《浙江财经大学本科生学籍管理规定》"},
                ),
            ]
        )
        await session.commit()

        context = await load_process_context(
            session,
            "休学怎么办理",
            QuerySlots(student_type="本科生", policy_topic="休学"),
        )

    assert [item["process_name"] for item in context] == ["本科生休学办理"]


@pytest.mark.asyncio
async def test_get_process_checklist_rejects_identity_conflict(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with db_factory() as session:
        session.add(
            ProcessChecklist(
                process_name="研究生休学办理",
                category="学籍",
                steps_json={"basis_clauses": "《浙江财经大学研究生学籍管理规定》"},
            )
        )
        await session.commit()

        state = AgentState(
            question="休学怎么办理？",
            slots=QuerySlots(student_type="本科生"),
        )
        context = ToolContext(
            db=session,
            retriever=CapturingRetriever(),
            version_resolver=VersionResolver(),
        )
        result = await build_default_registry().execute(
            "get_process_checklist",
            {"process_name": "研究生休学办理"},
            state=state,
            context=context,
        )

    assert result.ok is True
    assert result.status == "empty"
    assert result.process_context is None
    assert "适用于当前学生类别" in result.summary


@pytest.mark.asyncio
async def test_continuing_education_policy_is_isolated_from_regular_undergraduate(
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    document_id = await _seed_policy(
        db_factory,
        title="浙江财经大学高等学历继续教育本科毕业生学士学位授予实施细则",
        student_types=["继续教育本科生"],
        hash_char="d",
    )
    resolver = VersionResolver()

    async with db_factory() as session:
        regular_question = "本科生申请学士学位需要什么条件？"
        regular_slots = extract_slots(regular_question)
        regular_context = await resolver.resolve(
            session,
            regular_slots,
            question=regular_question,
        )

        continuing_question = "自考本科申请学士学位需要什么条件？"
        continuing_slots = extract_slots(continuing_question)
        continuing_context = await resolver.resolve(
            session,
            continuing_slots,
            question=continuing_question,
        )

        continuing_alias_question = "继续教育学生申请学士学位需要什么条件？"
        continuing_alias_slots = extract_slots(continuing_alias_question)
        continuing_alias_context = await resolver.resolve(
            session,
            continuing_alias_slots,
            question=continuing_alias_question,
        )

    assert regular_slots.student_type == "本科生"
    assert continuing_slots.student_type == "继续教育本科生"
    assert continuing_alias_slots.student_type == "继续教育本科生"
    assert document_id not in regular_context.valid_doc_ids
    assert document_id in continuing_context.valid_doc_ids
    assert document_id in continuing_alias_context.valid_doc_ids


def test_continuing_education_labels_never_match_regular_undergraduate() -> None:
    assert _student_type_value_matches("继续教育本科生", "本科生") is False
    assert _student_type_value_matches("本科生", "继续教育本科生") is False
    assert _student_type_value_matches("继续教育", "本科生") is False
    assert _student_type_value_matches("自考", "本科生") is False
    assert _student_type_value_matches("继续教育", "继续教育本科生") is True
    assert _student_type_value_matches("自考本科", "继续教育本科生") is True
    assert _student_type_value_matches("继续教育本科生", "all") is True
