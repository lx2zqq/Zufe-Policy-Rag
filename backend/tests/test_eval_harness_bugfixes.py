"""回归测试：附件透传、归档通知回退阈值、Planner 通知摘要与跨通道置换。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import date

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import NoticeChunk, NoticeSnapshot
from app.services.agent.prompts import (
    NOTICE_PLANNER_EXCERPT_LIMIT,
    POLICY_PLANNER_EXCERPT_LIMIT,
    build_planner_messages,
)
from app.services.agent.state import (
    EVIDENCE_PRIORITY_EXACT,
    MAX_EVIDENCE_ITEMS,
    AgentState,
)
from app.services.agent.tools import (
    ToolResult,
    _compact_notice_item,
    build_default_registry,
)
from app.services.llm.client import CallMetadata, RerankItem, RerankOutcome
from app.services.retrieval.bm25_index import BM25Index, Bm25NoticeEntry
from app.services.retrieval.hybrid_retriever import (
    ARCHIVE_FALLBACK_ACTIVE_CONFIDENCE_THRESHOLD,
    HybridRetriever,
)
from app.services.retrieval.slot_extractor import extract_slots
from app.services.retrieval.types import Evidence, QuerySlots


class _ScoreReranker:
    is_configured = True

    def __init__(self, score_map: dict[str, float]) -> None:
        self.score_map = score_map

    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int,
    ) -> RerankOutcome:
        items: list[RerankItem] = []
        for idx, doc in enumerate(documents):
            score = 0.05
            for needle, value in self.score_map.items():
                if needle in doc:
                    score = value
                    break
            items.append(RerankItem(index=idx, score=score))
        items.sort(key=lambda item: -item.score)
        return RerankOutcome(
            items=items[:top_n],
            metadata=CallMetadata(provider="fake", model="fake", latency_ms=1),
        )


@pytest_asyncio.fixture
async def notice_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[NoticeSnapshot.__table__, NoticeChunk.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def test_evidence_prompt_block_renders_attachment_links() -> None:
    ev_dict = Evidence(
        index=1,
        source_type="校历",
        content="校历正文内容。",
        doc_title="2026-2027学年校历",
        notice_id=1,
        notice_chunk_id=1,
        attachment_links=[
            {"name": "校历原图", "url": "https://jwc.zufe.edu.cn/cal.jpg"},
            "https://jwc.zufe.edu.cn/plain.pdf",
        ],
    )
    block = ev_dict.to_prompt_block()
    assert "附件链接：校历原图（https://jwc.zufe.edu.cn/cal.jpg）；https://jwc.zufe.edu.cn/plain.pdf" in block
    assert block.index("附件链接：") < block.index("内容：")


@pytest.mark.asyncio
async def test_retriever_hydrates_notice_attachments_for_bm25_hits(
    notice_db: async_sessionmaker[AsyncSession],
) -> None:
    async with notice_db() as session:
        session.add(
            NoticeSnapshot(
                id=1,
                title="浙江财经大学2026-2027学年校历",
                source_portal="jwc",
                notice_type="calendar",
                source_url="https://jwc.zufe.edu.cn/info/1040/7992.htm",
                publish_date=date(2026, 4, 24),
                content="第一学期关键事项与节假日标注。",
                attachment_links=[
                    {"name": "校历原图", "url": "https://jwc.zufe.edu.cn/cal.jpg"}
                ],
                is_expired=False,
                keep_forever=True,
            )
        )
        await session.commit()

    index = BM25Index()
    index.load_entries(
        [],
        [
            Bm25NoticeEntry(
                chunk_id=10,
                notice_id=1,
                title="浙江财经大学2026-2027学年校历",
                section_title=None,
                source_portal="jwc",
                notice_type="calendar",
                content="第一学期关键事项与节假日标注。",
                source_url="https://jwc.zufe.edu.cn/info/1040/7992.htm",
                publish_date="2026-04-24",
                fetched_at=None,
                is_expired=False,
                keep_forever=True,
            ),
            # 补充无关文档，避免 BM25Okapi 单文档全命中词 IDF 为负。
            Bm25NoticeEntry(
                chunk_id=11,
                notice_id=2,
                title="宿舍安全卫生检查通知",
                section_title=None,
                source_portal="xsgl",
                notice_type="notice",
                content="请各寝室注意用电安全。",
                source_url="https://xsgl.zufe.edu.cn/dorm.htm",
                publish_date="2026-10-01",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=12,
                notice_id=3,
                title="图书馆入馆须知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="图书馆阅览室开放规则说明。",
                source_url="https://jwc.zufe.edu.cn/lib.htm",
                publish_date="2026-10-02",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
        ],
    )
    async with notice_db() as session:
        retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"校历": 0.9}),
            deepseek=None,
            bm25=index,
        )
        candidates, _ = await retriever._retrieve_notices_pass(  # noqa: SLF001
            "2026-2027学年校历附件是什么",
            None,
            slots=extract_slots("2026-2027学年校历附件是什么"),
        )
    assert candidates
    assert candidates[0].attachment_links == [
        {"name": "校历原图", "url": "https://jwc.zufe.edu.cn/cal.jpg"}
    ]
    block = candidates[0].to_evidence(1).to_prompt_block()
    assert "校历原图（https://jwc.zufe.edu.cn/cal.jpg）" in block


@pytest.mark.asyncio
async def test_archive_fallback_ceiling_and_operational_keywords(
    notice_db: async_sessionmaker[AsyncSession],
) -> None:
    assert ARCHIVE_FALLBACK_ACTIVE_CONFIDENCE_THRESHOLD == 0.75
    index = BM25Index()
    index.load_entries(
        [],
        [
            Bm25NoticeEntry(
                chunk_id=1,
                notice_id=6,
                title="关于2026级新生教材发放的通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="创业学院一楼发放教材，退换截止9月20日。",
                source_url="https://jwc.zufe.edu.cn/info/1091/8206.htm",
                publish_date="2026-09-11",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=2,
                notice_id=36,
                title="关于2026级新生信息完善通知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="新生信息完善及教材学籍核对安排。",
                source_url="https://jwc.zufe.edu.cn/info/1091/9999.htm",
                publish_date="2026-10-01",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            # 补充无关文档，避免 BM25Okapi 小语料下高频词 IDF 为负或为零。
            Bm25NoticeEntry(
                chunk_id=3,
                notice_id=37,
                title="宿舍安全卫生检查通知",
                section_title=None,
                source_portal="xsgl",
                notice_type="notice",
                content="请各寝室注意用电安全。",
                source_url="https://xsgl.zufe.edu.cn/dorm.htm",
                publish_date="2026-10-05",
                fetched_at=None,
                is_expired=False,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=4,
                notice_id=38,
                title="校园文化节闭幕式公告",
                section_title=None,
                source_portal="xsgl",
                notice_type="notice",
                content="文艺演出及颁奖典礼邀请。",
                source_url="https://xsgl.zufe.edu.cn/culture.htm",
                publish_date="2026-10-06",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
            Bm25NoticeEntry(
                chunk_id=5,
                notice_id=39,
                title="图书馆入馆须知",
                section_title=None,
                source_portal="jwc",
                notice_type="notice",
                content="图书借阅和自习座位规则。",
                source_url="https://jwc.zufe.edu.cn/lib.htm",
                publish_date="2026-10-07",
                fetched_at=None,
                is_expired=True,
                keep_forever=False,
            ),
        ],
    )

    async with notice_db() as session:
        # 1. 通用问句/行政词（地点/时间）即使 intent=policy_qa 且活跃为空，也可触发归档兜底；
        #    仅含特化主题词（如“教材”）而不含通用词时，不再硬触发归档兜底。
        q_ops = "2026级新生教材的发放地点和时间是什么？"
        ops_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"创业学院一楼": 0.95, "新生信息完善": 0.05}),
            deepseek=None,
            bm25=index,
        )
        cands, trace = await ops_retriever._retrieve_notices(  # noqa: SLF001
            q_ops,
            None,
            slots=extract_slots(q_ops),
            include_expired=False,
        )
        assert trace["archive_fallback_triggered"] is True
        assert [c.notice_id for c in cands] == [6]

        q_topic_only = "2026级新生教材有关规定"
        topic_only_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"创业学院一楼": 0.95, "新生信息完善": 0.05}),
            deepseek=None,
            bm25=index,
        )
        _, trace_topic_only = await topic_only_retriever._retrieve_notices(  # noqa: SLF001
            q_topic_only,
            None,
            slots=extract_slots(q_topic_only),
            include_expired=False,
        )
        assert trace_topic_only["archive_fallback_triggered"] is False

        # 2. 活跃中等分数（0.52 < 0.75）+ 归档显著胜出（0.95 >= 0.72）触发兜底。
        q_ret = "2026级新生教材退换的截止时间和地点是什么？"
        win_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"创业学院一楼": 0.95, "新生信息完善": 0.52}),
            deepseek=None,
            bm25=index,
        )
        cands_win, trace_win = await win_retriever._retrieve_notices(  # noqa: SLF001
            q_ret,
            None,
            slots=extract_slots(q_ret),
            include_expired=False,
        )
        assert trace_win["archive_fallback_triggered"] is True
        assert 6 in [c.notice_id for c in cands_win]

        # 3. 活跃中等分数（0.52）+ 归档未拉开 0.20 差距（0.68 < 0.72）不触发兜底。
        narrow_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"创业学院一楼": 0.68, "新生信息完善": 0.52}),
            deepseek=None,
            bm25=index,
        )
        cands_narrow, trace_narrow = await narrow_retriever._retrieve_notices(  # noqa: SLF001
            q_ret,
            None,
            slots=extract_slots(q_ret),
            include_expired=False,
        )
        assert trace_narrow["archive_fallback_triggered"] is False
        assert [c.notice_id for c in cands_narrow] == [36]

        # 4. 活跃高置信度（0.78 >= 0.75）直接短路，不触发归档兜底。
        strong_retriever = HybridRetriever(
            session,
            embedding_client=None,
            reranker=_ScoreReranker({"创业学院一楼": 0.99, "新生信息完善": 0.78}),
            deepseek=None,
            bm25=index,
        )
        cands_strong, trace_strong = await strong_retriever._retrieve_notices(  # noqa: SLF001
            q_ret,
            None,
            slots=extract_slots(q_ret),
            include_expired=False,
        )
        assert trace_strong["archive_fallback_triggered"] is False
        assert [c.notice_id for c in cands_strong] == [36]


def test_planner_preserves_notice_excerpt_and_attachments() -> None:
    notice_body = "甲" * 600 + "免费打印5份，超出每份5元。"
    policy_body = "乙" * 400
    state = AgentState(question="自助打印机免费多少份？", slots=QuerySlots(intent="process_query"))
    state.add_evidence(
        [
            Evidence(
                index=1,
                source_type="时效通知",
                content=notice_body,
                doc_title="证明办理途径",
                notice_id=3,
                notice_chunk_id=6,
                attachment_links=[{"name": "说明", "url": "https://jwc.zufe.edu.cn/a.pdf"}],
            ),
            Evidence(
                index=2,
                source_type="正式政策",
                content=policy_body,
                doc_title="测试政策",
                doc_id=1,
                chunk_id=10,
            ),
        ]
    )
    registry = build_default_registry()
    messages = build_planner_messages(state, registry)
    payload = json.loads(messages[1]["content"])
    summary = payload["evidence_summary"]
    assert len(summary[0]["excerpt"]) == len(notice_body) <= NOTICE_PLANNER_EXCERPT_LIMIT
    assert "免费打印5份，超出每份5元。" in summary[0]["excerpt"]
    assert summary[0]["attachment_links"] == [
        {"name": "说明", "url": "https://jwc.zufe.edu.cn/a.pdf"}
    ]
    assert "excerpt_truncated" not in summary[0]
    assert len(summary[1]["excerpt"]) == POLICY_PLANNER_EXCERPT_LIMIT
    assert summary[1]["excerpt_truncated"] is True

    compact = _compact_notice_item(
        {
            "index": 1,
            "doc_title": "证明办理途径",
            "source_type": "时效通知",
            "excerpt": "自助打印机免费5份，超出5元/份",
            "attachment_links": [],
            "is_expired": False,
        }
    )
    assert "自助打印机免费5份" in compact["excerpt"]


def test_cross_channel_eviction_allows_high_confidence_notice_into_full_policy_pool() -> None:
    state = AgentState(question="新生教材购买方式", slots=QuerySlots(intent="policy_qa"))
    exact_policies = [
        Evidence(
            index=idx + 1,
            source_type="正式政策",
            content=f"政策条文内容{idx}。" * 10,
            doc_title="教材管理办法",
            doc_id=18,
            chunk_id=100 + idx,
            score=0.2 + idx * 0.01,
        )
        for idx in range(MAX_EVIDENCE_ITEMS)
    ]
    state.add_evidence_with_report(
        exact_policies,
        priority=EVIDENCE_PRIORITY_EXACT,
        source_tool="get_policy_clauses",
        exact_read=True,
    )
    assert len(state.evidence_pool) == MAX_EVIDENCE_ITEMS

    registry = build_default_registry()
    notice_result = ToolResult(
        tool_name="search_notices_and_calendar",
        ok=True,
        status="ok",
        summary="检索到 1 条候选通知",
        evidence=[
            Evidence(
                index=1,
                source_type="时效通知",
                content="以班级为单位通过支付宝缴费购买教材，群号85493649。",
                doc_title="2026级新生教材发放通知",
                notice_id=6,
                notice_chunk_id=900,
                score=0.95,
                rerank_score=0.95,
            )
        ],
    )
    report = registry._ingest_result_evidence(notice_result, state=state)  # noqa: SLF001
    assert report.added_count == 1
    assert report.replaced_count >= 1
    assert len(state.evidence_pool) <= MAX_EVIDENCE_ITEMS
    assert [item.index for item in state.evidence_pool] == list(
        range(1, len(state.evidence_pool) + 1)
    )
    assert any(item.notice_id == 6 for item in state.evidence_pool)
    # 最低分的政策切片（chunk_id=100）应被优先置换。
    remaining_chunk_ids = {item.chunk_id for item in state.evidence_pool if item.chunk_id is not None}
    assert 100 not in remaining_chunk_ids


@pytest.mark.asyncio
async def test_g3_notice_tool_enforces_only_active_on_first_non_historical_call(
    notice_db: async_sessionmaker[AsyncSession],
) -> None:
    from app.services.agent.tools import ToolContext
    from app.services.retrieval.types import RetrievalBundle
    from app.services.retrieval.version_resolver import VersionResolver

    class _RecordingRetriever:
        def __init__(self) -> None:
            self.calls: list[bool] = []

        async def retrieve_notices_only(
            self,
            question: str,
            *,
            slots: QuerySlots,
            include_expired: bool = False,
            notice_type: str | None = None,
            top_k: int | None = None,
            suppress_archive_fallback: bool = False,
        ) -> RetrievalBundle:
            self.calls.append(include_expired)
            return RetrievalBundle(trace={"notices": {"include_expired": include_expired}})

    retriever = _RecordingRetriever()
    registry = build_default_registry()
    async with notice_db() as session:
        ctx = ToolContext(
            db=session,
            retriever=retriever,
            version_resolver=VersionResolver(),
        )
        # 1. 非历史问题首次传 only_active=False -> 强制先走 only_active=True
        state_normal = AgentState(
            question="学校自助打印机可免费打印多少份证明材料？",
            slots=QuerySlots(intent="process_query"),
        )
        first = await registry.execute(
            "search_notices_and_calendar",
            {"query": "自助打印机 免费打印", "only_active": False},
            state=state_normal,
            context=ctx,
        )
        assert first.data["only_active"] is True
        assert first.data["only_active_enforced_first_pass"] is True
        assert retriever.calls == [False]

        # 2. 第二次调用传 only_active=False -> 放行往期归档检索
        second = await registry.execute(
            "search_notices_and_calendar",
            {"query": "自助打印机 免费打印", "only_active": False},
            state=state_normal,
            context=ctx,
        )
        assert second.data["only_active"] is False
        assert "only_active_enforced_first_pass" not in second.data
        assert retriever.calls == [False, True]

        # 3. 显式历史问题首轮直接放行 only_active=False
        state_hist = AgentState(
            question="去年转专业通知怎么安排的？",
            slots=QuerySlots(intent="notice_query", include_historical_notices=True),
        )
        hist_res = await registry.execute(
            "search_notices_and_calendar",
            {"query": "去年转专业通知", "only_active": False},
            state=state_hist,
            context=ctx,
        )
        assert hist_res.data["only_active"] is False
        assert retriever.calls == [False, True, True]


def test_looks_like_abstention_distinguishes_archived_reference_from_refusal() -> None:
    from app.services.qa.pipelines import _looks_like_abstention

    archived_answer = (
        "当前收录的学校政策与通知中，未查到2026级新生教材退换截止时间和地点的现行有效安排。"
        "可参考的历史信息：2026年9月11日发布的《关于2026级新生教材发放的通知》曾载明，"
        "退教材时间截止至9月20日下午16:30，到教学楼A楼103办理 [1]。"
        "该通知已归入往期归档，请以教务处最新通知为准 [1]。"
    )
    assert _looks_like_abstention(archived_answer, has_valid_citations=True) is False
    # 无有效引用时仍视为拒答。
    assert _looks_like_abstention(archived_answer, has_valid_citations=False) is True
    # 明确拒答且未提供历史参考数据时仍返回 True。
    pure_refusal = (
        "当前收录的学校政策与通知中，未查到相关现行有效安排，建议联系教务处确认。"
    )
    assert _looks_like_abstention(pure_refusal, has_valid_citations=False) is True
    # 即使挂了无关现行政策引用，但没有历史参考内容与实体数据时仍视为拒答。
    unrelated_cited_refusal = (
        "当前收录的学校政策与通知中，未查到相关现行有效安排，现有材料未涉及此事 [1]。"
    )
    assert _looks_like_abstention(unrelated_cited_refusal, has_valid_citations=True) is True


def test_run_eval_auto_selects_heterogeneous_judge_and_renders_rule_column(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path
    from types import SimpleNamespace

    from eval.run_eval import _build_judge_client, write_summary_table

    monkeypatch.delenv("EVAL_JUDGE_PROVIDER", raising=False)
    monkeypatch.delenv("EVAL_JUDGE_MODEL", raising=False)
    monkeypatch.delenv("EVAL_JUDGE_BASE_URL", raising=False)
    monkeypatch.delenv("EVAL_JUDGE_API_KEY", raising=False)

    fake_clients = SimpleNamespace(deepseek=SimpleNamespace(model="deepseek-flash"))
    fake_settings = SimpleNamespace(
        rerank_api_key="sf-test-key",
        rerank_base_url="https://api.siliconflow.cn/v1/rerank",
        zhipu_api_key="zp-test-key",
        zhipu_base_url="https://open.bigmodel.cn/api/paas/v4",
        deepseek_api_key="ds-test-key",
        deepseek_base_url="https://api.deepseek.com",
    )
    judge_client, info = _build_judge_client(fake_clients, fake_settings)
    assert judge_client is not fake_clients.deepseek
    assert info["judge_provider"] == "siliconflow"
    assert info["judge_model"] == "Qwen/Qwen2.5-72B-Instruct"
    assert info["judge_heterogeneous"] is True

    # 验证 SiliconFlow 不可用时自动退至智谱异构裁判。
    fake_settings_no_sf = SimpleNamespace(
        rerank_api_key="",
        rerank_base_url="",
        zhipu_api_key="zp-test-key",
        zhipu_base_url="https://open.bigmodel.cn/api/paas/v4",
        deepseek_api_key="ds-test-key",
        deepseek_base_url="https://api.deepseek.com",
    )
    _, info_zp = _build_judge_client(fake_clients, fake_settings_no_sf)
    assert info_zp["judge_provider"] == "zhipu"
    assert info_zp["judge_model"] == "glm-4-flash"
    assert info_zp["judge_heterogeneous"] is True

    # 验证 summary_table.md 同时输出纯规则正确率列与异构裁判标识。
    summary_path = tmp_path / "summary_table.md"
    write_summary_table(
        summary_path,
        dataset_path=Path("eval/dataset/test_seed.jsonl"),
        records=[{"id": "q1", "is_answerable": True}],
        modes=["G2"],
        result={
            "summary": {
                "G2": {
                    "n": 1,
                    "full_correct_rate": 1.0,
                    "rule_full_correct_rate": 0.0,
                    "partial_correct_rate": 0.0,
                    "wrong_rate": 0.0,
                    "judge_compared_count": 1,
                    "judge_rule_disagreement_count": 1,
                    "judge_rule_agreement_rate": 0.0,
                    "category_accuracy": {},
                }
            },
            "mcnemar": {},
        },
        dry_run=False,
        metadata={
            "git_commit": "deadbeef",
            "git_dirty": False,
            "judge_mode": "llm",
            "models": {
                "chat_model": "deepseek-flash",
                "judge_model": "Qwen/Qwen2.5-72B-Instruct",
                "judge_heterogeneous": True,
            },
        },
    )
    text = summary_path.read_text(encoding="utf-8")
    assert "纯规则正确率" in text
    assert "judge=Qwen/Qwen2.5-72B-Instruct (异构裁判)" in text
    assert "human_review_sample.csv" in text
    assert "| G2 | 1 | 100.0% | 0.0% |" in text


def test_judge_prompt_splits_answerable_and_unanswerable_rubrics() -> None:
    from eval.run_eval import _build_judge_prompt

    ans_prompt = _build_judge_prompt(
        {
            "question": "校级优秀毕业生评选比例是多少？",
            "gold_answer": "当届毕业生总数的10%。",
            "is_answerable": True,
        },
        "无法确定。",
    )
    assert "【可回答题】" in ans_prompt
    assert "不可回答题" not in ans_prompt
    assert "直接拒答" in ans_prompt

    unans_prompt = _build_judge_prompt(
        {
            "question": "食堂几点开门？",
            "gold_answer": "未在公开材料中找到，无法回答。",
            "is_answerable": False,
        },
        "未在公开材料中找到，无法回答。",
    )
    assert "【不可回答题】" in unans_prompt
    assert "诚实拒答" in unans_prompt
