"""外部模型统一 HTTP 客户端与观测元数据。"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

SleepFunction = Callable[[float], Awaitable[None]]


class CallMetadata(BaseModel):
    """一次外部模型调用的结构化观测信息。"""

    provider: str
    model: str
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    fallback_used: bool = False


class RerankItem(BaseModel):
    """重排结果中的单个候选分数。"""

    index: int = Field(ge=0)
    score: float


class RerankOutcome(BaseModel):
    """统一的重排结果，兼容 BGE 与 DeepSeek 降级。"""

    items: list[RerankItem]
    metadata: CallMetadata
    fallback_used: bool = False


class LLMError(RuntimeError):
    """外部模型调用失败。业务层据此执行降级，不向用户暴露原始响应。"""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable


class BaseHTTPClient:
    """带超时、指数退避与统一错误类型的异步 JSON 客户端。"""

    def __init__(
        self,
        *,
        provider: str,
        base_url: str,
        api_key: str,
        timeout_seconds: float,
        max_retries: int,
        backoff_base_seconds: float,
        client: httpx.AsyncClient | None = None,
        sleep: SleepFunction = asyncio.sleep,
    ) -> None:
        self.provider = provider
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            headers=self._headers(),
        )

    @property
    def is_configured(self) -> bool:
        """未配置 API Key 时调用方应直接进入降级路径。"""

        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _resolve_url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        normalized_path = path.lstrip("/")
        if self.base_url.endswith(f"/{normalized_path}"):
            return self.base_url
        return f"{self.base_url}/{normalized_path}"

    async def post_json(self, path: str, payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        """发送 JSON 请求；返回响应体与总耗时毫秒数。"""

        if not self.is_configured:
            raise LLMError(
                f"{self.provider} 未配置 API Key",
                provider=self.provider,
                retryable=False,
            )

        url = self._resolve_url(path)
        started = time.perf_counter()
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                response = await self._client.post(url, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    await self._backoff(attempt)
                    continue
                latency_ms = int((time.perf_counter() - started) * 1000)
                raise LLMError(
                    f"{self.provider} 请求超时或网络异常（{latency_ms}ms）",
                    provider=self.provider,
                    retryable=True,
                ) from exc

            if response.status_code == 429 or response.status_code >= 500:
                last_error = LLMError(
                    f"{self.provider} 接口暂时不可用：HTTP {response.status_code}",
                    provider=self.provider,
                    status_code=response.status_code,
                    retryable=True,
                )
                if attempt < self.max_retries:
                    retry_after = (
                        _parse_retry_after(response.headers.get("Retry-After"))
                        if response.status_code == 429
                        else None
                    )
                    await self._backoff(attempt, retry_after=retry_after)
                    continue
                raise last_error

            if response.status_code >= 400:
                # 鉴权、参数等 4xx 错误重试无意义，直接交给调用方降级。
                raise LLMError(
                    f"{self.provider} 接口返回 HTTP {response.status_code}",
                    provider=self.provider,
                    status_code=response.status_code,
                    retryable=False,
                )

            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError(
                    f"{self.provider} 返回了无法解析的 JSON",
                    provider=self.provider,
                    retryable=False,
                ) from exc

            if not isinstance(data, dict):
                raise LLMError(
                    f"{self.provider} 返回结构不是 JSON 对象",
                    provider=self.provider,
                    retryable=False,
                )

            latency_ms = int((time.perf_counter() - started) * 1000)
            logger.info(
                "外部模型调用完成 provider=%s model_path=%s latency_ms=%s retries=%s",
                self.provider,
                path,
                latency_ms,
                attempt,
            )
            return data, latency_ms

        raise LLMError(
            f"{self.provider} 调用失败：{last_error}",
            provider=self.provider,
            retryable=True,
        )

    async def _backoff(
        self,
        attempt: int,
        *,
        retry_after: float | None = None,
    ) -> None:
        if retry_after is not None:
            delay = max(0.0, retry_after)
        else:
            delay = self.backoff_base_seconds * (2**attempt)
            # 指数退避加入随机抖动，避免多实例同时重试形成尖峰。
            if delay > 0:
                delay += random.uniform(0, self.backoff_base_seconds)
        if delay > 0:
            await self._sleep(delay)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
