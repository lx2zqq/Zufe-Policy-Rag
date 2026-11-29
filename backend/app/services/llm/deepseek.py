"""DeepSeek Chat 封装：证据生成与列表式重排降级。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from pydantic import BaseModel

from app.core.config import settings
from app.services.llm.client import (
    BaseHTTPClient,
    CallMetadata,
    LLMError,
    RerankItem,
    RerankOutcome,
    SleepFunction,
)


class ChatResult(BaseModel):
    """对话生成结果。"""

    content: str
    metadata: CallMetadata


class DeepSeekClient(BaseHTTPClient):
    """DeepSeek OpenAI 兼容接口客户端。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        backoff_base_seconds: float | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: SleepFunction = asyncio.sleep,
    ) -> None:
        self.model = model or settings.deepseek_model
        super().__init__(
            provider="deepseek",
            base_url=base_url or settings.deepseek_base_url,
            api_key=settings.deepseek_api_key if api_key is None else api_key,
            timeout_seconds=(
                settings.chat_timeout_seconds if timeout_seconds is None else timeout_seconds
            ),
            max_retries=settings.llm_max_retries if max_retries is None else max_retries,
            backoff_base_seconds=(
                settings.llm_backoff_base_seconds
                if backoff_base_seconds is None
                else backoff_base_seconds
            ),
            client=client,
            sleep=sleep,
        )

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1200,
    ) -> ChatResult:
        """调用 DeepSeek Chat，返回正文与 Token/耗时信息。"""

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        data, latency_ms = await self.post_json("chat/completions", payload)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("DeepSeek 返回结果缺少 choices", provider=self.provider)

        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LLMError("DeepSeek 返回了空回答", provider=self.provider)

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        metadata = CallMetadata(
            provider=self.provider,
            model=self.model,
            latency_ms=latency_ms,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            fallback_used=False,
        )
        return ChatResult(content=content.strip(), metadata=metadata)

    async def rerank_documents(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
        fallback_used: bool = True,
    ) -> RerankOutcome:
        """列表式重排，供 bge-reranker-v2-m3 不可用时降级。"""

        if not documents:
            return RerankOutcome(
                items=[],
                metadata=CallMetadata(
                    provider=self.provider,
                    model=self.model,
                    fallback_used=fallback_used,
                ),
                fallback_used=fallback_used,
            )

        candidate_lines = [
            f"[{index}] {document[:1200]}"
            for index, document in enumerate(documents)
        ]
        messages = [
            {
                "role": "system",
                "content": (
                    "你是高校政策检索重排器。请根据用户问题判断每个候选条款的相关性，"
                    "只输出 JSON 对象，格式为 "
                    '{"results":[{"index":0,"score":0.0}]}。'
                    "index 必须使用候选编号，score 为 0 到 1 的数字，不得输出解释。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"用户问题：{query}\n\n候选条款：\n" + "\n".join(candidate_lines)
                ),
            },
        ]
        result = await self.chat(messages, temperature=0.0, max_tokens=900)
        payload = _extract_json(result.content)
        raw_items = payload.get("results", payload) if isinstance(payload, dict) else payload
        if not isinstance(raw_items, list):
            raise LLMError("DeepSeek 重排结果不是列表", provider=self.provider)

        items: list[RerankItem] = []
        seen: set[int] = set()
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            try:
                index = int(raw.get("index"))
                score = float(raw.get("score", raw.get("relevance_score")))
            except (TypeError, ValueError):
                continue
            if index < 0 or index >= len(documents) or index in seen:
                continue
            seen.add(index)
            items.append(RerankItem(index=index, score=min(1.0, max(0.0, score))))

        if not items:
            raise LLMError("DeepSeek 重排结果没有有效候选", provider=self.provider)

        items.sort(key=lambda item: (-item.score, item.index))
        if top_n is not None:
            items = items[:top_n]

        metadata = result.metadata.model_copy(
            update={"fallback_used": fallback_used}
        )
        return RerankOutcome(
            items=items,
            metadata=metadata,
            fallback_used=fallback_used,
        )


def _extract_json(content: str) -> Any:
    """兼容模型偶尔包裹 Markdown 代码块或说明文字的输出。"""

    stripped = content.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()

    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    object_start = stripped.find("{")
    object_end = stripped.rfind("}")
    if object_start >= 0 and object_end > object_start:
        try:
            return json.loads(stripped[object_start : object_end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError("DeepSeek 重排结果 JSON 解析失败", provider="deepseek") from exc

    list_start = stripped.find("[")
    list_end = stripped.rfind("]")
    if list_start >= 0 and list_end > list_start:
        try:
            return json.loads(stripped[list_start : list_end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError("DeepSeek 重排结果 JSON 解析失败", provider="deepseek") from exc

    raise LLMError("DeepSeek 重排结果 JSON 解析失败", provider="deepseek")
