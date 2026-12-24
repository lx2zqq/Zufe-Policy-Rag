"""Phase 6 离线测试：评测指标、统计检验、数据集质检与消融开关。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.metrics import (  # noqa: E402
    answer_correct,
    answer_label,
    bootstrap_ci,
    cohens_kappa,
    compute_metrics,
    mcnemar_exact,
    mrr_at_k,
    normalize_text,
    recall_at_k,
    rule_answer_label,
    summarize_mode,
)
from eval.run_eval import (  # noqa: E402
    _enforce_offline_isolation,
    _map_business_keys,
    write_error_analysis,
    write_stats_tests,
    write_summary_table,
)
from eval.validate_dataset import (  # noqa: E402
    ValidationReport,
    validate_file,
    validate_records,
    validate_records_against_db_rows,
)

from app.core.config import settings  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.models.notice import NoticeSnapshot, ProcessChecklist  # noqa: E402
from app.models.policy import PolicyDocument  # noqa: E402
from app.services.llm.client import CallMetadata  # noqa: E402
from app.services.llm.deepseek import ChatResult  # noqa: E402
from app.services.qa.ablation import resolve_mode  # noqa: E402
from app.services.qa.service import QAService  # noqa: E402
from app.services.retrieval.hybrid_retriever import HybridRetriever  # noqa: E402
from app.services.retrieval.official_web_search import (  # noqa: E402
    official_web_search_configured,
)
from app.services.retrieval.types import (  # noqa: E402
    Evidence,
    QuerySlots,
    RetrievalBundle,
    VersionContext,
)


def _record(**overrides: Any) -> dict[str, Any]:
    record = {
        "id": "test_001",
        "question": "测试问题",
        "category": "事实题",
        "user_slots": {"grade": None, "student_type": "本科生"},
        "gold_answer": "标准答案包含甲和乙。",
        "gold_doc_ids": [1],
        "gold_clauses": ["第一条"],
        "expected_source_type": "正式政策",
        "is_answerable": True,
        "gold_notice_ids": [],
        "gold_keywords": ["甲", "乙"],
        "tags": [],
        "forbidden_doc_ids": [],
    }
    record.update(overrides)
    return record


def _prediction(record: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    prediction = {
        "id": record["id"],
        "mode": "G2",
        "answer": "标准答案包含甲和乙。",
        "abstained": False,
        "citations": [
            {
                "index": 1,
                "doc_id": 1,
                "notice_id": None,
                "source_type": "正式政策",
                "status": "effective",
                "is_expired": False,
            }
        ],
        "retrieved": [
            {
                "rank": 1,
                "doc_id": 1,
                "notice_id": None,
                "source_type": "正式政策",
                "status": "effective",
                "is_expired": False,
            }
        ],
        "latency_ms": 1000,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "error": None,
    }
    prediction.update(overrides)
    return prediction


# ---------------------------------------------------------------------------
# 指标
# ---------------------------------------------------------------------------


def test_recall_and_mrr_document_level() -> None:
    record = _record(gold_doc_ids=[1, 2], gold_clauses=["第一条", "第二条"])
    prediction = _prediction(
        record,
        retrieved=[
            {"rank": 1, "doc_id": 1, "source_type": "正式政策"},
            {"rank": 2, "doc_id": 1, "source_type": "正式政策"},
            {"rank": 3, "doc_id": 2, "source_type": "正式政策"},
        ],
    )
    assert recall_at_k(prediction, record, 1) == 0.5
    assert recall_at_k(prediction, record, 3) == 1.0
    assert mrr_at_k(prediction, record, 3) == 1.0

    second_only = _prediction(
        record,
        retrieved=[
            {"rank": 1, "doc_id": 3, "source_type": "正式政策"},
            {"rank": 2, "doc_id": 2, "source_type": "正式政策"},
        ],
    )
    assert mrr_at_k(second_only, record, 3) == 0.5
    assert recall_at_k(second_only, record, 3) == 0.5


def test_answer_and_citation_metrics() -> None:
    record = _record(gold_keywords=["甲", "乙"])
    prediction = _prediction(record)
    assert answer_correct(prediction, record) is True

    wrong = _prediction(record, answer="完全无关的内容。")
    assert answer_correct(wrong, record) is False

    metrics = summarize_mode([prediction], [record])
    assert metrics["answer_accuracy"] == 1.0
    assert metrics["citation_accuracy"] == 1.0
    assert metrics["citation_coverage"] == 1.0
    assert metrics["source_type_accuracy"] == 1.0


def test_normalize_text_strips_markdown_formatting() -> None:
    assert normalize_text("已有**二次**转换、*休学*或`退学`。") == "已有二次转换休学或退学"

    record = _record(gold_keywords=["二次转换", "休学", "退学"])
    prediction = _prediction(
        record,
        answer="已有**二次**转换；正在休学或应予以__退学__。",
    )
    assert answer_correct(prediction, record) is True


def test_unanswerable_abstention_metrics() -> None:
    record = _record(
        id="test_u",
        category="不可回答题",
        is_answerable=False,
        gold_doc_ids=[],
        gold_clauses=[],
        expected_source_type="无",
        gold_keywords=[],
    )
    abstained = _prediction(record, answer="未在公开材料中找到，无法回答。", abstained=True)
    answered = _prediction(record, answer="根据规定可以办理。", abstained=False)
    assert answer_correct(abstained, record) is True
    assert answer_correct(answered, record) is False

    metrics = summarize_mode([abstained, answered], [record, record])
    assert metrics["abstention_accuracy"] == 0.5
    assert metrics["false_answer_rate"] == 0.5


def test_version_and_temporal_metrics() -> None:
    version_record = _record(
        id="v1",
        category="版本冲突题",
        gold_doc_ids=[7],
        gold_clauses=["第十八条"],
        gold_keywords=["废止"],
        tags=["old_version_status"],
        forbidden_doc_ids=[9],
    )
    version_prediction = _prediction(
        version_record,
        answer="2020版仍然有效。",
        citations=[
            {
                "index": 1,
                "doc_id": 9,
                "source_type": "正式政策",
                "status": "repealed",
                "is_expired": False,
            }
        ],
        retrieved=[{"rank": 1, "doc_id": 9, "source_type": "正式政策", "status": "repealed"}],
    )
    notice_record = _record(
        id="n1",
        category="时效通知题",
        gold_doc_ids=[],
        gold_clauses=[],
        expected_source_type="时效通知",
        gold_notice_ids=[8],
        gold_keywords=["9月14日"],
    )
    notice_prediction = _prediction(
        notice_record,
        answer="2026年9月14日发放。",
        citations=[
            {
                "index": 1,
                "notice_id": 8,
                "source_type": "时效通知",
                "status": "active",
                "is_expired": False,
            },
            {
                "index": 2,
                "notice_id": 999,
                "source_type": "时效通知",
                "status": "expired",
                "is_expired": True,
            },
        ],
        retrieved=[{"rank": 1, "notice_id": 8, "source_type": "时效通知"}],
    )
    metrics = summarize_mode(
        [version_prediction, notice_prediction],
        [version_record, notice_record],
    )
    assert metrics["old_version_misuse_rate"] == 1.0
    assert metrics["version_conflict_accuracy"] == 0.0
    assert metrics["old_version_status_accuracy"] == 0.0
    assert metrics["notice_hit_rate"] == 1.0
    assert metrics["expired_info_misuse_rate"] == 0.5
    assert metrics["source_type_accuracy"] == 1.0


# ---------------------------------------------------------------------------
# 统计检验
# ---------------------------------------------------------------------------


def test_mcnemar_exact_known_value() -> None:
    expected = 2 * (1 + 12 + 66) / (2**12)
    assert mcnemar_exact(10, 2) == pytest.approx(expected)
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(5, 5) == 1.0


def test_bootstrap_ci_is_deterministic() -> None:
    values = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0]
    first = bootstrap_ci(values, samples=200, seed=7)
    second = bootstrap_ci(values, samples=200, seed=7)
    assert first == second
    assert first["mean"] == pytest.approx(sum(values) / len(values))
    assert first["ci_low"] <= first["mean"] <= first["ci_high"]


def test_cohens_kappa_perfect_and_chance() -> None:
    perfect = cohens_kappa(["correct", "correct", "wrong"], ["correct", "correct", "wrong"])
    assert perfect["kappa"] == 1.0
    chance = cohens_kappa(
        ["correct", "correct", "wrong", "wrong"],
        ["correct", "wrong", "correct", "wrong"],
    )
    assert chance["kappa"] == pytest.approx(0.0)
    assert chance["observed_agreement"] == 0.5


def test_compute_metrics_groups_modes_and_mcnemar() -> None:
    record = _record()
    g2 = _prediction(record, mode="G2")
    g0 = _prediction(record, mode="G0", answer="错误回答", citations=[], retrieved=[])
    result = compute_metrics([g2, g0], [record], modes=["G0", "G2"], bootstrap_samples=50)
    assert result["modes"] == ["G0", "G2"]
    assert set(result["summary"]) == {"G0", "G2"}
    pair = result["mcnemar"]["G0_vs_G2"]
    assert pair["b"] == 0
    assert pair["c"] == 1
    assert 0 <= pair["p_value"] <= 1


# ---------------------------------------------------------------------------
# 数据集质检
# ---------------------------------------------------------------------------


def test_validate_dataset_accepts_valid_and_rejects_invalid(tmp_path: Path) -> None:
    valid = _record()
    report = validate_records([valid], source="valid")
    assert report.ok

    duplicate = _record()
    report = validate_records([valid, duplicate], source="duplicate")
    assert not report.ok
    assert any("重复" in error for error in report.errors)

    invalid = _record(category="未知题型", gold_doc_ids=[])
    report = validate_records([invalid], source="invalid")
    assert not report.ok

    path = tmp_path / "bad.jsonl"
    path.write_text("{not-json}\n", encoding="utf-8")
    file_report = validate_file(path)
    assert not file_report.ok


# ---------------------------------------------------------------------------
# 消融开关
# ---------------------------------------------------------------------------


def test_ask_request_accepts_ablation() -> None:
    from app.schemas.qa import AskRequest

    request = AskRequest.model_validate(
        {"question": "勤工助学临时岗位提前几天申报？", "mode": "G2", "ablation": "A1"}
    )
    assert request.ablation == "A1"


def test_resolve_ablation_modes() -> None:
    assert resolve_mode("A1").execution_mode == "G2"
    assert resolve_mode("A1").ablation.disable_notices is True
    assert resolve_mode("A2").execution_mode == "G2"
    assert resolve_mode("A2").ablation.disable_version_filter is True
    assert resolve_mode("A3").execution_mode == "G3"
    assert resolve_mode("A3").ablation.disable_citation_verify is True
    assert resolve_mode("G2").ablation.disable_notices is False


def test_retriever_skips_notices_when_disabled() -> None:
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=None,
        deepseek=None,
        include_notices=False,
    )

    async def fake_embed(question: str, trace: dict[str, Any]) -> None:
        trace["query_embedding"] = {"status": "not_configured"}
        return None

    async def fake_policy(*_: Any, **__: Any) -> tuple[list[Any], dict[str, Any]]:
        return [], {"ok": True}

    async def fake_notices(*_: Any, **__: Any) -> tuple[list[Any], dict[str, Any]]:
        raise AssertionError("A1 不应调用通知检索")

    retriever._embed_query = fake_embed  # type: ignore[method-assign]
    retriever._retrieve_policy = fake_policy  # type: ignore[method-assign]
    retriever._retrieve_notices = fake_notices  # type: ignore[method-assign]

    import asyncio

    bundle = asyncio.run(retriever.retrieve("勤工助学", QuerySlots(), VersionContext()))
    assert bundle.notice_evidence == []
    assert bundle.trace["include_notices"] is False


def test_retriever_disables_version_filter() -> None:
    retriever = HybridRetriever(
        session=None,  # type: ignore[arg-type]
        embedding_client=None,
        reranker=None,
        deepseek=None,
        apply_version_filter=False,
    )
    records: list[Any] = []

    async def fake_vector(*_: Any, valid_doc_ids: Any, **__: Any) -> list[Any]:
        records.append(valid_doc_ids)
        return []

    class FakeBm25:
        def search_policy(self, *_: Any, valid_doc_ids: Any, **__: Any) -> list[Any]:
            records.append(valid_doc_ids)
            return []

    retriever._vector_policy_candidates = fake_vector  # type: ignore[method-assign]
    retriever.bm25 = FakeBm25()

    import asyncio

    candidates, trace = asyncio.run(
        retriever._retrieve_policy(
            "勤工助学",
            None,
            VersionContext(valid_doc_ids=[1]),
        )
    )
    assert candidates == []
    assert records == [None, None]
    assert trace["version_filter_applied"] is False


@pytest.mark.asyncio
async def test_a3_skips_citation_verification() -> None:
    service = QAService(deepseek=None, embedding=None, reranker=None)
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="第一条 测试条款。",
            doc_title="测试办法",
            clause_number="第一条",
            doc_id=1,
        )
    ]
    answer, citations, warnings, trace, _ = await service._finalize_generated_answer(  # noqa: SLF001
        "依据测试条款[1]，另见无效引用[99]。",
        evidence,
        [],
        hooks=None,
        stream_tokens=False,
        verify_citations_enabled=False,
    )
    assert "[99]" in answer
    assert len(citations) == 1
    assert warnings == []
    assert trace["mode"] == "disabled_by_ablation"


class FakeResolver:
    async def resolve(self, *_: Any, **__: Any) -> VersionContext:
        return VersionContext(valid_doc_ids=[1])


class FakeChatDeepSeek:
    is_configured = True

    async def chat(self, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        return ChatResult(
            content="依据《测试办法》第一条，申请条件如下[1]。",
            metadata=CallMetadata(
                provider="deepseek",
                model="deepseek-chat",
                latency_ms=10,
                prompt_tokens=10,
                completion_tokens=5,
            ),
        )


class FakeEvalRetriever:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls

    async def retrieve(
        self,
        question: str,
        slots: QuerySlots,
        version_context: VersionContext,
    ) -> RetrievalBundle:
        evidence = Evidence(
            index=1,
            source_type="正式政策",
            content="第一条 申请条件。",
            doc_title="测试办法",
            clause_number="第一条",
            doc_id=1,
        )
        return RetrievalBundle(policy_evidence=[evidence], trace={"fake": True})


@pytest_asyncio.fixture
async def eval_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[ProcessChecklist.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.asyncio
async def test_service_evaluate_ablation_flags(
    eval_db: async_sessionmaker[AsyncSession],
) -> None:
    factory_calls: list[dict[str, Any]] = []

    def retriever_factory(_: AsyncSession, **kwargs: Any) -> FakeEvalRetriever:
        factory_calls.append(kwargs)
        return FakeEvalRetriever(factory_calls)

    service = QAService(
        deepseek=FakeChatDeepSeek(),
        embedding=None,
        reranker=None,
        retriever_factory=retriever_factory,
        version_resolver=FakeResolver(),
    )
    async with eval_db() as session:
        a1 = await service.evaluate(session, question="申请条件是什么？", mode="A1")
        a2 = await service.evaluate(session, question="申请条件是什么？", mode="A2")

    assert a1.requested_mode == "A1"
    assert a1.trace["requested_mode"] == "A1"
    assert a1.trace["ablation"]["disable_notices"] is True
    assert factory_calls[0]["include_notices"] is False
    assert a2.requested_mode == "A2"
    assert a2.trace["ablation"]["disable_version_filter"] is True
    assert factory_calls[1]["apply_version_filter"] is False


# ---------------------------------------------------------------------------
# CLI 冒烟：validate_dataset.py 与 run_eval.py --dry-run
# ---------------------------------------------------------------------------


def test_run_eval_dry_run_cli(tmp_path: Path) -> None:
    output_dir = tmp_path / "dry_run"
    command = [
        sys.executable,
        str(REPO_ROOT / "eval" / "run_eval.py"),
        "--dataset",
        str(REPO_ROOT / "eval" / "dataset" / "test_seed.jsonl"),
        "--modes",
        "G0,G1,G2,G3,A1,A2,A3",
        "--limit",
        "6",
        "--dry-run",
        "--out",
        str(output_dir),
    ]
    completed = subprocess.run(
        command,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    summary = (output_dir / "summary_table.md").read_text(encoding="utf-8")
    assert "DRY-RUN" in summary
    assert "G0" in summary and "A3" in summary
    assert "official_web_search_enabled=false" in summary
    stats = json.loads((output_dir / "stats_tests.json").read_text(encoding="utf-8"))
    assert "mcnemar" in stats and "bootstrap" in stats
    assert stats["dry_run"] is True
    assert stats["metadata"]["official_web_search_enabled"] is False
    assert stats["metadata"]["notice_sync_enabled"] is False
    assert "git_commit" in stats["metadata"]
    assert (output_dir / "error_analysis.md").exists()
    predictions = [
        json.loads(line)
        for line in (output_dir / "predictions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(predictions) == 42
    review = (output_dir / "human_review_sample.csv").read_text(encoding="utf-8-sig")
    assert "human_label" in review


# ---------------------------------------------------------------------------
# 业务键解耦、离线隔离、双轨评分与诊断报告
# ---------------------------------------------------------------------------


def test_validate_schema_supports_notice_and_forbidden_business_keys() -> None:
    notice_only_url = _record(
        id="n_url",
        category="时效通知题",
        expected_source_type="时效通知",
        gold_doc_ids=[],
        gold_clauses=[],
        gold_notice_ids=[],
        gold_notice_urls=["https://jwc.zufe.edu.cn/info/1091/8206.htm"],
    )
    forbidden_keys = _record(
        id="f_keys",
        forbidden_doc_ids=[],
        forbidden_doc_numbers=["浙财大学〔2020〕6号"],
        forbidden_source_urls=["https://open.zufe.edu.cn/info/2001/4288.htm"],
    )
    report = validate_records([notice_only_url, forbidden_keys], source="biz-schema")
    assert report.ok, report.errors

    unanswerable_with_notice_url = _record(
        id="u_bad",
        category="不可回答题",
        is_answerable=False,
        expected_source_type="无",
        gold_doc_ids=[],
        gold_clauses=[],
        gold_notice_ids=[],
        gold_notice_urls=["https://jwc.zufe.edu.cn/info/1091/8206.htm"],
    )
    bad_report = validate_records([unanswerable_with_notice_url], source="bad-unans")
    assert not bad_report.ok
    assert any("不可回答题" in error for error in bad_report.errors)

    invalid_type = _record(id="bad_type", forbidden_doc_numbers=[123])
    bad_type_report = validate_records([invalid_type], source="bad-type")
    assert not bad_type_report.ok


def test_validate_records_against_db_rows_detects_drift_and_validates_clauses() -> None:
    documents = {
        7: {
            "id": 7,
            "title": "勤工助学2024",
            "doc_number": "浙财大学〔2024〕5号",
            "status": "effective",
            "source_url": "https://example.edu/2024.shtml",
        },
        9: {
            "id": 9,
            "title": "勤工助学2020",
            "doc_number": "浙财大学〔2020〕6号",
            "status": "repealed",
            "source_url": "https://example.edu/2020.shtml",
        },
        28: {
            "id": 28,
            "title": "勤工助学旧网页",
            "doc_number": None,
            "status": "repealed",
            "source_url": "https://open.zufe.edu.cn/info/2001/4288.htm",
        },
    }
    notices = {
        6: {
            "id": 6,
            "title": "2026级新生教材发放",
            "notice_type": "notice",
            "source_url": "https://jwc.zufe.edu.cn/info/1091/8206.htm",
        },
        8: {
            "id": 8,
            "title": "无关办事指南",
            "notice_type": "guide",
            "source_url": "https://jwc.zufe.edu.cn/other.htm",
        },
    }
    clauses_by_doc = {7: {"第十五条"}, 9: {"第八条"}}

    aligned_records = [
        _record(
            id="ok_doc",
            gold_doc_ids=[],
            gold_doc_numbers=["浙财大学[2024]5号"],
            gold_clauses=["第十五条"],
            forbidden_doc_ids=[9, 28],
            forbidden_doc_numbers=["浙财大学〔2020〕6号"],
            forbidden_source_urls=["https://open.zufe.edu.cn/info/2001/4288.htm"],
        ),
        _record(
            id="ok_notice",
            category="时效通知题",
            expected_source_type="时效通知",
            gold_doc_ids=[],
            gold_clauses=[],
            gold_notice_ids=[6],
            gold_notice_urls=["https://jwc.zufe.edu.cn/info/1091/8206.htm"],
        ),
    ]
    ok_report = ValidationReport(source="ok-db")
    validate_records_against_db_rows(
        aligned_records,
        documents=documents,
        notices=notices,
        clauses_by_doc=clauses_by_doc,
        report=ok_report,
    )
    assert ok_report.ok, ok_report.errors
    assert not ok_report.warnings

    drifted_records = [
        _record(
            id="drift_notice",
            category="时效通知题",
            expected_source_type="时效通知",
            gold_doc_ids=[],
            gold_clauses=[],
            gold_notice_ids=[8],
            gold_notice_urls=["https://jwc.zufe.edu.cn/info/1091/8206.htm"],
        ),
        _record(
            id="drift_forbidden",
            gold_doc_ids=[7],
            gold_clauses=["第十五条"],
            forbidden_doc_ids=[9],
            forbidden_doc_numbers=["浙财大学〔2020〕6号"],
            forbidden_source_urls=["https://open.zufe.edu.cn/info/2001/4288.htm"],
        ),
        _record(
            id="missing_key",
            category="时效通知题",
            expected_source_type="时效通知",
            gold_doc_ids=[],
            gold_clauses=[],
            gold_notice_ids=[],
            gold_notice_urls=["https://jwc.zufe.edu.cn/missing.htm"],
        ),
    ]
    drift_report = ValidationReport(source="drift-db")
    validate_records_against_db_rows(
        drifted_records,
        documents=documents,
        notices=notices,
        clauses_by_doc=clauses_by_doc,
        report=drift_report,
    )
    assert any("drift_notice" in err and "不一致" in err for err in drift_report.errors)
    assert any("drift_forbidden" in err and "不一致" in err for err in drift_report.errors)
    assert any("missing_key" in err and "未在数据库中匹配" in err for err in drift_report.errors)


@pytest.mark.asyncio
async def test_map_business_keys_replaces_stale_ids_and_keeps_legacy() -> None:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[PolicyDocument.__table__, NoticeSnapshot.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            session.add_all(
                [
                    PolicyDocument(
                        id=7,
                        title="勤工助学2024",
                        doc_number="浙财大学〔2024〕5号",
                        source_portal="xsgl",
                        source_url="https://xsgl.zufe.edu.cn/2024",
                        status="effective",
                        content_hash="hash-7",
                    ),
                    PolicyDocument(
                        id=9,
                        title="勤工助学2020",
                        doc_number="浙财大学〔2020〕6号",
                        source_portal="xsgl",
                        source_url="https://xsgl.zufe.edu.cn/2020",
                        status="repealed",
                        content_hash="hash-9",
                    ),
                    PolicyDocument(
                        id=28,
                        title="勤工助学网页",
                        doc_number=None,
                        source_portal="open",
                        source_url="https://open.zufe.edu.cn/info/2001/4288.htm",
                        status="repealed",
                        content_hash="hash-28",
                    ),
                    NoticeSnapshot(
                        id=6,
                        title="2026级新生教材发放通知",
                        source_portal="jwc",
                        notice_type="notice",
                        source_url="https://jwc.zufe.edu.cn/info/1091/8206.htm",
                        content="教材发放正文",
                        attachment_links=[],
                        is_expired=True,
                    ),
                ]
            )
            await session.commit()

            records = [
                _record(
                    id="stale_notice",
                    category="时效通知题",
                    expected_source_type="时效通知",
                    gold_doc_ids=[],
                    gold_clauses=[],
                    gold_notice_ids=[8],
                    gold_notice_urls=["https://jwc.zufe.edu.cn/info/1091/8206.htm"],
                ),
                _record(
                    id="stale_policy",
                    gold_doc_ids=[999],
                    gold_doc_numbers=["浙财大学[2024]5号"],
                    forbidden_doc_ids=[123],
                    forbidden_doc_numbers=["浙财大学〔2020〕6号"],
                    forbidden_source_urls=["https://open.zufe.edu.cn/info/2001/4288.htm"],
                ),
                _record(
                    id="legacy_only",
                    gold_doc_ids=[7],
                    gold_notice_ids=[],
                    forbidden_doc_ids=[9],
                ),
            ]
            stats = await _map_business_keys(session, records)

        assert stats["unresolved"] == 0
        assert stats["resolved"] == 4
        assert records[0]["gold_notice_ids"] == [6]
        assert records[1]["gold_doc_ids"] == [7]
        assert records[1]["forbidden_doc_ids"] == [9, 28]
        assert records[2]["gold_doc_ids"] == [7]
        assert records[2]["forbidden_doc_ids"] == [9]
        assert len(stats["replaced_fields"]) == 3
    finally:
        await engine.dispose()


def test_enforce_offline_isolation_overrides_cached_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "official_web_search_enabled", True)
    monkeypatch.setattr(settings, "notice_sync_enabled", True)
    monkeypatch.setattr(settings, "official_web_search_provider", "deepseek")
    monkeypatch.setattr(settings, "deepseek_api_key", "sk-test-placeholder")
    monkeypatch.setenv("OFFICIAL_WEB_SEARCH_ENABLED", "true")
    monkeypatch.setenv("NOTICE_SYNC_ENABLED", "true")

    assert official_web_search_configured() is True
    flags = _enforce_offline_isolation(apply_to_settings=True)
    assert flags["official_web_search_enabled"] is False
    assert flags["notice_sync_enabled"] is False
    assert os.environ["OFFICIAL_WEB_SEARCH_ENABLED"] == "false"
    assert os.environ["NOTICE_SYNC_ENABLED"] == "false"
    assert settings.official_web_search_enabled is False
    assert settings.notice_sync_enabled is False
    assert official_web_search_configured() is False


def test_dual_track_metrics_metadata_and_error_analysis(tmp_path: Path) -> None:
    records = [
        _record(id="q1", gold_keywords=["甲", "乙"]),
        _record(id="q2", gold_keywords=["丙", "丁"]),
    ]
    # q1: 规则只命中 1/2 关键词 -> 部分正确；LLM Judge 判为完全正确 -> 形成分歧
    pred_disagree = _prediction(
        records[0],
        answer="标准答案包含甲。",
        judge_label="完全正确",
        judge_reason="语义完整表述乙的含义",
    )
    # q2: 规则与 Judge 均判错，且缺失 gold 证据
    pred_wrong = _prediction(
        records[1],
        answer="未找到相关依据，无法回答。",
        abstained=True,
        citations=[],
        retrieved=[],
        judge_label="错误",
        judge_reason="错误拒答可回答问题",
    )
    assert rule_answer_label(pred_disagree, records[0]) == "部分正确"
    assert answer_label(pred_disagree, records[0]) == "完全正确"

    result = compute_metrics(
        [pred_disagree, pred_wrong],
        records,
        modes=["G2"],
        bootstrap_samples=50,
    )
    g2 = result["summary"]["G2"]
    assert g2["full_correct_rate"] == pytest.approx(0.5)
    assert g2["rule_full_correct_rate"] == pytest.approx(0.0)
    assert g2["rule_partial_correct_rate"] == pytest.approx(0.5)
    assert g2["judge_compared_count"] == 2
    assert g2["judge_rule_disagreement_count"] == 1
    assert g2["judge_rule_agreement_rate"] == pytest.approx(0.5)

    metadata = {
        "git_commit": "abcdef123456",
        "git_dirty": False,
        "evaluated_at": "2026-12-24T12:00:00+00:00",
        "judge_mode": "llm",
        "official_web_search_enabled": False,
        "notice_sync_enabled": False,
        "models": {
            "chat_model": "deepseek-flash",
            "judge_model": "deepseek-flash",
            "embedding_model": "embedding-3",
            "rerank_model": "BAAI/bge-reranker-v2-m3",
        },
        "corpus": {
            "alembic_version": "0013_notice_keep_forever",
            "policy_documents_total": 122,
            "policy_documents_effective": 111,
            "policy_chunks_total": 2454,
            "policy_chunks_null_embedding": 0,
            "notice_snapshots_total": 92,
            "notice_snapshots_active": 52,
            "notice_snapshots_expired": 40,
            "notice_chunks_total": 693,
            "notice_chunks_null_embedding": 0,
        },
    }
    summary_path = tmp_path / "summary_table.md"
    stats_path = tmp_path / "stats_tests.json"
    error_path = tmp_path / "error_analysis.md"

    write_summary_table(
        summary_path,
        dataset_path=Path("eval/dataset/test_seed.jsonl"),
        records=records,
        modes=["G2"],
        result=result,
        dry_run=False,
        metadata=metadata,
    )
    write_stats_tests(stats_path, result, dry_run=False, metadata=metadata)
    error_stats = write_error_analysis(
        error_path,
        predictions=[pred_disagree, pred_wrong],
        records=records,
        modes=["G2"],
        metadata=metadata,
    )

    summary_text = summary_path.read_text(encoding="utf-8")
    assert "abcdef123456" in summary_text
    assert "deepseek-flash" in summary_text
    assert "official_web_search_enabled=false" in summary_text
    assert "有效政策 111 / 政策总数 122" in summary_text
    assert "规则评分 vs LLM Judge 对照" in summary_text

    stats_payload = json.loads(stats_path.read_text(encoding="utf-8"))
    assert stats_payload["metadata"]["git_commit"] == "abcdef123456"
    assert stats_payload["metadata"]["corpus"]["policy_documents_effective"] == 111

    assert error_stats == {"flagged_count": 2, "disagreement_count": 1}
    error_text = error_path.read_text(encoding="utf-8")
    assert "q1" in error_text and "[分歧]" in error_text
    assert "语义完整表述乙的含义" in error_text
    assert "q2" in error_text and "错误拒答可回答问题" in error_text
    assert "abstained=True" in error_text
    assert "缺失 ['乙']" in error_text
