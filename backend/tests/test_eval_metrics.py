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
    bootstrap_ci,
    cohens_kappa,
    compute_metrics,
    mcnemar_exact,
    mrr_at_k,
    normalize_text,
    recall_at_k,
    summarize_mode,
)
from eval.validate_dataset import validate_file, validate_records  # noqa: E402

from app.models.base import Base  # noqa: E402
from app.models.notice import ProcessChecklist  # noqa: E402
from app.services.llm.client import CallMetadata  # noqa: E402
from app.services.llm.deepseek import ChatResult  # noqa: E402
from app.services.qa.ablation import resolve_mode  # noqa: E402
from app.services.qa.service import QAService  # noqa: E402
from app.services.retrieval.hybrid_retriever import HybridRetriever  # noqa: E402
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
    stats = json.loads((output_dir / "stats_tests.json").read_text(encoding="utf-8"))
    assert "mcnemar" in stats and "bootstrap" in stats
    assert stats["dry_run"] is True
    predictions = [
        json.loads(line)
        for line in (output_dir / "predictions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(predictions) == 42
    review = (output_dir / "human_review_sample.csv").read_text(encoding="utf-8-sig")
    assert "human_label" in review
