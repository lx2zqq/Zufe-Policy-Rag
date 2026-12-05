"""Phase 14.1：四渠道统一、学生类别层级、年级边界与 QA 提示词分流。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.errors import AppError
from app.models.base import Base
from app.models.notice import NoticeSnapshot
from app.models.policy import PolicyDocument
from app.schemas.admin import (
    NoticeToPolicyRequest,
    NoticeUpdateRequest,
    PolicyUpdateRequest,
    PolicyUploadMetadata,
)
from app.services.admin.content_conversion import (
    convert_notice_to_policy,
    convert_policy_to_notice,
)
from app.services.ingestion.metadata_extractor import (
    extract_applicable_grades,
    normalize_grade_token,
)
from app.services.qa.prompts import (
    G2_SYSTEM_PROMPT,
    build_g2_messages,
    build_g3_messages,
)
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    VersionContext,
    VersionDocument,
)
from app.services.retrieval.version_resolver import (
    _grade_matches,
    _grade_values_overlap,
    _student_type_matches,
    _student_type_scopes_overlap,
)

PORTALS = ["open", "zufe", "xsgl", "jwc"]


@pytest_asyncio.fixture
async def full_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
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


def _policy(source_portal: str) -> PolicyDocument:
    return PolicyDocument(
        title="浙江财经大学勤工助学管理办法",
        doc_number="浙财大〔2025〕1号",
        source_portal=source_portal,
        source_url=f"https://{source_portal}.zufe.edu.cn/info/policy.htm",
        status="effective",
        applicable_grades=["all"],
        applicable_student_types=["本科生"],
        raw_text=(
            "第一条 为规范勤工助学岗位管理，制定本办法。\n"
            "第二条 申请材料包括岗位申请表与家庭经济困难证明。"
        ),
        content_hash=f"{source_portal}-policy".ljust(64, "a"),
    )


def _notice(source_portal: str) -> NoticeSnapshot:
    return NoticeSnapshot(
        title="关于开展2025年勤工助学岗位申请的通知",
        source_portal=source_portal,
        notice_type="notice",
        source_url=f"https://{source_portal}.zufe.edu.cn/info/notice.htm",
        publish_date=date(2025, 9, 1),
        fetched_at=datetime(2025, 9, 1, tzinfo=UTC),
        content=(
            "浙江财经大学文件\n"
            "浙财大学〔2025〕12号\n"
            "第一条 为规范勤工助学岗位申请，制定本通知。\n"
            "第二条 申请材料包括岗位申请表和家庭经济困难证明。"
        ),
        attachment_links=[],
        is_expired=False,
        is_pinned=False,
        embedding=None,
    )


def test_source_portal_schema_accepts_all_four_channels() -> None:
    for portal in PORTALS:
        assert PolicyUploadMetadata(source_portal=portal).source_portal == portal
        assert PolicyUpdateRequest(source_portal=portal).source_portal == portal
        assert NoticeUpdateRequest(source_portal=portal).source_portal == portal

    for schema in (PolicyUploadMetadata, PolicyUpdateRequest, NoticeUpdateRequest):
        with pytest.raises(ValidationError):
            schema(source_portal="other")


@pytest.mark.asyncio
@pytest.mark.parametrize("portal", PORTALS)
async def test_policy_to_notice_preserves_source_portal(
    full_db: async_sessionmaker[AsyncSession],
    portal: str,
) -> None:
    async with full_db() as session:
        policy = _policy(portal)
        session.add(policy)
        await session.commit()
        policy_id = policy.id

    async with full_db() as session:
        result = await convert_policy_to_notice(session, policy_id)
        await session.commit()

    assert result.notice is not None
    assert result.notice.source_portal == portal
    assert result.source_portal == portal


@pytest.mark.asyncio
@pytest.mark.parametrize("portal", PORTALS)
async def test_notice_to_policy_preserves_source_portal(
    full_db: async_sessionmaker[AsyncSession],
    portal: str,
) -> None:
    async with full_db() as session:
        notice = _notice(portal)
        session.add(notice)
        await session.commit()
        notice_id = notice.id

    async with full_db() as session:
        result = await convert_notice_to_policy(session, notice_id)
        await session.commit()

    assert result.document is not None
    assert result.document.source_portal == portal
    assert result.source_portal == portal


@pytest.mark.asyncio
async def test_conversion_explicit_portal_override_and_validation(
    full_db: async_sessionmaker[AsyncSession],
) -> None:
    async with full_db() as session:
        policy = _policy("open")
        session.add(policy)
        await session.commit()
        policy_id = policy.id

    async with full_db() as session:
        with pytest.raises(AppError) as exc_info:
            await convert_policy_to_notice(session, policy_id, source_portal="other")
        assert exc_info.value.status_code == 422
        await session.rollback()

    async with full_db() as session:
        result = await convert_policy_to_notice(session, policy_id, source_portal="jwc")
        await session.commit()
    assert result.notice is not None
    assert result.notice.source_portal == "jwc"


def test_slot_extractor_keeps_specific_graduate_types() -> None:
    assert extract_slots("我是博士研究生，奖学金有什么条件？").student_type == "博士研究生"
    assert extract_slots("我是硕士研究生，奖学金有什么条件？").student_type == "硕士研究生"
    assert extract_slots("我是研究生，奖学金有什么条件？").student_type == "研究生"


def test_student_type_matching_is_hierarchical() -> None:
    assert _student_type_matches(["研究生"], "硕士研究生")
    assert _student_type_matches(["研究生"], "博士研究生")
    assert _student_type_matches(["硕士研究生"], "硕士研究生")
    assert _student_type_matches(["硕士研究生"], "研究生")
    assert _student_type_matches(["博士研究生"], "研究生")
    assert not _student_type_matches(["博士研究生"], "硕士研究生")
    assert not _student_type_matches(["硕士研究生"], "本科生")


def test_student_type_scope_overlap_uses_hierarchy() -> None:
    assert _student_type_scopes_overlap(["研究生"], ["硕士研究生"])
    assert _student_type_scopes_overlap(["研究生"], ["博士研究生"])
    assert _student_type_scopes_overlap(["all"], ["博士研究生"])
    assert not _student_type_scopes_overlap(["硕士研究生"], ["博士研究生"])


def test_extract_applicable_grades_supports_upper_bound() -> None:
    assert extract_applicable_grades("本办法适用于2025级及以前本科生。") == ["2025-"]
    assert extract_applicable_grades("本办法适用于2024级及以后本科生。") == ["2024+"]
    assert extract_applicable_grades(
        "本办法适用于2024级及以后、2025级及以前本科生。"
    ) == ["2024+", "2025-"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("all", "all"),
        ("全部年级", "all"),
        ("全体年级", "all"),
        ("26级及以后", "2026+"),
        ("2026级及以后", "2026+"),
        ("2026+", "2026+"),
        ("25级及以前", "2025-"),
        ("2025级及以前", "2025-"),
        ("2025-", "2025-"),
        ("26级", "2026"),
        ("2026级", "2026"),
        ("2026", "2026"),
    ],
)
def test_normalize_grade_token(raw: str, expected: str) -> None:
    assert normalize_grade_token(raw) == expected


def test_normalize_grade_token_rejects_invalid_value() -> None:
    with pytest.raises(ValueError):
        normalize_grade_token("大三")


def test_grade_schemas_normalize_and_collapse_all() -> None:
    payload = PolicyUpdateRequest(applicable_grades=["26级", "2026", "2026+"])
    assert payload.applicable_grades == ["2026", "2026+"]

    collapsed = PolicyUpdateRequest(applicable_grades=["all", "2025级及以前"])
    assert collapsed.applicable_grades == ["all"]

    uploaded = PolicyUploadMetadata(applicable_grades=["26级及以后"])
    assert uploaded.applicable_grades == ["2026+"]

    converted = NoticeToPolicyRequest(applicable_grades=["25级及以前"])
    assert converted.applicable_grades == ["2025-"]

    with pytest.raises(ValidationError):
        PolicyUpdateRequest(applicable_grades=["大三"])


def test_grade_matching_supports_both_bounds_and_dirty_suffix() -> None:
    assert _grade_matches(["2025-"], "2024")
    assert _grade_matches(["2025-"], "2025")
    assert not _grade_matches(["2025-"], "2026")
    assert _grade_matches(["2026+"], "2026")
    assert not _grade_matches(["2026+"], "2025")
    assert _grade_matches(["2025级+"], "2026")
    assert _grade_matches(["2025级"], "2025")
    assert not _grade_matches(["2025级"], "2026")


def test_grade_scope_overlap_supports_bound_intervals() -> None:
    assert not _grade_values_overlap("2025-", "2026+")
    assert _grade_values_overlap("2025-", "2024+")
    assert _grade_values_overlap("2025-", "2025")
    assert not _grade_values_overlap("2025-", "2026")
    assert _grade_values_overlap("2025+", "2026+")
    assert _grade_values_overlap("2025-", "2024-")


def _calendar_evidence() -> Evidence:
    return Evidence(
        index=1,
        source_type="校历",
        content="2026-2027学年第一学期9月7日开学。",
        doc_title="浙江财经大学2026-2027学年校历",
        notice_id=1,
    )


def test_calendar_notice_prompt_omits_version_placeholder() -> None:
    evidence = [_calendar_evidence()]
    slots = QuerySlots(intent="notice_query")
    version_context = VersionContext()

    g2_messages = build_g2_messages(
        "2026-2027学年校历安排",
        slots,
        evidence,
        version_context,
        [],
    )
    g3_messages = build_g3_messages(
        "2026-2027学年校历安排",
        slots,
        evidence,
        version_context,
        [],
    )

    assert "未匹配到具体版本记录。" not in g2_messages[1]["content"]
    assert "系统版本信息：" not in g2_messages[1]["content"]
    assert "未匹配到具体版本记录。" not in g3_messages[1]["content"]
    assert "版本信息：" not in g3_messages[1]["content"]


def test_policy_evidence_keeps_version_section() -> None:
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="奖学金评审条件。",
            doc_title="浙江财经大学本科生奖学金评定办法",
            doc_id=1,
        )
    ]
    version_context = VersionContext(
        matched_documents=[
            VersionDocument(
                id=1,
                title="浙江财经大学本科生奖学金评定办法",
                doc_number="浙财大〔2025〕10号",
                status="effective",
                issue_date=None,
                source_url=None,
            )
        ]
    )

    messages = build_g2_messages(
        "奖学金评审条件",
        QuerySlots(intent="policy_qa"),
        evidence,
        version_context,
        [],
    )

    assert "系统版本信息：" in messages[1]["content"]
    assert "未匹配到具体版本记录。" not in messages[1]["content"]


def test_g2_prompt_routes_structure_by_question_type() -> None:
    assert "校历、日程、时效通知类问题" in G2_SYSTEM_PROMPT
    assert "不得套用" in G2_SYSTEM_PROMPT
    assert "版本核查/对比类问题" in G2_SYSTEM_PROMPT
    assert "本文件不包含某某流程" in G2_SYSTEM_PROMPT
