"""Phase 10.1：多模态图片解析、附件结构兼容与版本冲突隔离。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx

from app.schemas.notices import NoticeListItem
from app.services.ingestion.image_notices import (
    image_bytes_to_data_uri,
    is_image_attachment,
)
from app.services.llm.deepseek import DeepSeekClient
from app.services.qa.prompts import build_g2_messages, format_version_context
from app.services.retrieval.types import (
    Evidence,
    QuerySlots,
    VersionContext,
    VersionDocument,
)

CONFLICT_TITLE = "浙江财经大学本科学生奖学金评审办法"


def _conflict_context() -> VersionContext:
    return VersionContext(
        valid_doc_ids=[1, 24],
        version_conflict=True,
        conflict_titles=[CONFLICT_TITLE],
        matched_documents=[
            VersionDocument(
                id=1,
                title=CONFLICT_TITLE,
                doc_number="浙财大〔2023〕1号",
                status="effective",
                issue_date=None,
                source_url="https://open.zufe.edu.cn/info/1.htm",
            ),
            VersionDocument(
                id=24,
                title=CONFLICT_TITLE,
                doc_number="浙财大〔2025〕24号",
                status="effective",
                issue_date=None,
                source_url="https://open.zufe.edu.cn/info/24.htm",
            ),
        ],
        warnings=["检测到同一事项存在多个现行有效版本，回答将提示版本冲突。"],
    )


def test_calendar_prompt_skips_unrelated_version_conflict() -> None:
    evidence = [
        Evidence(
            index=1,
            source_type="校历",
            content="2026-2027学年第一学期9月7日开学。",
            doc_title="浙江财经大学2026-2027学年校历",
            notice_id=1,
        )
    ]
    context = _conflict_context()

    text = format_version_context(context, evidence)
    messages = build_g2_messages(
        "2026-2027学年校历安排",
        QuerySlots(intent="notice_query"),
        evidence,
        context,
        [],
    )

    assert text == "未匹配到具体版本记录。"
    assert CONFLICT_TITLE not in messages[1]["content"]
    assert "版本冲突" not in messages[1]["content"]


def test_conflict_documents_stay_when_evidence_is_relevant() -> None:
    evidence = [
        Evidence(
            index=1,
            source_type="正式政策",
            content="奖学金评审条件。",
            doc_title=CONFLICT_TITLE,
            doc_id=24,
        )
    ]

    text = format_version_context(_conflict_context(), evidence)

    assert "id=1" in text
    assert "id=24" in text
    assert "多个现行有效版本" in text


def test_deepseek_extract_image_text_uses_multimodal_blocks() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["payload"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "校历正文：9月7日开学。"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 20},
            },
        )

    async def scenario() -> str:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = DeepSeekClient(
            api_key="test-key",
            base_url="https://example.invalid",
            model="deepseek-flash",
            max_retries=0,
            client=http_client,
        )
        try:
            return await client.extract_image_text(
                "data:image/png;base64,AAAA",
                title="浙江财经大学2026-2027学年校历",
            )
        finally:
            await client.aclose()
            await http_client.aclose()

    text = asyncio.run(scenario())
    payload = captured["payload"]
    assert isinstance(payload, dict)
    messages = payload["messages"]
    assert text == "校历正文：9月7日开学。"
    assert messages[1]["content"][0]["type"] == "text"
    assert messages[1]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,AAAA"},
    }


def test_image_data_uri_and_legacy_attachment_compatibility() -> None:
    data_uri = image_bytes_to_data_uri(b"\x89PNG\r\n\x1a\nfake-image")
    assert data_uri.startswith("data:image/png;base64,")
    assert is_image_attachment("https://jwc.zufe.edu.cn/__local/a.jpg") is True
    assert is_image_attachment({"name": "校历原图", "url": "https://x/a.jpg"}) is True
    assert is_image_attachment("https://jwc.zufe.edu.cn/download.jsp?wbfileid=1") is False

    item = NoticeListItem(
        id=1,
        title="校历",
        source_portal="jwc",
        notice_type="calendar",
        source_url="https://jwc.zufe.edu.cn/info/1.htm",
        fetched_at=datetime(2026, 12, 3, tzinfo=UTC),
        attachment_links=[
            "https://jwc.zufe.edu.cn/download.jsp?wbfileid=1",
            {"name": "校历原图", "url": "https://jwc.zufe.edu.cn/a.jpg"},
        ],
        is_expired=False,
    )

    assert item.attachment_links[0] == "https://jwc.zufe.edu.cn/download.jsp?wbfileid=1"
    attachment = item.attachment_links[1]
    assert not isinstance(attachment, str)
    assert attachment.name == "校历原图"
