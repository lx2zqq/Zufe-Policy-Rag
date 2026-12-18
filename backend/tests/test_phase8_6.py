"""Phase 8.6 回归测试：评测口径、版本 Diff 与政策关系约束。"""

from __future__ import annotations

import csv
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval.metrics import (  # noqa: E402
    mcnemar_test,
    summarize_mode,
)
from eval.run_eval import _judge_answer, write_human_review_sample  # noqa: E402
from eval.validate_dataset import validate_records  # noqa: E402

from app.core.database import get_db  # noqa: E402
from app.core.errors import AppError  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.models.policy import (  # noqa: E402
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.services.admin.policy_admin import upsert_policy_relation  # noqa: E402
from app.services.policy_diff import (  # noqa: E402
    PolicyDiffArgumentError,
    compare_policy_ids,
    diff_clause_chunks,
)


def _record(**overrides: Any) -> dict[str, Any]:
    record = {
        "id": "phase86_001",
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
# eval/metrics.py 口径修复
# ---------------------------------------------------------------------------


def test_false_refusals_count_refusal_phrases() -> None:
    record = _record()
    refusal = _prediction(
        record,
        answer="未在公开材料中找到，无法回答。",
        abstained=False,
    )
    metrics = summarize_mode([refusal], [record])
    assert metrics["false_refusal_rate"] == 1.0

    normal = _prediction(record)
    assert summarize_mode([normal], [record])["false_refusal_rate"] == 0.0


def test_tool_selection_zero_calls_stays_in_denominator() -> None:
    record = _record(expected_tools=["search_policy"])
    missing = _prediction(record, trace={}, agent_tools=[])
    assert summarize_mode([missing], [record])["tool_selection_accuracy"] == 0.0

    hit = _prediction(record, trace={}, agent_tools=["search_policy"])
    assert summarize_mode([hit], [record])["tool_selection_accuracy"] == 1.0


def test_mcnemar_statistic_is_zero_when_b_equals_c() -> None:
    records = [_record(id="q1"), _record(id="q2")]
    first_correct = _prediction(records[0], id="q1", answer="标准答案包含甲和乙。")
    first_wrong = _prediction(records[0], id="q1", answer="完全无关。")
    second_wrong = _prediction(records[1], id="q2", answer="完全无关。")
    second_correct = _prediction(records[1], id="q2", answer="标准答案包含甲和乙。")

    result = mcnemar_test(
        [first_correct, second_wrong],
        [first_wrong, second_correct],
        records,
    )
    assert result["b"] == 1
    assert result["c"] == 1
    assert result["statistic"] == 0.0


def test_validate_dataset_accepts_gold_document_business_keys() -> None:
    record = _record(gold_doc_numbers=["浙财大〔2025〕1号"], gold_doc_ids=[])
    record.pop("gold_doc_ids")
    report = validate_records([record], source="business-keys")
    assert report.ok, report.errors


def test_human_review_sample_exports_three_class_label(tmp_path: Path) -> None:
    record = _record()
    prediction = _prediction(record, judge_label="部分正确")
    path = tmp_path / "review.csv"
    write_human_review_sample(path, [prediction], [record], ratio=1.0, seed=1)
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["auto_label"] == "部分正确"


@pytest.mark.asyncio
async def test_judge_uses_json_format_and_falls_back_on_failure() -> None:
    class RecordingJudge:
        def __init__(self) -> None:
            self.kwargs: dict[str, Any] = {}

        async def chat(self, _messages: list[dict[str, str]], **kwargs: Any) -> Any:
            self.kwargs = kwargs
            return SimpleNamespace(content='{"label":"完全正确","reason":"ok"}')

    recording = RecordingJudge()
    label, _ = await _judge_answer(recording, _record(), "标准答案包含甲和乙。")
    assert label == "完全正确"
    assert recording.kwargs["response_format"] == {"type": "json_object"}

    class BrokenJudge:
        async def chat(self, _messages: list[dict[str, str]], **_: Any) -> Any:
            raise RuntimeError("judge down")

    fallback, reason = await _judge_answer(BrokenJudge(), _record(), "答案")
    assert fallback is None
    assert "回退规则评分" in reason


# ---------------------------------------------------------------------------
# policy_diff.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("chinese", "arabic"),
    [
        ("第一条", "第1条"),
        ("第十二条", "第12条"),
        ("第二十条", "第20条"),
    ],
)
def test_clause_numbers_align_after_normalization(chinese: str, arabic: str) -> None:
    old_chunks = [
        SimpleNamespace(
            clause_number=chinese,
            section_title=None,
            content="同一条款内容。",
            chunk_index=0,
        )
    ]
    new_chunks = [
        SimpleNamespace(
            clause_number=arabic,
            section_title=None,
            content="同一条款内容。",
            chunk_index=0,
        )
    ]
    diff = diff_clause_chunks(old_chunks, new_chunks)
    assert diff["unchanged_count"] == 1
    assert diff["added"] == []
    assert diff["removed"] == []
    assert diff["changed"] == []


@pytest_asyncio.fixture
async def policy_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[
                PolicyDocument.__table__,
                PolicyRelation.__table__,
                PolicyRelationTombstone.__table__,
                PolicyChunk.__table__,
            ],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest_asyncio.fixture
async def policy_client(
    policy_db: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    app = create_app()

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with policy_db() as session:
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


async def _seed_policy_documents(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int]:
    async with factory() as session:
        old_document = PolicyDocument(
            title="测试办法（2020版）",
            source_portal="open",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第一条 旧版内容。",
            content_hash="1" * 64,
        )
        new_document = PolicyDocument(
            title="测试办法（2025版）",
            source_portal="open",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第一条 新版内容。",
            content_hash="2" * 64,
        )
        session.add_all([old_document, new_document])
        await session.commit()
        return old_document.id, new_document.id


@pytest.mark.asyncio
async def test_compare_same_ids_raises_argument_error(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    async with policy_db() as session:
        with pytest.raises(PolicyDiffArgumentError):
            await compare_policy_ids(session, old_doc_id=1, new_doc_id=1)


@pytest.mark.asyncio
async def test_compare_same_ids_api_returns_422(policy_client: AsyncClient) -> None:
    response = await policy_client.get(
        "/api/v1/policies/compare",
        params={"old_doc_id": 1, "new_doc_id": 1},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_POLICY_COMPARE"


@pytest.mark.asyncio
async def test_upsert_policy_relation_rejects_self_loop(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    old_id, _ = await _seed_policy_documents(policy_db)
    async with policy_db() as session:
        with pytest.raises(AppError) as exc_info:
            await upsert_policy_relation(
                session,
                new_doc_id=old_id,
                old_doc_id=old_id,
                relation_type="repeals",
                evidence_clause=None,
            )
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "INVALID_POLICY_RELATION"


@pytest.mark.asyncio
async def test_upsert_policy_relation_rejects_reverse_conflict(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    old_id, new_id = await _seed_policy_documents(policy_db)
    async with policy_db() as session:
        await upsert_policy_relation(
            session,
            new_doc_id=new_id,
            old_doc_id=old_id,
            relation_type="repeals",
            evidence_clause=None,
        )
        with pytest.raises(AppError) as exc_info:
            await upsert_policy_relation(
                session,
                new_doc_id=old_id,
                old_doc_id=new_id,
                relation_type="repeals",
                evidence_clause=None,
            )
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "POLICY_RELATION_CONFLICT"


@pytest.mark.asyncio
async def test_supersedes_marks_old_document_repealed(
    policy_db: async_sessionmaker[AsyncSession],
) -> None:
    old_id, new_id = await _seed_policy_documents(policy_db)
    async with policy_db() as session:
        _, _, old_document = await upsert_policy_relation(
            session,
            new_doc_id=new_id,
            old_doc_id=old_id,
            relation_type="supersedes",
            evidence_clause="附则同时废止原办法",
        )
        assert old_document.status == "repealed"
        await session.commit()

    async with policy_db() as session:
        reloaded = await session.get(PolicyDocument, old_id)
        assert reloaded is not None
        assert reloaded.status == "repealed"
