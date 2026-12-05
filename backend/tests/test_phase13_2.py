"""Phase 13.2：引用连续编号、缺失引用降噪与会话标题生成。"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.grounding.citation_verifier import verify_citations
from app.services.qa.pipelines import PipelineOutcome, build_eval_result
from app.services.qa.session_store import (
    build_rule_session_title,
    clean_llm_session_title,
    generate_llm_session_title,
    maybe_refine_session_title,
)
from app.services.retrieval.types import Evidence

LONG_QUESTION = (
    "请问《浙江财经大学本科学生奖学金评审办法》"
    "（浙财大〔2026〕340号）中奖学金申请需要哪些材料？"
)


def _evidence(index: int) -> Evidence:
    return Evidence(
        index=index,
        source_type="正式政策",
        content=f"证据 {index}",
        doc_title=f"政策 {index}",
        doc_id=index,
        chunk_id=index,
    )


class _FailingTitleDeepSeek:
    is_configured = True

    async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
        raise TimeoutError("模拟标题生成超时")


class _FakeDb:
    def __init__(self, record_count: int = 1) -> None:
        self.record_count = record_count
        self.committed = False

    async def scalar(self, _statement: Any) -> int:
        return self.record_count

    async def commit(self) -> None:
        self.committed = True


def test_citation_indices_are_renumbered_contiguously() -> None:
    evidence = [_evidence(index) for index in (1, 2, 9, 10)]

    result = verify_citations(
        "第一点[1]，第二点[2]，第三点【9】，第四点[10]。",
        evidence,
    )

    assert result.answer == "第一点[1]，第二点[2]，第三点【3】，第四点[4]。"
    assert [item["index"] for item in result.citations] == [1, 2, 3, 4]
    assert [item["original_index"] for item in result.citations] == [1, 2, 9, 10]


def test_grouped_and_ranged_markers_are_renumbered() -> None:
    evidence = [_evidence(index) for index in (1, 9, 10)]

    result = verify_citations("综合[1, 9]与[9-10]。", evidence)

    assert result.answer == "综合[1、2]与[2、3]。"
    assert [item["index"] for item in result.citations] == [1, 2, 3]
    assert [item["original_index"] for item in result.citations] == [1, 9, 10]


def test_eval_result_uses_original_index_for_evidence_metadata() -> None:
    evidence = [_evidence(index) for index in (1, 2, 9, 10)]
    verification = verify_citations("结论以第九条为准[9]。", evidence)
    outcome = PipelineOutcome(
        answer=verification.answer,
        citations=verification.citations,
        evidence=evidence,
    )

    result = build_eval_result(
        question="奖学金怎么申请？",
        mode="G2",
        outcome=outcome,
        started=time.perf_counter(),
    )

    assert result.citations[0]["index"] == 1
    assert result.citations[0]["original_index"] == 9
    assert result.citations[0]["doc_id"] == 9


def test_meta_and_limitation_sentences_are_not_reported_as_missing() -> None:
    answer = (
        "# 结论\n"
        "## 申请条件\n"
        "本次证据池未包含2026年校历安排。\n"
        "无法依据现有证据确认具体截止时间。\n"
        "申请材料如下：\n"
        "- 成绩单（需查阅学校教务系统）\n"
        "身份冲突时以学校最终认定为准。\n"
        "报到日期为2026年3月15日。\n"
    )

    result = verify_citations(answer, [])

    assert result.missing_citation_sentences == ["报到日期为2026年3月15日。"]


def test_limitation_only_answer_has_no_missing_citation_warning() -> None:
    answer = (
        "# 结论\n"
        "本次证据池未包含2026年校历安排。\n"
        "无法依据现有证据确认具体截止时间。\n"
        "申请材料如下：\n"
    )

    result = verify_citations(answer, [])

    assert result.missing_citation_sentences == []
    assert not any("部分结论缺少原文引用" in warning for warning in result.warnings)


def test_rule_session_title_strips_doc_number_without_half_cut() -> None:
    title = build_rule_session_title(LONG_QUESTION)

    assert title == "本科学生奖学金评审办法：奖学金申请需要哪些材料"
    assert len(title) <= 24
    assert "浙财大" not in title
    assert "340" not in title


def test_rule_session_title_removes_bare_doc_number_safely() -> None:
    title = build_rule_session_title(
        "咨询一下浙财大〔2026〕12345号文件规定的奖学金申请截止时间是什么时候"
    )

    assert "12345" not in title
    assert not title.endswith(("1", "12"))
    assert len(title) <= 24


def test_clean_llm_session_title_strips_quotes_and_prefix() -> None:
    assert clean_llm_session_title("标题：“奖学金申请材料”。") == "奖学金申请材料"
    assert clean_llm_session_title("  ") is None


@pytest.mark.asyncio
async def test_llm_title_failure_keeps_rule_title() -> None:
    rule_title = build_rule_session_title(LONG_QUESTION)
    qa_session = SimpleNamespace(id=1, title=rule_title)
    db = _FakeDb()

    refined = await maybe_refine_session_title(
        db,  # type: ignore[arg-type]
        deepseek=_FailingTitleDeepSeek(),
        qa_session=qa_session,  # type: ignore[arg-type]
        question=LONG_QUESTION,
    )

    assert refined is None
    assert qa_session.title == rule_title
    assert db.committed is False


@pytest.mark.asyncio
async def test_llm_title_timeout_is_silent() -> None:
    class SlowDeepSeek:
        is_configured = True

        async def chat(self, *_args: Any, **_kwargs: Any) -> Any:
            import asyncio

            await asyncio.sleep(10)
            return SimpleNamespace(content="不应出现的标题")

    title = await generate_llm_session_title(
        SlowDeepSeek(),
        "奖学金申请需要哪些材料以及评审流程是什么",
        timeout_seconds=0.01,
    )

    assert title is None
