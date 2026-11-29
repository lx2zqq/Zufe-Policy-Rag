"""bge-reranker-v2-m3 重排 API 封装。"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.core.config import settings
from app.services.llm.client import (
    BaseHTTPClient,
    CallMetadata,
    LLMError,
    RerankItem,
    RerankOutcome,
    SleepFunction,
)


class RerankerClient(BaseHTTPClient):
    """兼容 SiliconFlow/OpenAI 风格 /rerank 请求与响应。"""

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
        self.model = model or settings.rerank_model
        super().__init__(
            provider="rerank",
            base_url=base_url if base_url is not None else settings.rerank_base_url,
            api_key=settings.rerank_api_key if api_key is None else api_key,
            timeout_seconds=(
                settings.rerank_timeout_seconds
                if timeout_seconds is None
                else timeout_seconds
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

    async def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        top_n: int | None = None,
    ) -> RerankOutcome:
        if not documents:
            return RerankOutcome(
                items=[],
                metadata=CallMetadata(provider=self.provider, model=self.model),
                fallback_used=False,
            )

        payload = {
            "model": self.model,
            "query": query,
            "documents": documents,
            "top_n": top_n or len(documents),
            "return_documents": False,
        }
        data, latency_ms = await self.post_json("rerank", payload)
        raw_items = _extract_results(data)
        if not raw_items:
            raise LLMError("重排接口没有返回有效结果", provider=self.provider)

        items: list[RerankItem] = []
        seen: set[int] = set()
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            try:
                index = int(raw.get("index"))
                score = float(raw.get("relevance_score", raw.get("score")))
            except (TypeError, ValueError):
                continue
            if index < 0 or index >= len(documents) or index in seen:
                continue
            seen.add(index)
            items.append(RerankItem(index=index, score=score))

        if not items:
            raise LLMError("重排接口返回的序号全部非法", provider=self.provider)

        items.sort(key=lambda item: (-item.score, item.index))
        if top_n is not None:
            items = items[:top_n]

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = int(
            usage.get("total_tokens")
            or usage.get("prompt_tokens")
            or usage.get("input_tokens")
            or 0
        )
        metadata = CallMetadata(
            provider=self.provider,
            model=self.model,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=0,
            fallback_used=False,
        )
        return RerankOutcome(items=items, metadata=metadata, fallback_used=False)


def _extract_results(data: dict[str, Any]) -> list[Any]:
    """兼容 results / data / output.results 三种常见响应结构。"""

    for value in (
        data.get("results"),
        data.get("data"),
        (data.get("output") or {}).get("results")
        if isinstance(data.get("output"), dict)
        else None,
    ):
        if isinstance(value, list):
            return value
    return []
