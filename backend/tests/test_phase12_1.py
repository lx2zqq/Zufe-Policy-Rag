"""Phase 12.1：PDF 段落重排、表格块切分与附件边界回归测试。"""

from __future__ import annotations

import pytest

from app.services.ingestion import parser as parser_module
from app.services.ingestion.chunker import MAX_CHUNK_CHARS, chunk_document
from app.services.ingestion.parser import reflow_pdf_lines, reflow_plain_text


def _markdown_table(header: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * len(header)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def _table_lines(content: str, header: list[str], separator: str) -> tuple[list[str], list[str]]:
    lines = [line for line in content.splitlines() if line.strip()]
    header_index = lines.index(header)
    assert lines[header_index + 1] == separator
    return lines[:header_index], lines[header_index + 2 :]


def test_reflow_merges_soft_wraps_but_keeps_structural_lines() -> None:
    lines = [
        "浙江财经大学本科学生",
        "奖学金评审办法",
        "第一章 总则",
        "第一条 为规范奖学金评审工作，",
        "保障评审公平公正，结合学校实际，制定本办法。",
        "第二条 本办法适用于",
        "全日制在校本科生。",
        "一、申请条件",
        "（一）热爱祖国；",
        "1. 学习成绩优良；",
        "附件1 科技竞赛加分项目及分值",
        "注：详见下表",
        "| 项目 | 分值 |",
        "| --- | --- |",
        "| 国家级 | 10 |",
        "— 2 —",
    ]

    text = reflow_pdf_lines(lines)

    assert "浙江财经大学本科学生奖学金评审办法" in text
    assert "第一条 为规范奖学金评审工作，保障评审公平公正，结合学校实际，制定本办法。" in text
    assert "第二条 本办法适用于全日制在校本科生。" in text
    assert "\n第一章 总则\n" in text
    assert "\n一、申请条件\n" in text
    assert "\n（一）热爱祖国；\n" in text
    assert "\n1. 学习成绩优良；\n" in text
    assert "\n附件1 科技竞赛加分项目及分值\n" in text
    assert "\n注：详见下表\n" in text
    assert "\n| 项目 | 分值 |\n| --- | --- |\n| 国家级 | 10 |" in text
    assert "— 2 —" not in text

    assert reflow_plain_text("第一段被硬换行\n拆开了。") == "第一段被硬换行拆开了。"
    assert reflow_plain_text("英文词之间\n需要空格") == "英文词之间需要空格"
    assert reflow_plain_text("Python\nfunction") == "Python function"


def test_long_markdown_table_splits_on_rows_and_repeats_header() -> None:
    header = ["项目", "分值", "说明"]
    separator = "| --- | --- | --- |"
    body = [
        [f"项目{index}", str(index), "这是一段用于测试超长表格切分的说明文字" * 3]
        for index in range(30)
    ]
    table = _markdown_table(header, body)
    text = "附件1 科技竞赛加分项目及分值\n" + table

    chunks = chunk_document(text)

    assert len(chunks) > 1
    collected_rows: list[str] = []
    for chunk in chunks:
        assert chunk.clause_number == "附件1 科技竞赛加分项目及分值"
        assert len(chunk.content) <= MAX_CHUNK_CHARS
        _, rows = _table_lines(chunk.content, "| 项目 | 分值 | 说明 |", separator)
        assert rows
        collected_rows.extend(rows)

    expected_rows = ["| " + " | ".join(row) + " |" for row in body]
    assert collected_rows == expected_rows
    # 数据行不重复，说明表格切片没有做半句/半行重叠。
    assert len(collected_rows) == len(set(collected_rows))


def test_attachments_are_split_as_independent_sections() -> None:
    table_one = _markdown_table(["项目", "分值"], [["国家级", "10"]])
    table_two = _markdown_table(["事项", "说明"], [["申请", "每学年一次"]])
    table_three = _markdown_table(["等级", "比例"], [["一等", "20%"]])
    text = "\n".join(
        [
            "第二十一条 学生应当如实提交材料。",
            "第二十二条 本办法由学生处负责解释。",
            "附件1 科技竞赛加分项目及分值",
            table_one,
            "附件2 其他事项说明",
            table_two,
            "附件3 名额分配表",
            table_three,
        ]
    )

    chunks = chunk_document(text)
    attachments = [
        chunk for chunk in chunks if (chunk.clause_number or "").startswith("附件")
    ]

    assert len(attachments) == 3
    assert [chunk.clause_number for chunk in attachments] == [
        "附件1 科技竞赛加分项目及分值",
        "附件2 其他事项说明",
        "附件3 名额分配表",
    ]
    assert [chunk.section_title for chunk in attachments] == [
        "附件1 科技竞赛加分项目及分值",
        "附件2 其他事项说明",
        "附件3 名额分配表",
    ]
    assert all("| --- |" in chunk.content for chunk in attachments)
    assert not any(
        chunk.content.count("附件1") and chunk.content.count("附件2")
        for chunk in chunks
    )
    article_chunks = [
        chunk for chunk in chunks if (chunk.clause_number or "").startswith("第二十")
    ]
    assert article_chunks
    assert all("附件" not in chunk.content for chunk in article_chunks)


def test_note_numbers_do_not_become_headings_and_table_is_not_swallowed() -> None:
    rows = [[f"学院{index}", str(100 - index)] for index in range(12)]
    table = _markdown_table(["学院", "名额"], rows)
    text = "\n".join(
        [
            "关于分流名额的说明",
            "注：",
            "1. 缓考按零分计算。",
            "2. 分流名额确定原则如下。",
            table,
        ]
    )

    chunks = chunk_document(text)

    assert all(chunk.clause_number != "2" for chunk in chunks)
    table_chunks = [chunk for chunk in chunks if "| 学院 | 名额 |" in chunk.content]
    assert table_chunks
    for chunk in table_chunks:
        lines = [line for line in chunk.content.splitlines() if line.strip()]
        assert "| 学院 | 名额 |" in lines[:2]
        assert "| --- | --- |" in lines[:2]
    assert any("缓考按零分计算" in chunk.content for chunk in chunks)


def test_note_numbers_stay_inside_existing_heading() -> None:
    rows = [[f"专业{index}", str(index)] for index in range(10)]
    table = _markdown_table(["专业", "名额"], rows)
    text = "\n".join(
        [
            "一、总则",
            "学校根据办学条件确定分流名额。",
            "注：",
            "1. 缓考按零分计算。",
            "2. 分流名额确定原则如下。",
            table,
        ]
    )

    chunks = chunk_document(text)

    assert any((chunk.clause_number or "").startswith("一、总则") for chunk in chunks)
    assert all(chunk.clause_number != "2" for chunk in chunks)
    assert any("| 专业 | 名额 |" in chunk.content for chunk in chunks)


def test_reflow_keeps_doc_number_title_and_addressee_separate() -> None:
    title = "关于印发《浙江财经大学 2026 级本科生大类分流与准入实施方案》的通知"
    lines = [
        "浙财大〔2026〕342 号",
        title,
        "各部门、各单位：",
        "《浙江财经大学 2026 级本科生大类分流与准入实施方案》已经学校讨论通过，请遵照执行。",
    ]

    text = reflow_pdf_lines(lines)
    rendered = text.splitlines()

    assert rendered[:4] == [
        "浙财大〔2026〕342 号",
        title,
        "各部门、各单位：",
        "《浙江财经大学 2026 级本科生大类分流与准入实施方案》已经学校讨论通过，请遵照执行。",
    ]
    assert parser_module._guess_title(text) == title


def test_single_row_table_at_page_top_inherits_previous_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdfplumber = pytest.importorskip("pdfplumber")

    class FakeTable:
        def __init__(self, top: float, rows: list[list[str]]) -> None:
            self.bbox = (0.0, top, 500.0, top + 20.0)
            self._rows = rows

        def extract(self) -> list[list[str]]:
            return [list(row) for row in self._rows]

    class FakePage:
        width = 595.0
        height = 842.0

        def __init__(self, tables: list[FakeTable]) -> None:
            self._tables = tables

        def find_tables(self) -> list[FakeTable]:
            return self._tables

        def extract_text(self) -> str:
            return ""

        def crop(self, _bbox: tuple[float, float, float, float]) -> FakePage:
            return self

    class FakePdf:
        def __init__(self, pages: list[FakePage]) -> None:
            self.pages = pages

        def __enter__(self) -> FakePdf:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

    header = [
        "学院",
        "申请时间",
        "转入时间",
        "专业",
        "准入对象",
        "准入比例",
        "准入条件",
        "筛选依据",
    ]
    pages = [
        FakePage(
            [
                FakeTable(
                    200.0,
                    [
                        header,
                        ["艺术学院", "第2学期", "第3学期", "书法学", "院内", "学院自设", "条件", "依据"],
                    ],
                )
            ]
        ),
        # 尾部空列必须保留，列数才能与上一页表头一致。
        FakePage([FakeTable(60.0, [["", "", "", "书法学", "院内", "学院自设", "", ""]])]),
    ]
    monkeypatch.setattr(pdfplumber, "open", lambda _data: FakePdf(pages))

    text = parser_module._extract_pdf_with_pdfplumber(b"%PDF-fake")

    assert "| " + " | ".join(header) + " |" in text
    calligraphy_lines = [line for line in text.splitlines() if "书法学" in line]
    assert len(calligraphy_lines) == 2
    assert all(line.startswith("|") for line in calligraphy_lines)
    assert calligraphy_lines[1].startswith(
        "| 艺术学院 | 第2学期 | 第3学期 | 书法学 | 院内 | 学院自设 |"
    )
