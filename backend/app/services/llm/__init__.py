"""外部模型统一封装入口。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from app.services.llm.client import (
    BaseHTTPClient,
    CallMetadata,
    LLMError,
    RerankItem,
    RerankOutcome,
)
from app.services.llm.deepseek import ChatResult, ChatStreamChunk, DeepSeekClient
from app.services.llm.reranker import RerankerClient
from app.services.llm.zhipu import EmbeddingOutcome, ZhipuEmbeddingClient


@dataclass(slots=True)
class LLMClients:
    """进程级共享的外部模型客户端。"""

    deepseek: DeepSeekClient
    embedding: ZhipuEmbeddingClient
    reranker: RerankerClient

    async def aclose(self) -> None:
        await asyncio.gather(
            self.deepseek.aclose(),
            self.embedding.aclose(),
            self.reranker.aclose(),
            return_exceptions=True,
        )


def build_llm_clients() -> LLMClients:
    """按当前配置构建三个外部模型客户端。"""

    return LLMClients(
        deepseek=DeepSeekClient(),
        embedding=ZhipuEmbeddingClient(),
        reranker=RerankerClient(),
    )


__all__ = [
    "BaseHTTPClient",
    "CallMetadata",
    "ChatResult",
    "ChatStreamChunk",
    "DeepSeekClient",
    "EmbeddingOutcome",
    "LLMClients",
    "LLMError",
    "RerankItem",
    "RerankOutcome",
    "RerankerClient",
    "ZhipuEmbeddingClient",
    "build_llm_clients",
]
