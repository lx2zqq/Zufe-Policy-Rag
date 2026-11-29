"""智谱 Embedding 封装：批量向量化与维度校验。"""

from __future__ import annotations

import asyncio
from math import isfinite
from typing import Any

import httpx
from pydantic import BaseModel

from app.core.config import settings
from app.services.llm.client import (
    BaseHTTPClient,
    CallMetadata,
    LLMError,
    SleepFunction,
)


class EmbeddingOutcome(BaseModel):
    """一批文本的向量化结果。"""

    vectors: list[list[float]]
    metadata: CallMetadata
    request_count: int = 1


class ZhipuEmbeddingClient(BaseHTTPClient):
    """智谱 OpenAI 兼容 Embedding 接口客户端。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        dimensions: int | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        backoff_base_seconds: float | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: SleepFunction = asyncio.sleep,
    ) -> None:
        self.model = model or settings.zhipu_embedding_model
        self.dimensions = dimensions or settings.embedding_dim
        super().__init__(
            provider="zhipu",
            base_url=base_url or settings.zhipu_base_url,
            api_key=settings.zhipu_api_key if api_key is None else api_key,
            timeout_seconds=(
                settings.embedding_timeout_seconds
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

    async def embed_texts(self, texts: list[str], *, batch_size: int = 16) -> EmbeddingOutcome:
        """按批次调用 Embedding，返回与输入严格同序的向量。"""

        cleaned = [text.strip() for text in texts]
        if not cleaned:
            return EmbeddingOutcome(
                vectors=[],
                metadata=CallMetadata(provider=self.provider, model=self.model),
                request_count=0,
            )
        if any(not text for text in cleaned):
            raise ValueError("Embedding 输入不得包含空文本")
        if batch_size < 1:
            raise ValueError("batch_size 必须大于 0")

        vectors: list[list[float]] = []
        prompt_tokens = 0
        latency_ms = 0
        request_count = 0
        for start in range(0, len(cleaned), batch_size):
            batch = cleaned[start : start + batch_size]
            batch_vectors, batch_metadata = await self._embed_batch(batch)
            vectors.extend(batch_vectors)
            prompt_tokens += batch_metadata.prompt_tokens
            latency_ms += batch_metadata.latency_ms
            request_count += 1

        metadata = CallMetadata(
            provider=self.provider,
            model=self.model,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=0,
            fallback_used=False,
        )
        return EmbeddingOutcome(
            vectors=vectors,
            metadata=metadata,
            request_count=request_count,
        )

    async def embed_query(self, query: str) -> EmbeddingOutcome:
        """查询向量化。"""

        return await self.embed_texts([query], batch_size=1)

    async def _embed_batch(self, texts: list[str]) -> tuple[list[list[float]], CallMetadata]:
        payload = {
            "model": self.model,
            "input": texts,
            "dimensions": self.dimensions,
        }
        data, latency_ms = await self.post_json("embeddings", payload)
        raw_items = data.get("data")
        if not isinstance(raw_items, list) or len(raw_items) != len(texts):
            raise LLMError(
                "智谱 Embedding 返回数量与输入不一致",
                provider=self.provider,
            )

        indexed: dict[int, list[float]] = {}
        for item in raw_items:
            if not isinstance(item, dict):
                raise LLMError("智谱 Embedding 返回项格式错误", provider=self.provider)
            try:
                index = int(item["index"])
                raw_vector = item["embedding"]
            except (KeyError, TypeError, ValueError) as exc:
                raise LLMError(
                    "智谱 Embedding 返回项缺少 index 或 embedding",
                    provider=self.provider,
                ) from exc
            if index < 0 or index >= len(texts) or index in indexed:
                raise LLMError("智谱 Embedding 返回了非法序号", provider=self.provider)
            vector = _validate_vector(raw_vector, self.dimensions)
            indexed[index] = vector

        if len(indexed) != len(texts):
            raise LLMError("智谱 Embedding 返回向量不完整", provider=self.provider)

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        total_tokens = int(usage.get("total_tokens") or usage.get("prompt_tokens") or 0)
        metadata = CallMetadata(
            provider=self.provider,
            model=self.model,
            latency_ms=latency_ms,
            prompt_tokens=total_tokens,
            completion_tokens=0,
            fallback_used=False,
        )
        return [indexed[index] for index in range(len(texts))], metadata


def _validate_vector(raw: Any, expected_dim: int) -> list[float]:
    if not isinstance(raw, list) or len(raw) != expected_dim:
        raise LLMError(
            f"智谱 Embedding 维度不是预期的 {expected_dim}",
            provider="zhipu",
        )
    vector: list[float] = []
    for value in raw:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise LLMError("智谱 Embedding 包含非数值", provider="zhipu") from exc
        if not isfinite(number):
            raise LLMError("智谱 Embedding 包含非有限数值", provider="zhipu")
        vector.append(number)
    return vector
