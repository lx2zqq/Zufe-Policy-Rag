"""阶段 1 回归：槽位、版本匹配、版本对比、引用校验与回退契约。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import ProcessChecklist
from app.models.policy import PolicyDocument, PolicyRelation
from app.services.agent import tools as tools_module
from app.services.agent.planner_executor import AgentRunResult, PlannerExecutor
from app.services.agent.schemas import GetProcessChecklistArgs
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.grounding.citation_verifier import verify_citations
from app.services.policy_diff import (
    _group_chunks,
    diff_clause_chunks,
    resolve_version_pair,
)
from app.services.qa import service as service_module
from app.services.qa.pipelines import (
    PipelineOutcome,
    _format_retrieval_display_summary,
    _retrieval_failed,
    execute_g3,
)
from app.services.qa.process_matcher import match_process_checklists
from app.services.qa.service import QAService
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)
from app.services.retrieval.version_resolver import VersionResolver


@pytest_asyncio.fixture
async def stage1_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


# ---------------------------------------------------------------------------
# 槽位抽取
# ---------------------------------------------------------------------------


def test_bare_master_and_doctor_aliases_normalize() -> None:
    assert extract_slots("奖学金", student_type_hint="硕士").student_type == "硕士研究生"
    assert extract_slots("奖学金", student_type_hint="博士").student_type == "博士研究生"
    assert extract_slots("奖学金", student_type_hint="本科").student_type == "本科生"


def test_default_profile_hint_does_not_override_question_group() -> None:
    # 默认资料为本科生，但问题明确问博士研究生，应保留问题中的群体词。
    slots = extract_slots(
        "博士研究生学业奖学金条件是什么",
        student_type_hint="本科生",
    )
    assert slots.student_type == "博士研究生"

    # 用户主动选择学生类别时才覆盖问题中的群体词。
    explicit = extract_slots(
        "博士研究生学业奖学金条件是什么",
        student_type_hint="本科生",
        student_type_explicit=True,
    )
    assert explicit.student_type == "本科生"


def test_institution_names_are_not_student_identity() -> None:
    assert extract_slots("本科生院的通知在哪里看").student_type is None
    assert extract_slots("研究生院要求提交材料吗").student_type is None
    assert extract_slots("研究生会组织的活动怎么参加").student_type is None
    assert (
        extract_slots(
            "研究生院要求提交材料吗",
            student_type_hint="本科生",
        ).student_type
        == "本科生"
    )


def test_qualification_question_is_not_self_identity() -> None:
    assert (
        extract_slots(
            "本科生可以申请国家奖学金吗？",
            student_type_hint="研究生",
        ).student_type
        == "本科生"
    )
    assert (
        extract_slots(
            "研究生可以申请国家奖学金吗？",
            student_type_hint="本科生",
        ).student_type
        == "研究生"
    )


def test_graduate_target_expression_remains_masked() -> None:
    slots = extract_slots(
        "《浙江财经大学推荐优秀应届本科毕业生免试攻读研究生工作实施办法》怎么申请？",
        student_type_hint="本科生",
    )
    assert slots.student_type == "本科生"


def test_year_with_policy_noun_enters_version_check_and_keeps_time_ref() -> None:
    slots = extract_slots("2020年勤工助学管理办法第八条规定是什么？")
    assert slots.intent == "version_check"
    assert slots.time_ref == "2020"
    assert extract_slots("2026年通知什么时候发").intent == "notice_query"


def test_guo_xiao_keyword_requires_policy_context() -> None:
    assert extract_slots("校园卡失效了怎么办").intent != "version_check"
    assert extract_slots("这个规定失效了吗").intent == "version_check"


# ---------------------------------------------------------------------------
# 版本解析
# ---------------------------------------------------------------------------


async def _seed_version_docs(
    factory: async_sessionmaker[AsyncSession],
) -> dict[str, int]:
    async with factory() as session:
        unrelated = PolicyDocument(
            title="浙江财经大学教材建设与管理办法",
            source_portal="open",
            category="教学管理",
            source_url="https://example.invalid/unrelated",
            status="effective",
            issue_date=date(2024, 3, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="a" * 64,
        )
        ug_2020 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number="浙财大〔2020〕10号",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/ug-2020",
            status="repealed",
            issue_date=date(2020, 6, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="b" * 64,
        )
        ug_2025 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            doc_number="浙财大〔2025〕10号",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/ug-2025",
            status="effective",
            issue_date=date(2025, 6, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="c" * 64,
        )
        grad = PolicyDocument(
            title="浙江财经大学研究生奖学金评审办法",
            doc_number="浙财大〔2025〕11号",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/grad-2025",
            status="effective",
            issue_date=date(2025, 6, 2),
            applicable_grades=["all"],
            applicable_student_types=["研究生"],
            content_hash="d" * 64,
        )
        session.add_all([unrelated, ug_2020, ug_2025, grad])
        await session.flush()
        session.add(
            PolicyRelation(
                new_doc_id=ug_2025.id,
                old_doc_id=ug_2020.id,
                relation_type="repeals",
                evidence_clause="原《浙江财经大学本科学生奖学金评审办法》（浙财大〔2020〕10号）同时废止。",
            )
        )
        await session.commit()
        return {
            "unrelated": unrelated.id,
            "ug_2020": ug_2020.id,
            "ug_2025": ug_2025.id,
            "grad": grad.id,
        }


@pytest.mark.asyncio
async def test_historical_branch_isolates_student_type(
    stage1_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_version_docs(stage1_db)
    question = "2025年奖学金评审办法有什么变化"
    slots = extract_slots(question, student_type_hint="本科生")
    async with stage1_db() as session:
        context = await VersionResolver().resolve(session, slots, question=question)

    assert ids["ug_2025"] in context.valid_doc_ids
    assert ids["grad"] not in context.valid_doc_ids
    assert ids["unrelated"] not in context.valid_doc_ids


@pytest.mark.asyncio
async def test_unmatched_specific_policy_does_not_open_full_library(
    stage1_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_version_docs(stage1_db)
    question = "2024版校外租房管理办法还有效吗"
    slots = extract_slots(question, student_type_hint="本科生")
    async with stage1_db() as session:
        context = await VersionResolver().resolve(session, slots, question=question)

    assert context.valid_doc_ids == []
    assert ids["unrelated"] not in context.valid_doc_ids
    assert ids["grad"] not in context.valid_doc_ids


@pytest.mark.asyncio
async def test_year_question_locates_only_related_policy_group(
    stage1_db: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_version_docs(stage1_db)
    question = "2020年奖学金评审办法有什么规定"
    slots = extract_slots(question, student_type_hint="本科生")
    assert slots.intent == "version_check"
    async with stage1_db() as session:
        context = await VersionResolver().resolve(session, slots, question=question)

    assert set(context.valid_doc_ids) == {ids["ug_2020"], ids["ug_2025"]}
    assert ids["grad"] not in context.valid_doc_ids
    assert ids["unrelated"] not in context.valid_doc_ids


# ---------------------------------------------------------------------------
# 版本对比
# ---------------------------------------------------------------------------


def _chunk(
    clause: str | None,
    content: str,
    index: int,
    *,
    section_title: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        clause_number=clause,
        section_title=section_title,
        content=content,
        chunk_index=index,
    )


def test_group_chunks_distinguishes_duplicate_clauses_and_attachments() -> None:
    chunks = [
        _chunk("第一条", "第一条 正文总则。", 0, section_title="第一章 总则"),
        _chunk("第二条", "第二条 正文条件。", 1, section_title="第一章 总则"),
        _chunk("第一条", "第一条 附件中的第一条。", 2, section_title="附件1 评分表"),
        _chunk("附件1", "附件1 评分表", 3, section_title="附件1"),
        _chunk("附件1", "| 项目 | 分值 |", 4, section_title="附件1"),
        _chunk("附件2", "附件2 另一张表", 5, section_title="附件2"),
        _chunk("第三条", "第三条 附则条款。", 6, section_title="第二章 附则"),
        _chunk("第三条", "第三条 重复编号条款。", 7, section_title="第二章 附则"),
    ]
    grouped = _group_chunks(chunks)

    # 正文第一条、附件中的第一条、重复出现的第三条分别独立。
    assert "clause:第1条" in grouped
    assert "clause:第1条#2" in grouped
    assert "clause:第3条" in grouped
    assert "clause:第3条#2" in grouped
    assert grouped["clause:第1条"].content == "第一条 正文总则。"
    assert "附件中的第一条" in grouped["clause:第1条#2"].content
    # 附件按标签区分，连续分片合并为一个附件条款。
    assert "attachment:附件1" in grouped
    assert "attachment:附件2" in grouped
    assert "| 项目 | 分值 |" in grouped["attachment:附件1"].content

    # 长条款拆片（相邻、内容不是条款开头）仍合并为一条。
    split = [
        _chunk("第五条", "第五条 很长的正文。", 0),
        _chunk("第五条", "（六）继续内容。", 1),
        _chunk("第五条", "第五条 后文重复第五条。", 2),
    ]
    split_grouped = _group_chunks(split)
    assert "第五条 很长的正文。" in split_grouped["clause:第5条"].content
    assert "（六）继续内容。" in split_grouped["clause:第5条"].content
    assert "第五条 后文重复第五条。" in split_grouped["clause:第5条#2"].content


def test_group_chunks_does_not_use_section_title_as_key() -> None:
    old_chunks = [
        _chunk("第一条", "同一条款内容。", 0, section_title="目录噪声标题 A"),
    ]
    new_chunks = [
        _chunk("第1条", "同一条款内容。", 0, section_title="另一章节标题 B"),
    ]
    diff = diff_clause_chunks(old_chunks, new_chunks)
    assert diff["unchanged_count"] == 1
    assert diff["added"] == []
    assert diff["removed"] == []


@pytest.mark.asyncio
async def test_resolve_version_pair_picks_latest_effective_in_title_group(
    stage1_db: async_sessionmaker[AsyncSession],
) -> None:
    async with stage1_db() as session:
        title = "浙江财经大学本科学生勤工助学管理办法"
        doc_2017 = PolicyDocument(
            title=title,
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/p2017",
            status="repealed",
            issue_date=date(2017, 4, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="1" * 64,
        )
        doc_2020 = PolicyDocument(
            title=title,
            doc_number="浙财大学〔2020〕6号",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/p2020",
            status="repealed",
            issue_date=date(2020, 10, 30),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="2" * 64,
        )
        doc_2025 = PolicyDocument(
            title=title,
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/p2025",
            status="effective",
            issue_date=date(2025, 4, 17),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="3" * 64,
        )
        unrelated = PolicyDocument(
            title="浙江财经大学实验室安全管理办法",
            source_portal="open",
            category="教学管理",
            source_url="https://example.invalid/lab",
            status="effective",
            issue_date=date(2025, 1, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="4" * 64,
        )
        session.add_all([doc_2017, doc_2020, doc_2025, unrelated])
        await session.flush()
        session.add_all(
            [
                PolicyRelation(
                    new_doc_id=doc_2020.id,
                    old_doc_id=doc_2017.id,
                    relation_type="repeals",
                    evidence_clause="原办法同时废止。",
                ),
                PolicyRelation(
                    new_doc_id=doc_2025.id,
                    old_doc_id=doc_2020.id,
                    relation_type="repeals",
                    evidence_clause="原办法同时废止。",
                ),
            ]
        )
        await session.commit()

        old_doc, new_doc, relations = await resolve_version_pair(
            session,
            topic_or_doc_number="勤工助学管理办法",
        )
        assert (old_doc.id, new_doc.id) == (doc_2020.id, doc_2025.id)
        assert relations

        by_number, by_number_new, _ = await resolve_version_pair(
            session,
            topic_or_doc_number="浙财大学〔2020〕6号",
        )
        assert (by_number.id, by_number_new.id) == (doc_2020.id, doc_2025.id)

        # 多个标题组都含“奖学金评审办法”时，优先含有版本链的本科组而非研究生单篇。
        ug_2020 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/s2020",
            status="repealed",
            issue_date=date(2020, 6, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="5" * 64,
        )
        ug_2025 = PolicyDocument(
            title="浙江财经大学本科学生奖学金评审办法",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/s2025",
            status="effective",
            issue_date=date(2025, 6, 1),
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="6" * 64,
        )
        grad = PolicyDocument(
            title="浙江财经大学研究生奖学金评审办法",
            source_portal="open",
            category="学生资助",
            source_url="https://example.invalid/g2025",
            status="effective",
            issue_date=date(2025, 6, 2),
            applicable_grades=["all"],
            applicable_student_types=["研究生"],
            content_hash="7" * 64,
        )
        session.add_all([ug_2020, ug_2025, grad])
        await session.flush()
        session.add(
            PolicyRelation(
                new_doc_id=ug_2025.id,
                old_doc_id=ug_2020.id,
                relation_type="repeals",
                evidence_clause="原办法同时废止。",
            )
        )
        await session.commit()
        by_title, by_title_new, _ = await resolve_version_pair(
            session,
            topic_or_doc_number="奖学金评审办法",
        )
        assert (by_title.id, by_title_new.id) == (ug_2020.id, ug_2025.id)


# ---------------------------------------------------------------------------
# 引用校验
# ---------------------------------------------------------------------------


def _citation_evidence(index: int = 1) -> Evidence:
    return Evidence(
        index=index,
        source_type="正式政策",
        content="第一条 奖学金评审条件与申请材料要求。",
        doc_title="浙江财经大学本科学生奖学金评审办法",
        clause_number="第一条",
    )


def test_same_level_uncited_heading_does_not_inherit_citation() -> None:
    answer = (
        "## 一、申请条件[1]\n"
        "- 学业成绩须达到专业前20%。\n\n"
        "## 二、注意事项\n"
        "- 报到日期为2026年3月15日。\n"
    )
    result = verify_citations(answer, [_citation_evidence(1)])

    assert any("报到日期" in sentence for sentence in result.missing_citation_sentences)
    assert not any("学业成绩" in sentence for sentence in result.missing_citation_sentences)


def test_deeper_subheading_keeps_citation_inheritance() -> None:
    answer = (
        "## 一、申请条件[1]\n"
        "### 基本要求\n"
        "- 学业成绩须达到专业前20%。\n"
    )
    result = verify_citations(answer, [_citation_evidence(1)])

    assert result.missing_citation_sentences == []


# ---------------------------------------------------------------------------
# 流程匹配与追问状态
# ---------------------------------------------------------------------------


def _checklist(
    checklist_id: int,
    name: str,
    *,
    basis: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=checklist_id,
        process_name=name,
        steps_json={"basis_clauses": basis},
        category="学生事务",
        updated_at=None,
    )


def test_process_matcher_identity_groups_and_mention_order() -> None:
    checklists = [
        _checklist(1, "勤工助学申请", basis="本科生资助政策"),
        _checklist(2, "缓考申请", basis="本科生课程考核"),
        _checklist(3, "休学办理", basis="本科生学籍管理"),
        _checklist(4, "复学办理", basis="本科生学籍管理"),
        _checklist(5, "转专业申请", basis="本科生学籍管理"),
        _checklist(6, "研究生事务", basis="研究生学籍管理规定"),
    ]

    assert (
        match_process_checklists(
            checklists,
            question="勤工助学怎么申请",
            policy_topic=None,
            student_type="继续教育本科生",
        )
        == []
    )
    assert (
        match_process_checklists(
            checklists,
            question="勤工助学怎么申请",
            policy_topic=None,
            student_type="研究生",
        )
        == []
    )
    undergrad = match_process_checklists(
        checklists,
        question="勤工助学怎么申请",
        policy_topic=None,
        student_type="本科生",
    )
    assert [item.id for item in undergrad] == [1]
    ordered = match_process_checklists(
        checklists,
        question="转专业、休学、复学怎么办理",
        policy_topic=None,
        student_type="本科生",
    )
    assert [item.id for item in ordered][:2] == [5, 3]


@pytest.mark.asyncio
async def test_get_process_checklist_reuses_synonym_keywords(
    stage1_db: async_sessionmaker[AsyncSession],
) -> None:
    async with stage1_db() as session:
        session.add(
            ProcessChecklist(
                process_name="奖助学金申请",
                category="学生资助",
                steps_json={"steps": ["提交申请"], "basis_clauses": "本科生奖助政策"},
            )
        )
        await session.commit()
        state = AgentState(
            question="本科生奖学金怎么申请",
            slots=QuerySlots(student_type="本科生", policy_topic="奖学金"),
        )
        context = ToolContext(
            db=session,
            retriever=SimpleNamespace(),
            version_resolver=VersionResolver(),
        )
        result = await tools_module._get_process_checklist(
            GetProcessChecklistArgs(process_name="奖学金申请"),
            state=state,
            context=context,
        )

    assert result.ok is True
    assert result.data["process_name"] == "奖助学金申请"


# ---------------------------------------------------------------------------
# 检索故障判定与回退契约
# ---------------------------------------------------------------------------


def _retrieval_outcome(retrieval: dict[str, Any]) -> PipelineOutcome:
    return PipelineOutcome(trace={"retrieval": retrieval})


def test_retrieval_failed_reads_nested_channel_statuses() -> None:
    both_failed = {
        "query_embedding": {"status": "error", "error": "embedding down"},
        "policy": {
            "vector_status": "error",
            "vector_error": "embedding down",
            "bm25_status": "error",
            "bm25_error": "bm25 down",
        },
    }
    assert _retrieval_failed(_retrieval_outcome(both_failed)) is True
    bundle = RetrievalBundle(trace=both_failed)
    assert _format_retrieval_display_summary(bundle).startswith("检索异常")

    bm25_failed_vector_ok = {
        "policy": {
            "vector_status": "ok",
            "bm25_status": "error",
            "bm25_error": "bm25 down",
        }
    }
    assert _retrieval_failed(_retrieval_outcome(bm25_failed_vector_ok)) is False

    policy_failed_notices_ok = {
        "policy": {
            "vector_status": "error",
            "vector_error": "vector down",
            "bm25_status": "error",
            "bm25_error": "bm25 down",
        },
        "notices": {
            "vector_status": "ok",
            "bm25_status": "ok",
        },
    }
    assert _retrieval_failed(_retrieval_outcome(policy_failed_notices_ok)) is False

    top_level_error = {"status": "error", "error": "legacy error"}
    assert _retrieval_failed(_retrieval_outcome(top_level_error)) is True


class _FakeResolver:
    async def resolve(self, db: Any, slots: QuerySlots, *, question: str) -> VersionContext:
        return VersionContext()


class _EmptyRetriever:
    async def retrieve(self, *args: Any, **kwargs: Any) -> RetrievalBundle:
        return RetrievalBundle()


@pytest.mark.asyncio
async def test_suppressed_fallback_cleans_collector_and_agent_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_run(
        self: PlannerExecutor,
        state: AgentState,
        *,
        context: ToolContext,
        prior_context: list[dict[str, str]] | None = None,
        trace_emitter: Any = None,
    ) -> AgentRunResult:
        fallback_step = {
            "stage": "agent_step",
            "phase": "fallback",
            "status": "error",
            "summary": "规划输出格式异常",
            "step": 0,
        }
        if trace_emitter is not None:
            await trace_emitter(fallback_step)
        state.add_trace(phase="fallback", status="error", elapsed_ms=0, summary="规划输出格式异常")
        state.fallback_to_g2 = True
        state.fallback_reason = "规划输出格式异常"
        state.final_ready = True
        return AgentRunResult(
            state=state,
            trace=state.to_trace(),
            evidence=[],
            version_context=None,
            process_context=[],
            clarification=None,
            fallback_to_g2=True,
            fallback_reason="规划输出格式异常",
        )

    monkeypatch.setattr(PlannerExecutor, "run", fake_run)
    host = SimpleNamespace(
        deepseek=None,
        embedding=None,
        reranker=None,
        bm25=None,
        retriever_factory=lambda *_args, **_kwargs: _EmptyRetriever(),
        version_resolver=_FakeResolver(),
        registry_factory=build_default_registry,
        agent_max_steps=1,
    )
    collector: list[dict[str, Any]] = []
    outcome = await execute_g3(
        host,
        SimpleNamespace(),  # type: ignore[arg-type]
        question="测试问题",
        slots=QuerySlots(student_type="本科生"),
        clarification_asked=False,
        prior_context=[],
        hooks=None,
        stream_tokens=False,
        allow_fallback_to_g2=False,
        trace_steps=collector,
    )

    assert outcome.trace["fallback_suppressed"] is True
    assert outcome.trace["agent"]["fallback_to_g2"] is False
    assert not any(
        step.get("stage") == "agent_step" and step.get("phase") == "fallback"
        for step in collector
    )
    assert not any(step.get("phase") == "fallback" for step in outcome.trace["agent"]["steps"])


@pytest.mark.asyncio
async def test_title_refinement_runs_in_background_with_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    finished = asyncio.Event()

    async def fake_refine(*args: Any, **kwargs: Any) -> None:
        started.set()
        await asyncio.sleep(0.2)
        finished.set()
        return None

    monkeypatch.setattr(service_module, "maybe_refine_session_title", fake_refine)

    class FakeSession:
        async def __aenter__(self) -> FakeSession:
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

        async def get(self, model: Any, session_id: int) -> SimpleNamespace:
            return SimpleNamespace(id=session_id, title="原规则标题")

    service = QAService(
        deepseek=SimpleNamespace(is_configured=True),
        embedding=None,
        reranker=None,
        session_factory=FakeSession,
    )
    before = time.perf_counter()
    service._schedule_title_refinement(session_id=1, question="这是一个超过二十个字符的问题用于测试标题精炼")
    elapsed = time.perf_counter() - before
    assert elapsed < 0.1
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await asyncio.wait_for(finished.wait(), timeout=1.0)
    await asyncio.gather(*list(service._background_tasks))
