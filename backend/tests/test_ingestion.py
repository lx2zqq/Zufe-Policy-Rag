"""Phase 2 离线测试：解析、切分、版本关系、幂等入库与通知隔离。"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import (
    NoticeChunk,
    NoticeSnapshot,
    ProcessChecklist,
    ProcessChecklistTombstone,
)
from app.models.policy import (
    PolicyChunk,
    PolicyDocument,
    PolicyRelation,
    PolicyRelationTombstone,
)
from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.manifest_io import write_manifest_csv, write_manifest_json
from app.services.ingestion.metadata_extractor import (
    extract_doc_number,
    extract_metadata,
    extract_student_types,
    normalize_doc_number,
)
from app.services.ingestion.parser import (
    parse_document,
    parse_file,
    reflow_plain_text,
    strip_web_boilerplate,
)
from app.services.ingestion.process_defaults import (
    CHECKLIST_KEYS,
    MISSING_VALUE,
)
from app.services.ingestion.relation_extractor import extract_relations

FIXTURES = Path(__file__).parent / "fixtures" / "ingestion"
TITLE = "浙江财经大学本科学生勤工助学管理办法"


@pytest_asyncio.fixture
async def ingestion_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    tables = [
        PolicyDocument.__table__,
        PolicyRelation.__table__,
        PolicyRelationTombstone.__table__,
        PolicyChunk.__table__,
        NoticeSnapshot.__table__,
        NoticeChunk.__table__,
        ProcessChecklist.__table__,
        ProcessChecklistTombstone.__table__,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all, tables=tables)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _policy_item(path: Path, url: str, title: str = TITLE) -> dict[str, Any]:
    return {
        "title": title,
        "source_portal": "xsgl",
        "category": "学校规章",
        "source_url": url,
        "file_path": str(path),
    }


def _write_policies(tmp_path: Path, items: list[dict[str, Any]]) -> Path:
    path = tmp_path / "policies_manifest.json"
    write_manifest_json(path, items)
    return path


def test_html_cleaning_magic_validation_and_error_page() -> None:
    parsed = parse_file(FIXTURES / "policy_2025.html")
    assert parsed.ok
    assert parsed.title == TITLE
    assert parsed.content_hash == hashlib.sha256(parsed.text.encode("utf-8")).hexdigest()
    assert "网站首页" not in parsed.text
    assert "发布时间" not in parsed.text
    assert "版权所有" not in parsed.text
    assert "window.__page" not in parsed.text
    assert "　" not in parsed.text

    wrong_pdf = parse_document(b"not a real pdf", filename="broken.pdf")
    assert not wrong_pdf.ok
    assert "PDF 魔数校验失败" in (wrong_pdf.parse_error or "")

    wrong_docx = parse_document(b"not a zip", filename="broken.docx")
    assert not wrong_docx.ok
    assert "DOCX 魔数校验失败" in (wrong_docx.parse_error or "")

    error_page = parse_file(FIXTURES / "error_404.html")
    assert not error_page.ok
    assert "错误页" in (error_page.parse_error or "")


def test_web_boilerplate_stripped_before_reflow_and_chunking() -> None:
    raw = (
        "学生工作部\n"
        "●新闻速推\n"
        "●通知公告\n"
        "●学工风采\n"
        "●资助育人\n"
        "●值班安排\n"
        "您现在的位置：首页>>\n"
        ">>学校规章详细\n"
        "【园区管理】浙江财经大学“特色寝室”评选条例\n"
        "为营造整洁文明的学生社区环境，结合学校实际，制定本条例。\n"
        "一、基本条件\n"
        "参评寝室须同时满足以下基本条件：\n"
        "1. 寝室成员遵守校纪校规，无违纪处分记录。\n"
        "2. 寝室卫生整洁，无违规使用大功率电器记录。\n"
    )

    cleaned = reflow_plain_text(raw)

    for noise in ("●新闻速推", "您现在的位置", ">>学校规章详细", "学生工作部"):
        assert noise not in cleaned
    assert "【园区管理】浙江财经大学“特色寝室”评选条例" in cleaned
    assert "为营造整洁文明的学生社区环境" in cleaned
    assert "一、基本条件" in cleaned
    assert "寝室成员遵守校纪校规" in cleaned

    chunks = chunk_document(cleaned)
    combined = "\n".join(chunk.content for chunk in chunks)
    for noise in ("●新闻速推", "您现在的位置", ">>学校规章详细", "学生工作部"):
        assert noise not in combined
    assert "【园区管理】浙江财经大学“特色寝室”评选条例" in combined
    assert "为营造整洁文明的学生社区环境" in combined
    assert "寝室成员遵守校纪校规" in combined
    assert any(chunk.clause_number == "一" for chunk in chunks)


def test_web_boilerplate_keeps_normal_policy_opening() -> None:
    text = (
        "浙江财经大学“特色寝室”评选条例\n"
        "为营造整洁文明的学生社区环境，结合学校实际，制定本条例。\n"
        "一、基本条件\n"
        "参评寝室须同时满足以下基本条件：\n"
        "1. 寝室成员遵守校纪校规，无违纪处分记录。\n"
    )

    cleaned = reflow_plain_text(text)

    assert cleaned.startswith("浙江财经大学“特色寝室”评选条例")
    assert "为营造整洁文明的学生社区环境" in cleaned
    assert "一、基本条件" in cleaned
    assert "寝室成员遵守校纪校规" in cleaned


def test_web_boilerplate_bullet_menu_fallback_and_empty_guard() -> None:
    raw = (
        "学生工作部\n"
        "●新闻速推\n"
        "●通知公告\n"
        "●值班安排\n"
        "浙江财经大学“特色寝室”评选条例\n"
        "一、基本条件\n"
    )

    cleaned = strip_web_boilerplate(raw)

    assert cleaned.startswith("浙江财经大学“特色寝室”评选条例")
    assert "学生工作部" not in cleaned
    assert "●新闻速推" not in cleaned

    only_menu = "学生工作部\n●新闻速推\n●通知公告\n●值班安排\n"
    # 剥离后正文为空时必须回退原文，避免误清空极短文档。
    assert strip_web_boilerplate(only_menu) == only_menu


def test_html_parse_strips_breadcrumb_and_top_navigation() -> None:
    html = """
    <html><head><title>【园区管理】浙江财经大学“特色寝室”评选条例</title></head>
    <body>
      <div id="content">
        <div class="wrapper">学生工作部<br>●新闻速推<br>●通知公告<br>●值班安排</div>
        <p>您现在的位置：首页&gt;&gt;</p>
        <p>&gt;&gt;学校规章详细</p>
        <p>【园区管理】浙江财经大学“特色寝室”评选条例</p>
        <p>为营造整洁文明的学生社区环境，结合学校实际，制定本条例。</p>
        <p>一、基本条件</p>
        <p>参评寝室须同时满足以下基本条件：</p>
        <p>1. 寝室成员遵守校纪校规，无违纪处分记录。</p>
      </div>
    </body></html>
    """

    parsed = parse_document(html.encode("utf-8"), filename="policy.html")

    assert parsed.ok
    for noise in ("●新闻速推", "您现在的位置", ">>学校规章详细", "学生工作部"):
        assert noise not in parsed.text
    assert "【园区管理】浙江财经大学“特色寝室”评选条例" in parsed.text
    assert "一、基本条件" in parsed.text
    assert "寝室成员遵守校纪校规" in parsed.text


def test_xsgl_html_container_and_multiline_breadcrumb_stripping() -> None:
    html = """
    <html><head><title>浙江财经大学学生工作部（处）</title></head>
    <body>
      <div class="xg_main">
        <div class="left-content">
          <div class="content-top">学生工作部</div>
          <div class="content-btm"><span>●</span><a>新闻速推</a><span>●</span><a>通知公告</a></div>
        </div>
        <div class="right-content">
          <div class="location">
            <span>您现在的位置：</span>
            <a href="/Website/">首页</a>
            &gt;&gt;
            <a href="javascript:void(0)"></a>
            &gt;&gt;
            <span>学校规章详细</span>
          </div>
          <div id="xg-content-box">
            <div class="content-head">
              <h1>浙江财经大学学生资助管理办法</h1>
              <span>来源/作者：  浏览次数：(8786)  发布时间：2021/10/21</span>
            </div>
            <div class="content-detail">
              <p>为了更好地帮扶学校资助对象顺利完成学业，特制定本办法。</p>
              <p>第一章 总则</p>
              <p>第一条 学校的各项资助政策适用于全日制在校本科学生。</p>
            </div>
          </div>
        </div>
      </div>
    </body></html>
    """

    parsed = parse_document(html.encode("utf-8"), filename="xsgl_detail.html")

    assert parsed.ok
    assert parsed.title == "浙江财经大学学生资助管理办法"
    for noise in ("您现在的位置", "首页", ">>", "学校规章详细", "●新闻速推", "来源/作者"):
        assert noise not in parsed.text
    assert "为了更好地帮扶学校资助对象顺利完成学业" in parsed.text
    assert "第一条 学校的各项资助政策适用于全日制在校本科学生。" in parsed.text

    multiline_variants = [
        "您现在的位置：\n首页>>\n>>学校规章详细\n浙江财经大学本科学生勤工助学管理办法\n第一条 内容",
        "您现在的位置：\n首页\n>>\n>>\n学校规章详细\n浙江财经大学本科学生勤工助学管理办法\n第一条 内容",
        "首页>>\n\n>>学校规章详细\n\n浙江财经大学本科学生勤工助学管理办法\n第一条 内容",
        "您现在的位置：首页>>\n浙江财经大学本科学生勤工助学管理办法\n第一条 内容",
    ]
    for sample in multiline_variants:
        cleaned = strip_web_boilerplate(sample)
        for noise in ("您现在的位置", "首页>>", "学校规章详细", ">>"):
            assert noise not in cleaned
        assert cleaned.startswith("浙江财经大学本科学生勤工助学管理办法")


@pytest.mark.asyncio
async def test_clean_xsgl_breadcrumbs_helpers_and_apply(
    ingestion_db: async_sessionmaker[AsyncSession],
) -> None:
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import clean_xsgl_breadcrumbs as cleaner

    assert cleaner.clean_chunk_content(
        "第一条 首页>>\n\n>>学校规章详细\n\n浙江财经大学勤工助学管理办法\n\n本办法适用本科生。",
        "第一条",
    ) == "第一条 浙江财经大学勤工助学管理办法\n\n本办法适用本科生。"
    # 条款号后紧跟中文分隔标点且无空格时也需保留原分隔格式。
    assert cleaner.clean_chunk_content(
        "一、首页>>\n>>学校规章详细\n正文。",
        "一",
    ) == "一、正文。"
    assert cleaner.clean_chunk_content(
        "第一条：首页>>\n>>学校规章详细\n正文。",
        "第一条",
    ) == "第一条：正文。"
    assert cleaner.clean_chunk_content(
        "（一）首页>>\n>>学校规章详细\n正文。",
        "（一）",
    ) == "（一）正文。"
    assert cleaner.clean_chunk_content(
        "一、首页>>\n>>学校规章详细",
        "一",
    ) == ""
    assert cleaner.clean_chunk_content(
        "首页>>\n\n>>学校规章详细\n\n前言正文内容。",
        "前言",
    ) == "前言正文内容。"
    assert cleaner.clean_chunk_content(
        "首页>>\n\n>>学校规章详细",
        "前言",
    ) == ""
    assert cleaner.clean_chunk_content(
        "第一条 首页>>\n\n>>学校规章详细",
        "第一条",
    ) == ""

    async with ingestion_db() as session:
        doc_update = PolicyDocument(
            title="勤工助学测试",
            source_portal="xsgl",
            status="effective",
            raw_text="首页>>\n\n>>学校规章详细\n\n浙江财经大学勤工助学测试\n\n第一条 正文。",
            content_hash="1" * 64,
        )
        doc_delete = PolicyDocument(
            title="空切片删除测试",
            source_portal="xsgl",
            status="effective",
            raw_text="首页>>\n\n>>学校规章详细\n\n第一条 有效正文。",
            content_hash="2" * 64,
        )
        doc_other = PolicyDocument(
            title="非学生处忽略",
            source_portal="open",
            status="effective",
            raw_text="首页>>\n\n>>学校规章详细\n\n正文。",
            content_hash="3" * 64,
        )
        session.add_all([doc_update, doc_delete, doc_other])
        await session.flush()

        c_update = PolicyChunk(
            document_id=doc_update.id,
            clause_number="第一条",
            content="第一条 首页>>\n\n>>学校规章详细\n\n浙江财经大学勤工助学测试\n正文。",
            token_count=20,
            chunk_index=0,
            metadata_json={},
        )
        c_dirty_only = PolicyChunk(
            document_id=doc_delete.id,
            clause_number="前言",
            content="首页>>\n\n>>学校规章详细",
            token_count=5,
            chunk_index=0,
            metadata_json={},
        )
        c_keep = PolicyChunk(
            document_id=doc_delete.id,
            clause_number="第一条",
            content="第一条 有效正文。",
            token_count=6,
            chunk_index=1,
            metadata_json={},
        )
        c_other = PolicyChunk(
            document_id=doc_other.id,
            clause_number="第一条",
            content="第一条 首页>>\n\n>>学校规章详细\n\n正文。",
            token_count=10,
            chunk_index=0,
            metadata_json={},
        )
        session.add_all([c_update, c_dirty_only, c_keep, c_other])
        await session.commit()

        class FakeEmbedOutcome:
            def __init__(self, count: int) -> None:
                self.vectors = [[0.1, 0.2] for _ in range(count)]
                self.request_count = 1
                self.metadata = type("Meta", (), {"prompt_tokens": 12})()

        class FakeEmbedClient:
            is_configured = True

            def __init__(self) -> None:
                self.seen_texts: list[str] = []

            async def embed_texts(self, texts: list[str], *, batch_size: int = 16):
                self.seen_texts.extend(texts)
                return FakeEmbedOutcome(len(texts))

        fake_client = FakeEmbedClient()
        plans = await cleaner.collect_plans(session)
        assert [plan.doc_id for plan in plans] == [doc_update.id, doc_delete.id]

        reembedded = await cleaner.apply_plans(
            session, plans, embedding_client=fake_client
        )
        await session.commit()

        assert reembedded == 1
        assert len(fake_client.seen_texts) == 1
        assert "首页>>" not in fake_client.seen_texts[0]

        await session.refresh(doc_update)
        assert doc_update.raw_text.startswith("浙江财经大学勤工助学测试")
        updated_chunk = await session.get(PolicyChunk, c_update.id)
        assert updated_chunk is not None
        assert updated_chunk.content == "第一条 浙江财经大学勤工助学测试\n正文。"
        assert updated_chunk.embedding is not None

        remaining_delete_chunks = list(
            await session.scalars(
                select(PolicyChunk)
                .where(PolicyChunk.document_id == doc_delete.id)
                .order_by(PolicyChunk.chunk_index)
            )
        )
        assert len(remaining_delete_chunks) == 1
        assert remaining_delete_chunks[0].id == c_keep.id
        assert remaining_delete_chunks[0].chunk_index == 0

        # 非 xsgl 文档不得被定向脚本改动。
        other_chunk = await session.get(PolicyChunk, c_other.id)
        assert other_chunk is not None
        assert "首页>>" in other_chunk.content


def test_metadata_extraction_uses_body_not_webpage_date() -> None:
    parsed = parse_file(FIXTURES / "policy_2025.html")
    metadata = extract_metadata(parsed.text, title_hint=parsed.title)

    assert metadata.title == TITLE
    assert metadata.doc_number == "浙财大学〔2025〕9号"
    assert metadata.issue_date == date(2025, 4, 1)
    assert metadata.issue_date != date(2026, 11, 20)
    assert metadata.effective_date == date(2025, 9, 1)
    assert metadata.applicable_grades == ["2023+"]
    assert metadata.applicable_student_types == ["本科生"]
    assert metadata.status == "effective"
    assert metadata.review_reasons == []


def test_tuimian_policy_is_marked_undergraduate() -> None:
    title = "浙江财经大学推荐优秀应届本科毕业生免试攻读研究生工作管理办法（试行）"
    text = (
        "第二条 本办法适用于学校纳入国家普通本科招生计划录取的应届本科毕业生"
        "（不含专升本、第二学士学位）的推免工作。"
        "第三条 本办法所称免试，是指应届本科毕业生不必经过全国研究生招生考试初试，"
        "直接进入复试；本办法所称推荐，是指学校按规定对优秀应届本科毕业生进行遴选，"
        "确认其免初试资格并向研究生招生单位推荐。"
        "获得推荐免试攻读研究生资格的学生即为推免生。"
    )

    assert extract_student_types(text, title) == ["本科生"]


def test_real_graduate_policy_still_marked_graduate() -> None:
    assert extract_student_types("本办法适用于全体在校研究生。") == ["研究生"]


def test_doc_number_formats_from_spec() -> None:
    assert extract_doc_number("浙江财经大学文件\n浙财大〔2025〕300号\n正文") == "浙财大〔2025〕300号"
    assert extract_doc_number("浙江财经大学\n浙财大办〔2021〕154号\n正文") == "浙财大办〔2021〕154号"


async def test_missing_metadata_marks_pending_but_keeps_chunks(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    guide_file = FIXTURES / "fallback_guide.txt"
    manifest = _write_policies(
        tmp_path,
        [
            {
                "title": "缓考办理说明",
                "source_portal": "jwc",
                "category": "学生专区",
                "source_url": "https://jwc.zufe.edu.cn/info/1051/missing-meta.htm",
                "file_path": str(guide_file),
            }
        ],
    )

    async with ingestion_db() as session:
        stats = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        assert stats.policies_new == 1
        document = await session.scalar(select(PolicyDocument))
        assert document is not None
        assert document.status == "pending_review"
        assert document.issue_date is None
        assert int(await session.scalar(select(func.count(PolicyChunk.id))) or 0) > 0


def test_relations_extract_repeal_chain_from_adjacent_versions() -> None:
    html_2025 = parse_file(FIXTURES / "policy_2025.html")
    html_2020 = parse_file(FIXTURES / "policy_2020.html")

    relations_2025 = extract_relations(html_2025.text)
    relations_2020 = extract_relations(html_2020.text)

    assert any(
        item.old_doc_number == normalize_doc_number("浙财大学〔2020〕6号")
        and item.relation_type == "repeals"
        and "同时废止" in item.evidence_clause
        for item in relations_2025
    )
    assert any(
        item.old_doc_number == normalize_doc_number("浙财大学[2017] 24号")
        and item.relation_type == "repeals"
        for item in relations_2020
    )

    reference_only = extract_relations(
        "根据《高等学校勤工助学管理办法（2018年修订）》的通知（教财〔2018〕12号）精神，制定本办法。"
    )
    assert not reference_only


def test_chapter_section_article_chunking() -> None:
    parsed = parse_file(FIXTURES / "policy_2025.html")
    chunks = chunk_document(
        parsed.text,
        doc_number="浙财大学〔2025〕9号",
        source_portal="xsgl",
        status="effective",
        applicable_grades=["2023+"],
        source_url="https://xsgl.zufe.edu.cn/example-2025.html",
    )

    assert len(chunks) == 6
    assert [chunk.clause_number for chunk in chunks[:3]] == ["第一条", "第二条", "第三条"]
    assert chunks[0].section_title and "第一章 总则" in chunks[0].section_title
    assert chunks[2].section_title
    assert "第二章 岗位设置与申请" in chunks[2].section_title
    assert "第一节 岗位设置" in chunks[2].section_title
    assert chunks[0].chunk_index == 0
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    assert all(chunk.token_count > 0 for chunk in chunks)
    assert all(
        chunk.metadata_json["doc_number"] == "浙财大学〔2025〕9号" for chunk in chunks
    )
    assert all(chunk.metadata_json["status"] == "effective" for chunk in chunks)
    assert all(
        chunk.metadata_json["source_url"] == "https://xsgl.zufe.edu.cn/example-2025.html"
        for chunk in chunks
    )


def test_fallback_numbering_and_long_clause_overlap() -> None:
    fallback_text = (FIXTURES / "fallback_guide.txt").read_text(encoding="utf-8")
    fallback_chunks = chunk_document(fallback_text)
    clause_numbers = {chunk.clause_number for chunk in fallback_chunks}

    assert "一" in clause_numbers
    assert "（一）" in clause_numbers
    # “1./2.”已并入所属“（一）”条款，不再单独成为切片。
    assert "1" not in clause_numbers
    assert any(
        chunk.section_title and "申请条件" in chunk.section_title
        for chunk in fallback_chunks
    )
    aggregated = [chunk for chunk in fallback_chunks if chunk.clause_number == "（一）"]
    assert len(aggregated) == 1
    assert aggregated[0].section_title == "申请条件 / 适用对象"
    assert "1. 课程结课考试前提出申请。" in aggregated[0].content
    assert "2. 已参加考试后不得补办缓考。" in aggregated[0].content

    sentence = "这一条规定了申请条件、办理材料和审核程序，学院与学校应当依规办理并及时告知学生。"
    long_text = "第十条　" + "".join(f"第{index}项{sentence}" for index in range(1, 25))
    long_chunks = chunk_document(long_text)

    assert len(long_chunks) > 1
    assert all(chunk.clause_number == "第十条" for chunk in long_chunks)
    assert long_chunks[0].content[-40:] in long_chunks[1].content


def test_numbering_merges_level_three_items_into_parent_clause() -> None:
    text = (
        "浙江财经大学“特色寝室”评选条例\n\n"
        "一、基本条件\n"
        "参评寝室须同时满足以下基本条件：\n"
        "1. 寝室成员遵守校纪校规，无违纪处分记录。\n"
        "2. 寝室卫生整洁，无违规使用大功率电器记录。\n\n"
        "二、评选类别\n"
        "（一）党员先锋\n"
        "1. 寝室成员中党员比例不低于百分之五十。\n"
        "2. 在思想引领和志愿服务中表现突出。\n"
        "（二）学风优良\n"
        "1. 寝室成员学习态度端正，成绩优良。\n"
    )

    chunks = chunk_document(text)
    section_titles = [chunk.section_title for chunk in chunks]

    # 同级标题不得串联，纯标题不得单独成片。
    assert "基本条件 / 评选类别" not in section_titles
    assert all(chunk.content.strip() != "二、评选类别" for chunk in chunks)

    basic_chunks = [chunk for chunk in chunks if chunk.clause_number == "一"]
    assert len(basic_chunks) == 1
    basic_chunk = basic_chunks[0]
    assert basic_chunk.section_title == "基本条件"
    assert "一、基本条件" in basic_chunk.content
    assert "参评寝室须同时满足以下基本条件" in basic_chunk.content
    assert "1. 寝室成员遵守校纪校规" in basic_chunk.content
    assert "2. 寝室卫生整洁" in basic_chunk.content
    assert "1." not in (basic_chunk.section_title or "")

    party_chunk = next(chunk for chunk in chunks if chunk.clause_number == "（一）")
    assert party_chunk.section_title == "评选类别 / 党员先锋"
    assert "1. 寝室成员中党员比例" in party_chunk.content
    assert "2. 在思想引领" in party_chunk.content

    study_chunk = next(chunk for chunk in chunks if chunk.clause_number == "（二）")
    assert study_chunk.section_title == "评选类别 / 学风优良"
    assert "1. 寝室成员学习态度端正" in study_chunk.content


def test_numbering_splits_long_parent_clause_at_item_boundaries() -> None:
    filler = "寝室成员应当严格遵守学校各项管理规定并积极参加集体活动，共同营造良好的学习生活环境。"
    items = [f"{index}. {filler * 8}" for index in range(1, 4)]
    text = "\n".join(
        [
            "一、基本条件",
            "参评寝室须同时满足以下基本条件：",
            *items,
        ]
    )

    chunks = chunk_document(text)

    assert len(chunks) > 1
    assert all(chunk.clause_number == "一" for chunk in chunks)
    assert all(chunk.section_title == "基本条件" for chunk in chunks)
    # 切片只落在“1./2./3.”行首，每个编号条目完整保留在同一片内。
    assert all(
        chunk.content.strip().startswith(("一、基本条件", "1.", "2.", "3."))
        for chunk in chunks
    )
    for item in items:
        assert sum(1 for chunk in chunks if item in chunk.content) == 1


def test_numbering_splits_long_level_two_items_at_line_boundaries() -> None:
    filler = "寝室成员应当严格遵守学校各项管理规定并积极参加集体活动，共同营造良好的学习生活环境。"
    items = [f"（{marker}）{filler * 8}" for marker in ("一", "二", "三")]
    text = "\n".join(
        [
            "一、基本条件",
            "参评寝室须同时满足以下基本条件：",
            *items,
        ]
    )

    chunks = chunk_document(text)

    assert len(chunks) > 1
    assert all(chunk.clause_number == "一" for chunk in chunks)
    assert all(chunk.section_title == "基本条件" for chunk in chunks)
    # 长句“（一）/（二）/（三）”并入上级条款后，超长拆片落在其行首。
    assert all(
        chunk.content.strip().startswith(("一、基本条件", "（一）", "（二）", "（三）"))
        for chunk in chunks
    )
    for item in items:
        assert sum(1 for chunk in chunks if item in chunk.content) == 1


def test_numbering_without_parent_headings_keeps_section_title_empty() -> None:
    text = (
        "关于暑期留宿申请事项的说明\n\n"
        "1. 申请时间：6月20日至6月30日。\n"
        "2. 申请方式：登录学工系统在线提交。\n"
        "3. 审核安排：学院于7月5日前完成审核。\n"
    )

    chunks = chunk_document(text)

    assert [chunk.clause_number for chunk in chunks] == ["1", "2", "3"]
    assert all(chunk.section_title is None for chunk in chunks)
    # section_title 不再复制正文，每条正文只出现一次。
    assert all(
        chunk.content.count(f"{index}.") == 1
        for index, chunk in enumerate(chunks, start=1)
    )
    assert "关于暑期留宿申请事项的说明" in chunks[0].content


def test_numbered_sentence_clauses_use_short_labels_without_section_title() -> None:
    text = (
        "浙江财经大学考场规则\n\n"
        "一、考生凭学生证参加考试，并将证件放在课桌右上角。\n"
        "二、考生须提前15分钟进入考场，迟到15分钟以上不得参加考试。\n"
        "三、考生应听从监考人员安排，在指定座位就坐。\n"
    )

    chunks = chunk_document(text)

    assert [chunk.clause_number for chunk in chunks] == ["一", "二", "三"]
    assert all(chunk.section_title is None for chunk in chunks)
    assert "一、考生凭学生证" in chunks[0].content
    assert "二、" not in chunks[0].content
    assert "二、考生须提前15分钟" in chunks[1].content
    assert "三、" not in chunks[1].content
    assert "三、考生应听从" in chunks[2].content


def test_mixed_short_headings_and_sentence_clauses_stay_separated() -> None:
    text = (
        "浙江财经大学关于授予学士学位的工作细则\n\n"
        "一、授予学士学位的条件\n"
        "本科学生符合下列条件者，可授予学士学位：\n"
        "1．坚持四项基本原则，品行端正。\n"
        "二、凡具有下列情况之一者，不能授予学士学位\n"
        "1．本科结业者；\n"
        "三、符合毕业条件的学生，因第二条第2、3、4款不能取得学位，"
        "在校学习期间达到下列条件之一者，仍可授予学士学位\n"
        "1．获得省部级（含）以上奖励者；\n"
        "四、附则\n"
        "1．本细则自2014级开始执行。\n"
    )

    chunks = chunk_document(text)

    assert [chunk.clause_number for chunk in chunks] == ["一", "二", "三", "四"]
    assert chunks[0].section_title == "授予学士学位的条件"
    assert "二、" not in chunks[0].content
    assert chunks[1].section_title is None
    assert chunks[1].content.startswith("二、")
    assert "三、" not in chunks[1].content
    assert chunks[2].section_title is None
    assert chunks[2].content.startswith("三、")
    assert "二、" not in chunks[2].content
    assert chunks[3].section_title == "附则"


def test_hard_wrapped_numbered_clauses_do_not_pollute_section_title() -> None:
    text = (
        "浙江财经大学学生考勤管理规定\n\n"
        "一、为规范学校学生管理行为，维护学校正常的教育教学秩\n"
        "序和生活秩序，保障学生合法权益。\n"
        "二、本规定适用于具有浙江财经大学学籍的普通全日制研究\n"
        "生、本科生和预科学生。\n"
    )

    chunks = chunk_document(text)

    assert [chunk.clause_number for chunk in chunks] == ["一", "二"]
    assert all(chunk.section_title is None for chunk in chunks)
    assert "序和生活秩序" in chunks[0].content
    assert "二、" not in chunks[0].content
    assert "生、本科生和预科学生" in chunks[1].content


async def test_version_chain_and_idempotent_reingest(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    items = [
        _policy_item(
            FIXTURES / "policy_2025.html",
            "https://xsgl.zufe.edu.cn/Website/Home/Detail?test-2025",
        ),
        _policy_item(
            FIXTURES / "policy_2020.html",
            "https://xsgl.zufe.edu.cn/Website/Home/Detail?test-2020",
        ),
        _policy_item(
            FIXTURES / "policy_2017.html",
            "https://xsgl.zufe.edu.cn/Website/Home/Detail?test-2017",
        ),
    ]
    manifest = _write_policies(tmp_path, items)

    async with ingestion_db() as session:
        stats = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        assert stats.policies_new == 3
        assert stats.relations_created == 2
        assert stats.policies_marked_repealed == 2
        assert stats.status_counts == {
            "effective": 1,
            "repealed": 2,
            "pending_review": 0,
        }

        documents = list(
            await session.scalars(select(PolicyDocument).order_by(PolicyDocument.id))
        )
        by_number = {
            normalize_doc_number(document.doc_number or ""): document for document in documents
        }
        assert by_number["浙财大学〔2025〕9号"].status == "effective"
        assert by_number["浙财大学〔2020〕6号"].status == "repealed"
        assert by_number["浙财大学〔2020〕6号"].issue_date == date(2020, 9, 20)
        assert by_number["浙财大学〔2017〕24号"].status == "repealed"

        relations = list(await session.scalars(select(PolicyRelation)))
        assert len(relations) == 2
        assert all(relation.relation_type == "repeals" for relation in relations)
        assert all("同时废止" in (relation.evidence_clause or "") for relation in relations)

        old_2020 = by_number["浙财大学〔2020〕6号"]
        old_chunks = list(
            await session.scalars(
                select(PolicyChunk).where(PolicyChunk.document_id == old_2020.id)
            )
        )
        assert old_chunks
        assert all(chunk.metadata_json["status"] == "repealed" for chunk in old_chunks)

        counts_before = {
            "documents": int(await session.scalar(select(func.count(PolicyDocument.id))) or 0),
            "chunks": int(await session.scalar(select(func.count(PolicyChunk.id))) or 0),
            "relations": int(await session.scalar(select(func.count(PolicyRelation.id))) or 0),
        }

        second_stats = await ingest_corpus(
            session, policies_manifest=manifest, project_root=tmp_path
        )
        await session.commit()

        assert second_stats.policies_new == 0
        assert second_stats.policies_updated == 0
        assert second_stats.policies_skipped == 3
        assert second_stats.relations_created == 0
        assert second_stats.relations_existing == 2
        assert second_stats.policies_marked_repealed == 0
        assert second_stats.status_counts == stats.status_counts

        counts_after = {
            "documents": int(await session.scalar(select(func.count(PolicyDocument.id))) or 0),
            "chunks": int(await session.scalar(select(func.count(PolicyChunk.id))) or 0),
            "relations": int(await session.scalar(select(func.count(PolicyRelation.id))) or 0),
        }
        assert counts_after == counts_before


async def test_csv_manifest_is_supported(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "policies_manifest.csv"
    write_manifest_csv(
        manifest,
        [
            _policy_item(
                FIXTURES / "policy_2025.html",
                "https://xsgl.zufe.edu.cn/Website/Home/Detail?test-csv",
            )
        ],
    )

    async with ingestion_db() as session:
        first = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()
        second = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        assert first.policies_new == 1
        assert second.policies_new == 0
        assert second.policies_skipped == 1
        assert int(await session.scalar(select(func.count(PolicyDocument.id))) or 0) == 1


async def test_ambiguous_title_relation_requires_older_listing_date(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    old_html = tmp_path / "old.html"
    old_html.write_text(
        f"""<html><body><div class="article"><h1>{TITLE}</h1>
        <p>第一条　原《{TITLE}》（浙财大学〔2017〕24号）同时废止。</p>
        </div></body></html>""",
        encoding="utf-8",
    )
    new_html = tmp_path / "new.html"
    new_html.write_text(
        f"""<html><body><div class="article"><h1>{TITLE}</h1>
        <p>第一条　原《{TITLE}》（浙财大学〔2020〕6号）同时废止。</p>
        </div></body></html>""",
        encoding="utf-8",
    )
    items = [
        {
            "title": TITLE,
            "source_portal": "xsgl",
            "category": "学校规章",
            "source_url": "https://xsgl.zufe.edu.cn/Website/Home/Detail?ambiguous-new",
            "file_path": str(new_html),
            "listing_date": "2025-04-17",
        },
        {
            "title": TITLE,
            "source_portal": "xsgl",
            "category": "学校规章",
            "source_url": "https://xsgl.zufe.edu.cn/Website/Home/Detail?ambiguous-old",
            "file_path": str(old_html),
            "listing_date": "2020-10-30",
        },
    ]
    manifest = _write_policies(tmp_path, items)

    async with ingestion_db() as session:
        stats = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        documents = {
            document.source_url: document
            for document in await session.scalars(select(PolicyDocument))
        }
        new_doc = documents["https://xsgl.zufe.edu.cn/Website/Home/Detail?ambiguous-new"]
        old_doc = documents["https://xsgl.zufe.edu.cn/Website/Home/Detail?ambiguous-old"]

        assert stats.relations_created == 1
        relations = list(await session.scalars(select(PolicyRelation)))
        assert len(relations) == 1
        assert relations[0].new_doc_id == new_doc.id
        assert relations[0].old_doc_id == old_doc.id
        assert old_doc.status == "repealed"
        assert new_doc.status == "pending_review"


async def test_bad_attachment_and_missing_file_are_pending(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    bad_pdf = tmp_path / "broken.pdf"
    bad_pdf.write_bytes(b"this is not a pdf")
    items = [
        _policy_item(bad_pdf, "https://open.zufe.edu.cn/broken.pdf", "损坏附件测试办法"),
        {
            "title": "错链测试规定",
            "source_portal": "open",
            "category": "校内规定",
            "source_url": "https://open.zufe.edu.cn/missing.pdf",
            "file_path": str(tmp_path / "does-not-exist.pdf"),
            "download_status": "failed",
        },
    ]
    manifest = _write_policies(tmp_path, items)

    async with ingestion_db() as session:
        stats = await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        assert stats.policies_new == 2
        documents = list(await session.scalars(select(PolicyDocument)))
        assert {document.status for document in documents} == {"pending_review"}
        assert all(document.raw_text is None for document in documents)
        assert int(await session.scalar(select(func.count(PolicyChunk.id))) or 0) == 0


async def test_notice_snapshot_isolation_and_checklist_placeholders(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    notice_manifest = tmp_path / "notices_manifest.json"
    items = [
        {
            "title": "浙江财经大学2026-2027学年校历",
            "source_portal": "jwc",
            "notice_type": "calendar",
            "source_url": "https://jwc.zufe.edu.cn/info/1040/test-calendar.htm",
            "publish_date": "2026-04-24",
            "fetched_at": "2026-11-29T01:02:03+00:00",
            "content": "2026—2027学年校历正文。",
            "attachment_links": ["https://jwc.zufe.edu.cn/calendar.pdf"],
            "is_expired": False,
        },
        {
            "title": "缓考申请注意事项",
            "source_portal": "jwc",
            "notice_type": "guide",
            "source_url": "https://jwc.zufe.edu.cn/info/1051/test-guide.htm",
            "publish_date": "2025-03-05",
            "fetched_at": "2026-11-29T01:02:03+00:00",
            "content": "缓考申请应在考试前向开课学院提出。",
            "attachment_links": [],
            "is_expired": False,
        },
    ]
    write_manifest_json(notice_manifest, items)

    async with ingestion_db() as session:
        first = await ingest_corpus(
            session, notices_manifest=notice_manifest, project_root=tmp_path
        )
        await session.commit()

        assert first.notices_new == 2
        assert first.checklists_created == 11
        assert first.checklists_skipped == 0
        assert int(await session.scalar(select(func.count(PolicyDocument.id))) or 0) == 0
        assert int(await session.scalar(select(func.count(PolicyChunk.id))) or 0) == 0

        notices = list(await session.scalars(select(NoticeSnapshot)))
        assert len(notices) == 2
        assert {notice.notice_type for notice in notices} == {"calendar", "guide"}
        assert all(notice.fetched_at is not None for notice in notices)

        checklists = list(await session.scalars(select(ProcessChecklist)))
        assert len(checklists) == 11
        for checklist in checklists:
            fields = checklist.steps_json
            assert set(fields) == set(CHECKLIST_KEYS)
            assert fields["steps"] == [MISSING_VALUE]
            assert fields["materials"] == MISSING_VALUE
            assert fields["location"] == MISSING_VALUE
            assert fields["deadline"] == MISSING_VALUE
            assert fields["basis_clauses"] == MISSING_VALUE
            assert checklist.source_doc_ids == []
            assert checklist.source_notice_ids == []
        assert (
            int(await session.scalar(select(func.count(ProcessChecklist.id))) or 0) == 11
        )

        second = await ingest_corpus(
            session, notices_manifest=notice_manifest, project_root=tmp_path
        )
        await session.commit()
        assert second.notices_new == 0
        assert second.notices_updated == 0
        assert second.notices_skipped == 2
        assert second.checklists_created == 0
        assert second.checklists_skipped == 11
        assert int(await session.scalar(select(func.count(NoticeSnapshot.id))) or 0) == 2
