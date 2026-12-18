"""Phase 10.1：多模态图片解析、附件结构兼容与版本冲突隔离。"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from datetime import UTC, datetime

import httpx
import pytest

from app.schemas.notices import NoticeListItem
from app.services.ingestion import image_notices as image_notices_module
from app.services.ingestion.image_notices import (
    image_bytes_to_data_uri,
    image_source_to_data_uri,
    is_image_attachment,
)
from app.services.llm.client import LLMError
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
    assert payload["max_tokens"] >= 4096
    assert payload["reasoning_effort"] == "low"
    assert messages[1]["content"][0]["type"] == "text"
    assert messages[1]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,AAAA"},
    }


def test_deepseek_extract_image_text_error_reports_empty_content_details() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "reasoning_content": "先分析校历表格……",
                        },
                        "finish_reason": "length",
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 4096},
            },
        )

    async def scenario() -> None:
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = DeepSeekClient(
            api_key="test-key",
            base_url="https://example.invalid",
            model="deepseek-flash",
            max_retries=0,
            client=http_client,
        )
        try:
            with pytest.raises(LLMError) as exc_info:
                await client.extract_image_text(
                    "data:image/png;base64,AAAA",
                    title="校历",
                )
        finally:
            await client.aclose()
            await http_client.aclose()

        message = str(exc_info.value)
        assert "finish_reason=length" in message
        assert "model=deepseek-flash" in message
        assert "reasoning_content=有" in message

    asyncio.run(scenario())


def test_deepseek_extract_image_text_falls_back_without_reasoning_effort() -> None:
    payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        payloads.append(payload)
        if len(payloads) == 1:
            return httpx.Response(400, json={"error": "unsupported reasoning_effort"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "校历正文"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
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
                title="校历",
            )
        finally:
            await client.aclose()
            await http_client.aclose()

    assert asyncio.run(scenario()) == "校历正文"
    assert len(payloads) == 2
    assert payloads[0].get("reasoning_effort") == "low"
    assert "reasoning_effort" not in payloads[1]


def test_image_source_downloads_locally_before_data_uri(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    png = b"\x89PNG\r\n\x1a\nfake-image"

    async def fake_resolve(host: str, port: int) -> list[str]:
        assert host == "jwc.zufe.edu.cn"
        return ["93.184.216.34"]

    monkeypatch.setattr(image_notices_module, "_resolve_host_ips", fake_resolve)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://jwc.zufe.edu.cn/a.png"
        return httpx.Response(
            200,
            content=png,
            headers={"Content-Type": "image/png"},
        )

    async def scenario() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            return await image_source_to_data_uri(
                "https://jwc.zufe.edu.cn/a.png",
                client=http_client,
            )

    data_uri = asyncio.run(scenario())
    assert data_uri == "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def test_large_calendar_image_is_resized_for_vision() -> None:
    image_module = pytest.importorskip("PIL.Image")
    image = image_module.new("RGB", (3000, 1200), color=(255, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    data_uri = image_bytes_to_data_uri(buffer.getvalue(), content_type="image/png")
    assert data_uri.startswith("data:image/jpeg;base64,")
    decoded = base64.b64decode(data_uri.split(",", 1)[1])
    with image_module.open(io.BytesIO(decoded)) as resized:
        assert max(resized.size) <= 2048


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
