"""版本证据隔离：指定年份时只放行目标版本及其替代版本。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.policy import PolicyDocument, PolicyRelation
from app.services.agent import tools as tools_module
from app.services.agent.schemas import SearchPolicyArgs
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext
from app.services.qa.prompts import format_version_context
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import QuerySlots, RetrievalBundle, VersionContext
from app.services.retrieval.version_resolver import VersionResolver

TITLE = "浙江财经大学本科学生勤工助学管理办法"


@pytest_asyncio.fixture
async def version_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


async def _seed_three_versions(
    factory: async_sessionmaker[AsyncSession],
    *,
    current_issue_date: date | None = date(2025, 4, 17),
) -> dict[str, int]:
    """构造 2015(repealed) -> 2020(repealed) -> 2025(effective) 废止链。"""

    async with factory() as session:
        doc_2015 = PolicyDocument(
            title=TITLE,
            source_portal="open",
            category="校内规定",
            source_url="https://example.invalid/policy-2015",
            status="repealed",
            issue_date=date(2015, 4, 17),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="1" * 64,
        )
        doc_2020 = PolicyDocument(
            title=TITLE,
            doc_number="浙财大学〔2020〕6号",
            source_portal="xsgl",
            category="学校规章",
            source_url="https://example.invalid/policy-2020",
            status="repealed",
            issue_date=date(2020, 10, 30),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="2" * 64,
        )
        doc_2025 = PolicyDocument(
            title=TITLE,
            source_portal="xsgl",
            category="学校规章",
            source_url="https://example.invalid/policy-2025",
            status="effective",
            issue_date=current_issue_date,
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="3" * 64,
        )
        session.add_all([doc_2015, doc_2020, doc_2025])
        await session.flush()
        session.add_all(
            [
                PolicyRelation(
                    new_doc_id=doc_2020.id,
                    old_doc_id=doc_2015.id,
                    relation_type="repeals",
                    evidence_clause=(
                        "第十九条 本办法自发文之日起执行，原《浙江财经大学本科学生"
                        "勤工助学管理办法》（浙财大学[2017] 24号）同时废止。"
                    ),
                ),
                PolicyRelation(
                    new_doc_id=doc_2025.id,
                    old_doc_id=doc_2020.id,
                    relation_type="repeals",
                    evidence_clause=(
                        "第十八条 本办法自发文之日起执行，原《浙江财经大学本科学生"
                        "勤工助学管理办法》（浙财大学〔2020〕6号）同时废止。"
                    ),
                ),
            ]
        )
        await session.commit()
        return {"2015": doc_2015.id, "2020": doc_2020.id, "2025": doc_2025.id}


async def _resolve(
    factory: async_sessionmaker[AsyncSession],
    question: str,
) -> VersionContext:
    slots = extract_slots(question, student_type_hint="本科生")
    async with factory() as session:
        return await VersionResolver().resolve(session, slots, question=question)


@pytest.mark.asyncio
async def test_current_year_question_only_allows_effective_version(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2025版勤工助学管理办法的校内劳动报酬标准如何确定？"
    context = await _resolve(version_db, question)

    assert context.included_history is True
    assert context.valid_doc_ids == [ids["2025"]]
    # 完整版本组仍作为 version_notes 元数据保留，供回答提示沿革。
    assert {document.id for document in context.matched_documents} == set(ids.values())
    assert {
        document.id for document in context.matched_documents if document.is_target
    } == {ids["2025"]}
    relation_pairs = {
        (relation.new_doc_id, relation.old_doc_id) for relation in context.relations
    }
    assert (ids["2025"], ids["2020"]) in relation_pairs
    assert (ids["2020"], ids["2015"]) in relation_pairs
    # 旧版只出现在提示文本中，不进入 valid_doc_ids（即检索证据池）。
    assert ids["2020"] not in context.valid_doc_ids
    assert ids["2015"] not in context.valid_doc_ids
    note = format_version_context(context)
    assert "现行有效" in note
    assert "已废止" in note


@pytest.mark.asyncio
async def test_non_comparison_wording_does_not_open_full_chain(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2025版勤工助学管理办法对不同年级学生有什么要求？"
    context = await _resolve(version_db, question)

    # “不同年级”不是版本对比，仍然只放行 2025 现行版。
    assert context.valid_doc_ids == [ids["2025"]]


@pytest.mark.asyncio
async def test_historical_year_question_allows_target_and_current_version(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2020版勤工助学管理办法规定临时岗位应提前几天申报？"
    context = await _resolve(version_db, question)

    assert context.valid_doc_ids == sorted([ids["2020"], ids["2025"]])
    assert ids["2015"] not in context.valid_doc_ids
    target = next(
        document for document in context.matched_documents if document.is_target
    )
    assert target.id == ids["2020"]
    assert any("已废止" in warning for warning in context.warnings)


@pytest.mark.asyncio
async def test_earliest_history_question_skips_intermediate_repealed_version(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2015版勤工助学管理办法规定的校内劳动报酬标准是多少？"
    context = await _resolve(version_db, question)

    # 只放行目标 2015 版和最近的现行版，不放中间的 2020 已废止版。
    assert context.valid_doc_ids == sorted([ids["2015"], ids["2025"]])
    assert ids["2020"] not in context.valid_doc_ids
    target = next(
        document for document in context.matched_documents if document.is_target
    )
    assert target.id == ids["2015"]


@pytest.mark.asyncio
async def test_missing_target_year_does_not_leak_repealed_documents(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    # 模拟现行版缺少可推导年份（issue_date/doc_number/title 均无年份）的脏数据。
    ids = await _seed_three_versions(version_db, current_issue_date=None)
    question = "2025版勤工助学管理办法的校内劳动报酬标准如何确定？"
    context = await _resolve(version_db, question)

    # 年份未命中时不得回退整条废止链，只保留现行有效文档。
    assert context.valid_doc_ids == [ids["2025"]]
    assert ids["2020"] not in context.valid_doc_ids
    assert ids["2015"] not in context.valid_doc_ids
    assert not any(document.is_target for document in context.matched_documents)
    assert any("未找到与 2025 对应的版本记录" in warning for warning in context.warnings)


@pytest.mark.asyncio
async def test_unmatched_target_year_keeps_only_effective_documents(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2024版勤工助学管理办法的校内劳动报酬标准如何确定？"
    context = await _resolve(version_db, question)

    assert context.valid_doc_ids == [ids["2025"]]
    assert ids["2020"] not in context.valid_doc_ids
    assert ids["2015"] not in context.valid_doc_ids
    assert any("未找到与 2024 对应的版本记录" in warning for warning in context.warnings)


@pytest.mark.asyncio
async def test_unmatched_year_without_title_match_still_hides_repealed(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    slots = QuerySlots(intent="version_check", time_ref="2024", student_type="本科生")
    async with version_db() as session:
        context = await VersionResolver().resolve(
            session,
            slots,
            question="请问 2024 年的具体标准是什么？",
        )

    assert context.valid_doc_ids == [ids["2025"]]
    assert ids["2020"] not in context.valid_doc_ids
    assert ids["2015"] not in context.valid_doc_ids
    assert any("未找到与 2024 对应的版本记录" in warning for warning in context.warnings)


@pytest.mark.asyncio
async def test_comparison_question_keeps_full_revision_chain(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "勤工助学管理办法新旧版本在岗位类型设置上有什么区别？"
    slots = extract_slots(question, student_type_hint="本科生")
    assert slots.intent == "version_compare"

    context = await _resolve(version_db, question)

    assert context.valid_doc_ids == sorted(ids.values())


@pytest.mark.asyncio
async def test_repeal_basis_question_keeps_full_revision_chain(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "旧版勤工助学管理办法被废止的条款依据是什么？"
    slots = extract_slots(question, student_type_hint="本科生")
    assert slots.intent == "version_check"

    context = await _resolve(version_db, question)

    assert context.valid_doc_ids == sorted(ids.values())
    assert {
        (relation.new_doc_id, relation.old_doc_id) for relation in context.relations
    } == {(ids["2020"], ids["2015"]), (ids["2025"], ids["2020"])}


@pytest.mark.asyncio
async def test_current_year_repeal_basis_keeps_full_revision_chain(
    version_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_three_versions(version_db)
    question = "2025版勤工助学管理办法是否废止了2020版？依据是哪一条？"
    context = await _resolve(version_db, question)

    assert context.valid_doc_ids == sorted(ids.values())


class _CapturingResolver:
    def __init__(self) -> None:
        self.slots: QuerySlots | None = None

    async def resolve(self, db: Any, slots: QuerySlots, *, question: str) -> VersionContext:
        self.slots = slots
        return VersionContext(valid_doc_ids=[42])


class _EmptyRetriever:
    async def retrieve_policy_only(self, *args: Any, **kwargs: Any) -> RetrievalBundle:
        return RetrievalBundle()


@pytest.mark.asyncio
async def test_agent_search_policy_keeps_initial_version_year() -> None:
    question = "2025版勤工助学管理办法的校内劳动报酬标准如何确定？"
    state = AgentState(question=question, slots=extract_slots(question))
    resolver = _CapturingResolver()
    context = ToolContext(
        db=None,  # type: ignore[arg-type]
        retriever=_EmptyRetriever(),
        version_resolver=resolver,
    )

    result = await tools_module._search_policy(
        SearchPolicyArgs(query="劳动报酬标准", include_repealed=True),
        state=state,
        context=context,
    )

    assert result.ok is True
    assert result.status == "empty"
    assert result.evidence == []
    assert resolver.slots is not None
    assert resolver.slots.intent == "version_check"
    # Planner 改写的 query 丢失了“2025版”和主题，工具层应沿用初始槽位。
    assert resolver.slots.time_ref == "2025"
    assert resolver.slots.policy_topic == "勤工助学"
