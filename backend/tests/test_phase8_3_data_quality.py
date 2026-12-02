"""Phase 8.3 数据采集、解析入库与办事清单质量回归测试。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.notice import NoticeSnapshot, ProcessChecklist
from app.models.policy import PolicyChunk, PolicyDocument, PolicyRelation
from app.schemas.admin import PolicyUpdateRequest, PolicyUploadMetadata
from app.services.admin.policy_admin import update_policy_metadata, upload_policy_document
from app.services.ingestion.chunker import chunk_document
from app.services.ingestion.ingestor import ingest_corpus
from app.services.ingestion.manifest_io import write_manifest_json
from app.services.ingestion.metadata_extractor import (
    extract_applicable_grades,
    extract_doc_number,
    extract_issue_date,
    normalize_doc_number,
)
from app.services.ingestion.parser import parse_document
from app.services.ingestion.process_defaults import (
    MISSING_VALUE,
    normalize_checklist_fields,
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
        PolicyChunk.__table__,
        NoticeSnapshot.__table__,
        ProcessChecklist.__table__,
    ]
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all, tables=tables)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


def _policy_item(path: Path, url: str, **overrides: Any) -> dict[str, Any]:
    item = {
        "title": TITLE,
        "source_portal": "xsgl",
        "category": "学校规章",
        "source_url": url,
        "file_path": str(path),
    }
    item.update(overrides)
    return item


def _write_policies(tmp_path: Path, items: list[dict[str, Any]]) -> Path:
    path = tmp_path / "policies_manifest.json"
    write_manifest_json(path, items)
    return path


async def test_metadata_only_reingest_preserves_chunks_and_embeddings(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    item = _policy_item(
        FIXTURES / "policy_2025.html",
        "https://xsgl.zufe.edu.cn/Website/Home/Detail?phase83-metadata",
        applicable_grades=["2023"],
    )
    manifest = _write_policies(tmp_path, [item])

    async with ingestion_db() as session:
        await ingest_corpus(session, policies_manifest=manifest, project_root=tmp_path)
        await session.commit()

        chunks = list(
            await session.scalars(select(PolicyChunk).order_by(PolicyChunk.id))
        )
        assert chunks
        chunk_ids = [chunk.id for chunk in chunks]
        for chunk in chunks:
            chunk.embedding = "persisted-vector"
        await session.commit()

        updated_manifest = _write_policies(
            tmp_path,
            [{**item, "applicable_grades": ["2024"]}],
        )
        stats = await ingest_corpus(
            session,
            policies_manifest=updated_manifest,
            project_root=tmp_path,
        )
        await session.commit()

        assert stats.policies_updated == 1
        after_chunks = list(
            await session.scalars(select(PolicyChunk).order_by(PolicyChunk.id))
        )
        assert [chunk.id for chunk in after_chunks] == chunk_ids
        assert all(chunk.embedding == "persisted-vector" for chunk in after_chunks)
        assert all(
            chunk.metadata_json["applicable_grades"] == ["2024"]
            for chunk in after_chunks
        )


async def test_notice_title_or_content_change_clears_embedding(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "notices_manifest.json"
    item = {
        "title": "缓考申请注意事项",
        "source_portal": "jwc",
        "notice_type": "guide",
        "source_url": "https://jwc.zufe.edu.cn/info/1051/phase83-notice.htm",
        "publish_date": "2025-03-05",
        "fetched_at": "2026-11-29T01:02:03+00:00",
        "content": "缓考申请应在考试前向开课学院提出。",
        "attachment_links": [],
        "is_expired": False,
    }
    write_manifest_json(manifest, [item])

    async with ingestion_db() as session:
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()

        notice = await session.scalar(select(NoticeSnapshot))
        assert notice is not None
        notice.embedding = "old-vector"
        await session.commit()

        write_manifest_json(
            manifest,
            [{**item, "content": "缓考申请须在考试前提交书面材料。"}],
        )
        stats = await ingest_corpus(
            session, notices_manifest=manifest, project_root=tmp_path
        )
        await session.commit()
        await session.refresh(notice)

        assert stats.notices_updated == 1
        assert notice.embedding is None

        notice.embedding = "old-vector"
        await session.commit()
        write_manifest_json(
            manifest,
            [
                {
                    **item,
                    "title": "缓考申请办理指南",
                    "content": "缓考申请须在考试前提交书面材料。",
                }
            ],
        )
        await ingest_corpus(session, notices_manifest=manifest, project_root=tmp_path)
        await session.commit()
        await session.refresh(notice)

        assert notice.embedding is None


async def test_effective_status_survives_old_manifest_and_explicit_correction(
    ingestion_db: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    content = "第一条　为规范管理，制定本办法。\n第二条　本办法适用于全体本科生。"
    policy_file = tmp_path / "no_metadata_policy.txt"
    policy_file.write_text(content, encoding="utf-8")
    parsed = parse_document(content.encode("utf-8"), filename="no_metadata_policy.txt")
    assert parsed.ok

    manifest = _write_policies(
        tmp_path,
        [
            {
                "title": "已有核验办法",
                "source_portal": "jwc",
                "source_url": "https://jwc.zufe.edu.cn/info/phase83-status.htm",
                "file_path": str(policy_file),
            }
        ],
    )

    async with ingestion_db() as session:
        document = PolicyDocument(
            title="已有核验办法",
            doc_number="浙财大学〔2020〕1号",
            source_portal="jwc",
            source_url="https://jwc.zufe.edu.cn/info/phase83-status.htm",
            category="学校规章",
            attachment_url="https://jwc.zufe.edu.cn/files/phase83.pdf",
            issue_date=date(2020, 1, 1),
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text=parsed.text,
            content_hash=parsed.content_hash,
        )
        session.add(document)
        await session.commit()

        stats = await ingest_corpus(
            session, policies_manifest=manifest, project_root=tmp_path
        )
        await session.commit()

        assert stats.policies_updated == 1
        await session.refresh(document)
        assert document.status == "effective"
        assert document.doc_number == "浙财大学〔2020〕1号"
        assert document.issue_date == date(2020, 1, 1)
        assert document.category == "学校规章"
        assert document.attachment_url == "https://jwc.zufe.edu.cn/files/phase83.pdf"
        chunks = list(await session.scalars(select(PolicyChunk)))
        assert chunks
        assert all(chunk.metadata_json["status"] == "effective" for chunk in chunks)

        document.status = "repealed"
        await session.commit()

        corrected_manifest = _write_policies(
            tmp_path,
            [
                {
                    "title": "已有核验办法",
                    "source_portal": "jwc",
                    "source_url": "https://jwc.zufe.edu.cn/info/phase83-status.htm",
                    "file_path": str(policy_file),
                    "status": "effective",
                }
            ],
        )
        await ingest_corpus(
            session,
            policies_manifest=corrected_manifest,
            project_root=tmp_path,
        )
        await session.commit()

        await session.refresh(document)
        assert document.status == "effective"
        chunks = list(await session.scalars(select(PolicyChunk)))
        assert all(chunk.metadata_json["status"] == "effective" for chunk in chunks)


def test_html_table_and_maintenance_text_are_preserved() -> None:
    html = """<html><head><meta charset="gb18030">
    <title>浙江财经大学学生权益保障办法 - 学生工作部</title></head><body>
    <div class="article">
      <h1>浙江财经大学学生权益保障办法</h1>
      <p>维护教学秩序，保障学生合法权益。</p>
      <p>维护时间为每周一至周五。</p>
      <p>主办单位：学生工作部</p>
      <p>网站维护：信息中心</p>
      <p>本站维护：网络中心</p>
      <table>
        <tr><th>项目</th><th>标准</th></tr>
        <tr><td>国家奖学金</td><td>8000元</td></tr>
      </table>
      <p>第一条　为规范学生管理，制定本办法。</p>
    </div></body></html>"""

    parsed = parse_document(
        html.encode("gb18030"),
        filename="policy.html",
        content_type="text/html",
    )
    assert parsed.ok
    assert "维护教学秩序" in parsed.text
    assert "维护时间为每周一至周五" in parsed.text
    assert "主办单位" not in parsed.text
    assert "网站维护" not in parsed.text
    assert "本站维护" not in parsed.text
    assert "项目 | 标准" in parsed.text
    assert "国家奖学金 | 8000元" in parsed.text

    # 缺少 meta charset 时仍应通过 GB18030/GBK 回退正确解码。
    no_meta = html.replace('<meta charset="gb18030">', "")
    decoded = parse_document(
        no_meta.encode("gbk"),
        filename="policy_gbk.html",
        content_type="text/html",
    )
    assert decoded.ok
    assert "维护教学秩序" in decoded.text


def test_preamble_is_preserved_before_first_clause() -> None:
    long_preamble = (
        "浙江财经大学关于印发《学生管理办法》的通知\n"
        "浙财大学〔2025〕1号\n"
        + "为规范学生管理，保障学生权益，结合学校实际，制定本办法。" * 8
    )
    long_text = (
        f"{long_preamble}\n"
        "第一条　本办法适用于全体本科生。\n"
        "第二条　学生应当遵守校纪校规。"
    )
    chunks = chunk_document(long_text)

    assert chunks[0].clause_number == "前言"
    assert "为规范学生管理" in chunks[0].content

    short_text = (
        "浙江财经大学学生管理办法\n"
        "浙财大学〔2025〕1号\n"
        "第一条　本办法适用于全体本科生。"
    )
    short_chunks = chunk_document(short_text)

    assert short_chunks[0].clause_number == "第一条"
    assert "浙财大学〔2025〕1号" in short_chunks[0].content


def test_header_doc_number_and_signature_date_after_repeal_clause() -> None:
    text = (
        "浙江财经大学文件\n"
        "浙财大学〔2025〕9号\n"
        "关于印发《浙江财经大学学生管理办法》的通知\n"
        "各学院：\n\n"
        "第一条　为规范学生管理，制定本办法。\n\n"
        "第六条　原《浙江财经大学学生管理办法》"
        "（浙财大学〔2020〕6号）同时废止。\n\n"
        "2025年4月1日\n"
    )

    assert extract_doc_number(text) == "浙财大学〔2025〕9号"
    assert extract_issue_date(text) == date(2025, 4, 1)
    assert extract_applicable_grades("本办法适用于2022级、2023级及以后本科生。") == [
        "2022",
        "2023+",
    ]


def test_relations_bind_doc_number_after_title_and_skip_upper_law() -> None:
    sentence = (
        "根据《高等学校学生管理规定》（教育部令第41号）制定本办法，"
        "原《浙江财经大学学生管理办法》（浙财大学〔2020〕6号）同时废止。"
    )
    relations = extract_relations(sentence)

    assert len(relations) == 1
    assert relations[0].old_title == "浙江财经大学学生管理办法"
    assert relations[0].old_doc_number == normalize_doc_number("浙财大学〔2020〕6号")
    assert relations[0].relation_type == "repeals"
    assert all("高等学校学生管理规定" not in (item.old_title or "") for item in relations)

    multi_title = (
        "原《旧办法》（浙财大学〔2019〕3号）同时废止，"
        "新《新办法》自2025年9月1日起施行。"
    )
    multi_relations = extract_relations(multi_title)
    assert len(multi_relations) == 1
    assert multi_relations[0].old_doc_number == normalize_doc_number("浙财大学〔2019〕3号")


def test_normalize_checklist_fields_serializes_lists() -> None:
    fields = normalize_checklist_fields(
        {
            "steps": ["1. 提交申请", "2. 学院审核"],
            "materials": ["申请表", " 身份证复印件 ", ""],
            "location": "学生处",
            "deadline": "",
            "basis_clauses": [],
        }
    )

    assert fields["steps"] == ["1. 提交申请", "2. 学院审核"]
    assert fields["materials"] == "申请表；身份证复印件"
    assert fields["location"] == "学生处"
    assert fields["deadline"] == MISSING_VALUE
    assert fields["basis_clauses"] == MISSING_VALUE


def test_policy_update_request_rejects_empty_lists() -> None:
    with pytest.raises(ValidationError):
        PolicyUpdateRequest(applicable_grades=[])
    with pytest.raises(ValidationError):
        PolicyUpdateRequest(applicable_student_types=["  "])

    payload = PolicyUpdateRequest(
        applicable_grades=[" 2023级 ", ""],
        category="  学生工作  ",
    )
    assert payload.applicable_grades == ["2023级"]
    assert payload.category == "学生工作"
    assert PolicyUpdateRequest(doc_number="   ").doc_number is None


async def test_admin_update_syncs_student_types_to_chunks(
    ingestion_db: async_sessionmaker[AsyncSession],
) -> None:
    async with ingestion_db() as session:
        document = PolicyDocument(
            title="浙江财经大学测试办法",
            source_portal="open",
            status="effective",
            applicable_grades=["all"],
            applicable_student_types=["本科生"],
            raw_text="第一条　测试正文。",
            content_hash="phase83-admin-update",
        )
        session.add(document)
        await session.flush()
        chunk = PolicyChunk(
            document_id=document.id,
            content="第一条　测试正文。",
            chunk_index=0,
            metadata_json={
                "status": "effective",
                "applicable_grades": ["all"],
                "applicable_student_types": ["本科生"],
            },
        )
        session.add(chunk)
        await session.commit()

        count = await update_policy_metadata(
            session,
            document=document,
            payload=PolicyUpdateRequest(applicable_student_types=["硕士研究生"]),
        )
        await session.commit()

        assert count == 1
        assert chunk.metadata_json["applicable_student_types"] == ["硕士研究生"]


async def test_upload_merge_keeps_existing_metadata_and_attachment_url(
    ingestion_db: async_sessionmaker[AsyncSession],
) -> None:
    data = (FIXTURES / "policy_2025.html").read_bytes()

    async with ingestion_db() as session:
        first = await upload_policy_document(
            session,
            data=data,
            filename="policy_2025.html",
            content_type="text/html",
            metadata=PolicyUploadMetadata(
                title=TITLE,
                source_portal="xsgl",
                category="学校规章",
                source_url="https://xsgl.zufe.edu.cn/Website/Home/Detail?upload-merge",
            ),
        )
        await session.commit()
        assert first.created is True

        second = await upload_policy_document(
            session,
            data=data,
            filename="policy_2025.html",
            content_type="text/html",
            metadata=PolicyUploadMetadata(),
        )
        await session.commit()

        assert second.created is False
        assert second.document.category == "学校规章"
        assert second.document.source_portal == "xsgl"
        assert (
            second.document.source_url
            == "https://xsgl.zufe.edu.cn/Website/Home/Detail?upload-merge"
        )
        assert second.document.attachment_url is None
