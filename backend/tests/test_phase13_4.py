"""Phase 13.4：Planner 政策目录、doc_id 锚定、全角引用与会话标题收尾。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.policy import PolicyChunk, PolicyDocument
from app.services.agent.prompts import (
    PLANNER_SYSTEM_PROMPT,
    build_planner_messages,
)
from app.services.agent.state import AgentState
from app.services.agent.tools import ToolContext, build_default_registry
from app.services.grounding.citation_verifier import verify_citations
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.qa.session_store import (
    LLM_TITLE_MAX_TOKENS,
    build_rule_session_title,
    generate_llm_session_title,
)
from app.services.retrieval.bm25_index import Bm25Hit, Bm25PolicyEntry
from app.services.retrieval.hybrid_retriever import HybridRetriever
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    VersionContext,
    VersionDocument,
)

ANCHOR_TITLE = "浙江财经大学本科生奖学金评定办法"
OTHER_TITLE = "浙江财经大学综合测评办法"
CLAUSE_NAMES = ["第一条", "第二条", "第三条", "第四条", "第五条"]


def _evidence(index: int) -> Evidence:
    return Evidence(
        index=index,
        source_type="正式政策",
        content=f"证据 {index}",
        doc_title=f"政策 {index}",
        doc_id=index,
        chunk_id=index,
    )


def _version_document(
    doc_id: int,
    title: str,
    *,
    status: str = "effective",
) -> VersionDocument:
    return VersionDocument(
        id=doc_id,
        title=title,
        doc_number=f"浙财大〔2025〕{doc_id}号",
        status=status,
        issue_date=None,
        source_url=None,
    )


def test_planner_payload_injects_compact_policy_catalog() -> None:
    state = AgentState(
        question="保研需要什么条件？",
        slots=QuerySlots(),
        version_context=VersionContext(
            valid_doc_ids=[1, 2],
            matched_documents=[
                _version_document(1, "浙江财经大学推荐优秀应届本科毕业生免试攻读研究生工作实施办法"),
                _version_document(2, "浙江财经大学本科生学籍管理规定"),
                _version_document(3, "浙江财经大学旧版推免办法", status="repealed"),
            ],
        ),
    )

    payload = json.loads(
        build_planner_messages(state, build_default_registry())[1]["content"]
    )

    assert payload["policy_catalog"] == [
        "1:推荐优秀应届本科毕业生免试攻读研究生工作实施办法",
        "2:本科生学籍管理规定",
    ]
    assert all("浙江财经大学" not in item for item in payload["policy_catalog"])
    assert "policy_catalog" in PLANNER_SYSTEM_PROMPT


def test_planner_payload_skips_empty_policy_catalog() -> None:
    state = AgentState(question="通用问题", slots=QuerySlots())

    payload = json.loads(
        build_planner_messages(state, build_default_registry())[1]["content"]
    )

    assert "policy_catalog" not in payload


def test_baoyan_colloquialism_maps_to_tuimian_topic() -> None:
    assert extract_slots("保研需要满足什么条件？").policy_topic == "推免"


@pytest_asyncio.fixture
async def policy_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


class FakeBM25:
    def __init__(self, entries: list[Bm25PolicyEntry]) -> None:
        self.entries = entries

    def search_policy(
        self,
        query: str,
        *,
        valid_doc_ids: set[int] | None,
        top_k: int = 20,
    ) -> list[Bm25Hit]:
        hits = [
            Bm25Hit(entry=entry, score=1.0)
            for entry in self.entries
            if valid_doc_ids is None or entry.document_id in valid_doc_ids
        ]
        return hits[:top_k]


class FakeReranker:
    is_configured = True

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
    ) -> RerankOutcome:
        items = [RerankItem(index=index, score=0.9) for index in range(len(documents))]
        return RerankOutcome(
            items=items[: top_n or len(items)],
            metadata=CallMetadata(provider="fake", model="fake-reranker"),
            fallback_used=False,
        )


class DisabledEmbedding:
    is_configured = False


class StaticResolver:
    def __init__(self, context: VersionContext) -> None:
        self.context = context

    async def resolve(self, *_args: Any, **_kwargs: Any) -> VersionContext:
        return self.context


async def _seed_documents(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int, list[Bm25PolicyEntry]]:
    async with factory() as session:
        anchor = PolicyDocument(
            title=ANCHOR_TITLE,
            doc_number="浙财大〔2025〕10号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/scholarship.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="a" * 64,
        )
        other = PolicyDocument(
            title=OTHER_TITLE,
            doc_number="浙财大〔2025〕11号",
            source_portal="open",
            source_url="https://open.zufe.edu.cn/info/evaluation.htm",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            content_hash="b" * 64,
        )
        session.add_all([anchor, other])
        await session.flush()

        anchor_chunks = [
            PolicyChunk(
                document_id=anchor.id,
                clause_number=clause,
                section_title="第二章 申请条件",
                content=f"{clause} 本科生奖学金申请条件、评审材料与办理流程说明。",
                chunk_index=index,
                metadata_json={},
            )
            for index, clause in enumerate(CLAUSE_NAMES)
        ]
        other_chunks = [
            PolicyChunk(
                document_id=other.id,
                clause_number="第一条",
                section_title="第一章 总则",
                content="第一条 综合测评成绩计算与排名规则。",
                chunk_index=0,
                metadata_json={},
            )
        ]
        session.add_all([*anchor_chunks, *other_chunks])
        await session.commit()

        entries = [
            Bm25PolicyEntry(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                title=anchor.title if chunk.document_id == anchor.id else other.title,
                doc_number=(
                    anchor.doc_number if chunk.document_id == anchor.id else other.doc_number
                ),
                clause_number=chunk.clause_number,
                section_title=chunk.section_title,
                content=chunk.content,
                status="effective",
                source_url=(
                    anchor.source_url if chunk.document_id == anchor.id else other.source_url
                ),
                source_portal="open",
            )
            for chunk in [*anchor_chunks, *other_chunks]
        ]
        return anchor.id, other.id, entries


@pytest.mark.asyncio
async def test_search_policy_doc_id_anchors_document_and_completes_clauses(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    anchor_id, other_id, entries = await _seed_documents(policy_db)
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=DisabledEmbedding(),
        reranker=FakeReranker(),
        deepseek=None,
        bm25=FakeBM25(entries),
        include_notices=False,
    )
    state = AgentState(
        question="奖学金申请需要满足哪些条件？",
        slots=QuerySlots(student_type="本科生"),
    )

    async with policy_db() as session:
        retriever.session = session
        context = ToolContext(
            db=session,
            retriever=retriever,
            version_resolver=StaticResolver(
                VersionContext(valid_doc_ids=[anchor_id, other_id])
            ),
        )
        result = await build_default_registry().execute(
            "search_policy",
            {"query": "奖学金申请条件", "doc_id": anchor_id},
            state=state,
            context=context,
        )

    assert state.version_context is not None
    assert state.version_context.anchor_doc_ids == [anchor_id]
    policy_trace = result.data["trace"]["policy"]
    assert policy_trace["anchored"] is True
    assert policy_trace["anchor_completion"] == "full_document"
    anchor_evidence = [item for item in result.evidence if item.doc_id == anchor_id]
    assert [item.clause_number for item in anchor_evidence] == CLAUSE_NAMES
    assert len(result.evidence) == len(anchor_evidence) + policy_trace[
        "cross_document_evidence_count"
    ]


def test_fullwidth_citations_are_normalized_and_duplicates_merged() -> None:
    evidence = [_evidence(1), _evidence(2)]

    result = verify_citations("第一点［1］，第二点[2]，第三点［1］[1]。", evidence)

    assert result.answer == "第一点[1]，第二点[2]，第三点[1]。"
    assert [item["index"] for item in result.citations] == [1, 2]


def test_lenticular_citations_are_normalized_to_halfwidth() -> None:
    evidence = [_evidence(1), _evidence(2)]

    result = verify_citations("第一点[1]，第二点【2】。", evidence)

    assert result.answer == "第一点[1]，第二点[2]。"
    assert [item["index"] for item in result.citations] == [1, 2]


def test_cited_colon_intro_lets_following_list_items_inherit_citation() -> None:
    answer = (
        "须同时满足以下各项 [1]：\n"
        "- 综合素质测评排名位于专业前10%；\n"
        "- 当学年课程考核无不及格记录且未受纪律处分。\n"
    )

    result = verify_citations(answer, [_evidence(1)])

    assert result.missing_citation_sentences == []


def test_uncited_colon_intro_still_reports_missing_list_items() -> None:
    answer = "须同时满足以下各项：\n- 综合素质测评排名位于专业前10%。\n"

    result = verify_citations(answer, [])

    assert result.missing_citation_sentences == ["综合素质测评排名位于专业前10%。"]


def test_rule_session_title_truncates_stripped_book_topic() -> None:
    title = build_rule_session_title(
        "《浙江财经大学全日制本科学生综合素质测评实施办法（2025年修订）》怎么样"
    )

    assert "浙江财经大学" not in title
    assert len(title) <= 24
    assert title.startswith("全日制本科学生")


@pytest.mark.asyncio
async def test_llm_title_uses_expanded_token_budget() -> None:
    class CapturingDeepSeek:
        is_configured = True

        def __init__(self) -> None:
            self.max_tokens: int | None = None

        async def chat(
            self,
            messages: list[dict[str, str]],
            *,
            temperature: float = 0.1,
            max_tokens: int | None = None,
        ) -> Any:
            self.max_tokens = max_tokens
            return SimpleNamespace(content="奖学金申请条件")

    deepseek = CapturingDeepSeek()

    title = await generate_llm_session_title(
        deepseek,
        "奖学金申请需要哪些材料以及评审流程是什么",
    )

    assert deepseek.max_tokens == LLM_TITLE_MAX_TOKENS == 128
    assert title == "奖学金申请条件"


def test_semicolon_joined_clauses_do_not_trigger_false_missing_citation() -> None:
    answer = "申请人学业成绩需达到专业前20%；综合素质测评需达到良好以上[1]。"
    result = verify_citations(answer, [_evidence(1)])

    assert result.missing_citation_sentences == []
    assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_paragraph_end_citation_covers_preceding_sentences() -> None:
    short_para = (
        "奖学金评审原则上每学年开展一次。"
        "申请学生须在规定期限内提交申请表。"
        "评审结果将在学院网站公示3天[1]。"
    )
    long_para = (
        "第一条规定了本科生应当按期办理注册手续。"
        "学生须在开学后两周内完成缴费与报到。"
        "因故不能按期报到者须提前向学院履行请假手续。"
        "未请假逾期两周不注册者按自动退学处理[1]。"
    )
    for answer in (short_para, long_para):
        result = verify_citations(answer, [_evidence(1)])
        assert result.missing_citation_sentences == []
        assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_long_paragraph_trailing_disclaimer_inherits_citation_from_factual_tail() -> None:
    answer = (
        "第一条规定了本科生应当按期办理注册手续。"
        "学生须在开学后两周内完成缴费与报到。"
        "因故不能按期报到者须提前向学院履行请假手续[1]。"
        "具体以学校最新通知为准。"
    )
    result = verify_citations(answer, [_evidence(1)])

    assert result.missing_citation_sentences == []
    assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_calendar_intro_with_subheadings_and_disclaimer_no_false_positive() -> None:
    answer = (
        "2026-2027学年校历关键安排如下[1]。\n\n"
        "### 第一学期\n"
        "- 9月1日：老生报到注册。\n"
        "- 9月14日：本科新生报到。\n\n"
        "### 第二学期\n"
        "- 2月28日：学生报到注册。\n\n"
        "综上，具体安排请以教务系统及学院通知为准。"
    )
    result = verify_citations(answer, [_evidence(1)])

    assert result.missing_citation_sentences == []
    assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_single_uncited_detail_below_threshold_suppresses_warning() -> None:
    answer = (
        "一等奖学金金额为每生每年3000元，须满足学业成绩前10%[1]。\n\n"
        "二等奖学金金额为每生每年2000元，须满足学业成绩前20%[1]。\n\n"
        "三等奖学金金额为每生每年1000元，须满足学业成绩前30%[1]。\n\n"
        "申请截止日期为每年10月15日。"
    )
    result = verify_citations(answer, [_evidence(1)])

    assert result.has_valid_citation is True
    assert len(result.missing_citation_sentences) == 1
    assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_large_uncited_section_and_no_valid_citation_still_warn() -> None:
    partially_cited = (
        "一等奖学金金额为每生每年3000元，须满足学业成绩前10%[1]。\n\n"
        "二等奖学金申请截止时间为2026年10月15日。\n\n"
        "三等奖学金需提交三份纸质申请表与成绩单。"
    )
    partial_res = verify_citations(partially_cited, [_evidence(1)])
    assert partial_res.has_valid_citation is True
    assert len(partial_res.missing_citation_sentences) >= 2
    assert any("部分结论缺少原文引用" in warning for warning in partial_res.warnings)

    uncited_res = verify_citations("报到日期为2026年3月15日。", [_evidence(1)])
    assert uncited_res.has_valid_citation is False
    assert any("部分结论缺少原文引用" in warning for warning in uncited_res.warnings)
