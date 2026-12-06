"""Phase 8.4 检索、版本解析、引用核验与消融隔离回归测试。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.services.agent import tools as tools_module
from app.services.grounding.citation_verifier import verify_citations
from app.services.ingestion.chunker import estimate_token_count
from app.services.llm.client import CallMetadata
from app.services.llm.deepseek import ChatResult, DeepSeekClient
from app.services.qa.ablation import AblationConfig
from app.services.qa.prompts import format_version_context
from app.services.qa.service import QAService, _looks_like_abstention
from app.services.retrieval import version_resolver as version_resolver_module
from app.services.retrieval.ranking import trim_by_token_budget
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    RetrievalBundle,
    RetrievalCandidate,
    VersionContext,
    VersionDocument,
    VersionRelationInfo,
)


def _evidence(index: int) -> Evidence:
    return Evidence(
        index=index,
        source_type="正式政策",
        content=f"证据 {index}",
        doc_title=f"文档 {index}",
    )


def test_daily_comparison_questions_stay_in_policy_qa() -> None:
    assert extract_slots("国家奖学金和省政府奖学金有什么区别").intent == "policy_qa"
    assert extract_slots("不同年级的体测要求").intent == "policy_qa"
    assert extract_slots("电子版成绩单怎么打印").intent != "version_check"


def test_version_compare_requires_version_context() -> None:
    slots = extract_slots("2021年版和2025年版的奖学金办法有什么区别")
    assert slots.intent == "version_compare"


def test_two_digit_grade_is_normalized() -> None:
    assert extract_slots("22级奖学金怎么申请").grade == "2022"
    assert extract_slots("23级研究生体测要求").grade == "2023"


def test_multiple_quoted_titles_and_title_version_year() -> None:
    documents = [
        SimpleNamespace(id=1, title="浙江财经大学奖学金评审办法"),
        SimpleNamespace(id=2, title="浙江财经大学助学金管理办法"),
    ]
    matched = version_resolver_module._matching_document_ids(  # noqa: SLF001
        "《奖学金评审办法》和《助学金管理办法》有什么区别？",
        QuerySlots(intent="version_compare"),
        documents,
    )
    assert matched == {1, 2}

    document = SimpleNamespace(
        title="浙江财经大学奖学金评审办法（2025年修订）",
        doc_number=None,
        issue_date=date(2022, 1, 1),
    )
    assert (
        version_resolver_module._version_year_from_document(document)  # noqa: SLF001
        == "2025"
    )


def test_normalize_policy_title_strips_version_suffixes() -> None:
    base = "浙江财经大学学生奖学金评审办法"
    assert (
        version_resolver_module.normalize_policy_title(f"{base}（2021年版）")
        == base
    )
    assert (
        version_resolver_module.normalize_policy_title(f"{base}(2025年修订)")
        == base
    )


def test_conflict_detection_ignores_mutually_exclusive_scopes() -> None:
    def info(grade: str) -> Any:
        return version_resolver_module._DocInfo(  # noqa: SLF001
            document=SimpleNamespace(
                title="同一事项评审办法",
                status="effective",
                applicable_grades=[grade],
                applicable_student_types=["本科生"],
            ),
            normalized_title="同一事项评审办法",
            version_year="2025",
        )

    assert (
        version_resolver_module._detect_conflicts(  # noqa: SLF001
            [info("2022"), info("2023")]
        )
        == []
    )
    assert version_resolver_module._detect_conflicts(  # noqa: SLF001
        [info("2022"), info("all")]
    ) == ["同一事项评审办法"]


def test_format_version_context_filters_unrelated_documents() -> None:
    context = VersionContext(
        matched_documents=[
            VersionDocument(
                id=1,
                title="现行办法",
                doc_number=None,
                status="effective",
                issue_date=None,
                source_url=None,
            ),
            VersionDocument(
                id=2,
                title="无关办法",
                doc_number=None,
                status="effective",
                issue_date=None,
                source_url=None,
            ),
            VersionDocument(
                id=3,
                title="目标旧版",
                doc_number=None,
                status="repealed",
                issue_date=None,
                source_url=None,
                is_target=True,
            ),
        ],
        relations=[
            VersionRelationInfo(
                new_doc_id=1,
                old_doc_id=3,
                relation_type="replaces",
                evidence_clause="原《目标旧版》同时废止",
            )
        ],
    )
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="现行办法条款",
            doc_title="现行办法",
            doc_id=1,
        )
    ]

    text = format_version_context(context, evidence)

    assert "id=1" in text
    assert "id=3" in text
    assert "id=2" not in text


def test_trim_by_token_budget_truncates_instead_of_dropping_top1() -> None:
    candidate = RetrievalCandidate(
        key="a",
        source_type="正式政策",
        content="勤工助学" * 500,
        doc_title="长条款",
    )

    trimmed = trim_by_token_budget([candidate], budget=50)

    assert len(trimmed) == 1
    assert trimmed[0].content != candidate.content
    assert estimate_token_count(trimmed[0].content) <= 50


def test_citation_verifier_supports_grouped_and_ranged_formats() -> None:
    evidence = [_evidence(1), _evidence(2), _evidence(3)]
    formats = {
        "结论[1, 2]。": [1, 2],
        "结论[1、2]。": [1, 2],
        "结论[1-3]。": [1, 2, 3],
        "结论【1】。": [1],
    }

    for answer, expected in formats.items():
        result = verify_citations(answer, evidence)
        assert [item["index"] for item in result.citations] == expected
        assert result.has_valid_citation is True


def test_citation_verifier_removes_invalid_original_substring() -> None:
    result = verify_citations("结论[007]。", [_evidence(1)])

    assert result.invalid_indices == [7]
    assert "[007]" not in result.answer
    assert "7]" not in result.answer


def test_missing_citation_detects_numeric_facts() -> None:
    result = verify_citations("报到日期为2026年3月15日。", [])

    assert result.missing_citation_sentences


def test_long_cited_answer_with_local_missing_notice_is_not_abstention() -> None:
    answer = (
        "未检索到2026年校历窗口，但根据现行《奖学金评审办法》[1]，"
        "奖学金申请需提交申请表、成绩单与相关证明材料，"
        "具体受理时间以学校当年通知为准，建议提前准备并关注学生工作部后续公告。"
    )

    assert _looks_like_abstention(answer) is False
    assert _looks_like_abstention("未检索到相关证据。") is True


def test_bold_heading_refusal_with_numbered_evidence_is_abstention() -> None:
    answer = (
        "**核心结论**：现有编号证据中**没有**国家助学贷款申请截止日期、"
        "受理窗口及逾期处理方式的相关规定，无法给出确切的截止时间[1]。"
    )

    assert _looks_like_abstention(answer) is True


def test_identity_hint_then_heading_refusal_is_abstention() -> None:
    answer = (
        "该项政策主要适用于研究生培养与导师管理，以下内容供参考。\n\n"
        "## 核心结论\n\n"
        "现有编号证据中**没有**专门规定“研究生导师双选”流程的条款，"
        "相关证据仅涉及导师职责划分与培养环节管理，"
        "未涵盖双选报名、时间安排及结果公示等事项[1][2]。"
    )

    assert _looks_like_abstention(answer) is True


def test_trailing_local_missing_notice_is_not_abstention() -> None:
    answer = (
        "根据《浙江财经大学本科学生奖学金评审办法》[1]，本科生申请奖学金"
        "需满足学业成绩与综合测评条件，并按学院通知提交申请表、成绩单等材料。"
        "\n\n**注意事项**：现有证据中未提及具体咨询电话，建议通过学生工作部官网查询。"
    )

    assert _looks_like_abstention(answer) is False


class _ExplodingResolver:
    async def resolve(self, *_args: Any, **_kwargs: Any) -> VersionContext:
        raise AssertionError("A2 消融不应调用版本解析")


class _EmptyScalars:
    def __iter__(self) -> Any:
        return iter(())


class _FakeSession:
    async def scalars(self, _statement: Any) -> _EmptyScalars:
        return _EmptyScalars()


class _StubDeepSeek:
    is_configured = True

    async def chat(
        self,
        _messages: list[dict[str, str]],
        **_kwargs: Any,
    ) -> ChatResult:
        return ChatResult(
            content="奖学金申请条件以原文为准[1]。",
            metadata=CallMetadata(provider="stub", model="stub"),
        )


@pytest.mark.asyncio
async def test_a2_ablation_passes_empty_version_context() -> None:
    captured: list[VersionContext] = []
    evidence = [_evidence(1)]

    class CapturingRetriever:
        async def retrieve(
            self,
            _question: str,
            _slots: QuerySlots,
            version_context: VersionContext,
        ) -> RetrievalBundle:
            captured.append(version_context)
            return RetrievalBundle(policy_evidence=evidence, trace={})

    def factory(_session: Any, **_kwargs: Any) -> CapturingRetriever:
        return CapturingRetriever()

    service = QAService(
        deepseek=_StubDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=factory,
        version_resolver=_ExplodingResolver(),
    )

    outcome = await service._execute_g2(  # noqa: SLF001
        _FakeSession(),  # type: ignore[arg-type]
        "奖学金怎么申请",
        extract_slots("奖学金怎么申请"),
        hooks=None,
        stream_tokens=False,
        ablation=AblationConfig(name="A2", disable_version_filter=True),
    )

    assert outcome.answer
    assert len(captured) == 1
    assert captured[0].valid_doc_ids == []
    assert captured[0].matched_documents == []


@pytest.mark.asyncio
async def test_http_client_honors_retry_after_header() -> None:
    calls = {"count": 0}
    delays: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "2"},
                json={"error": "rate limited"},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "重试成功"}}]},
        )

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = DeepSeekClient(
        api_key="test-key",
        base_url="https://example.invalid",
        model="test-model",
        max_retries=1,
        backoff_base_seconds=0.1,
        client=http_client,
        sleep=record_sleep,
    )

    result = await client.chat([{"role": "user", "content": "你好"}])
    await client.aclose()
    await http_client.aclose()

    assert result.content == "重试成功"
    assert calls["count"] == 2
    assert delays == [2.0]


def test_parse_clause_number_supports_hundreds() -> None:
    assert tools_module._parse_clause_number("第一百零一条") == 101
    assert tools_module._parse_clause_number("一百一十") == 110
    assert tools_module._clause_core("第一百零一条") == "101"


def test_diff_evidence_keeps_old_and_new_changed_pairs() -> None:
    old_document = SimpleNamespace(
        id=1,
        title="旧办法",
        doc_number=None,
        status="repealed",
        source_url=None,
        source_portal=None,
    )
    new_document = SimpleNamespace(
        id=2,
        title="新办法",
        doc_number=None,
        status="effective",
        source_url=None,
        source_portal=None,
    )
    diff = {
        "changed": [
            {
                "clause_number": "第一条",
                "section_title": None,
                "old_content": "旧条款",
                "new_content": "新条款",
            }
        ],
        "added": [],
        "removed": [],
    }

    evidence = tools_module._diff_evidence(old_document, new_document, diff)

    assert [item.content for item in evidence] == ["旧条款", "新条款"]
    assert [item.doc_id for item in evidence] == [1, 2]
