"""DeepSeek Chat 封装：证据生成与列表式重排降级。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any, TypedDict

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

logger = logging.getLogger(__name__)

_REASONING_EFFORTS = frozenset({"none", "low", "medium", "high"})

ChatContent = str | list[dict[str, Any]]


class ChatMessage(TypedDict):
    """OpenAI 兼容消息；content 支持纯文本或多模态 content blocks。"""

    role: str
    content: ChatContent


VISION_SYSTEM_PROMPT = """你是浙江财经大学官方材料的图片转写助手。
请把图片中的中文内容完整、准确地转写为结构化纯文本，不得编造图片中不存在的信息。
要求：
1. 保留原文标题、日期、周次、节假日、考试周、寒暑假等关键信息；
2. 表格内容按“时间/事项/说明”逐行整理，不要遗漏行或合并不同事项；
3. 若图片模糊导致无法确认，明确写“图片不清晰，无法确认”，不要猜测；
4. 只输出转写结果，不要输出解释或 Markdown 代码块。"""


class ChatResult(BaseModel):
    """对话生成结果；finish_reason 用于识别 max_tokens 截断。"""

    content: str
    metadata: CallMetadata
    finish_reason: str | None = None


class ChatStreamChunk(BaseModel):
    """流式对话分片；最后一个分片携带汇总元数据。"""

    delta: str = ""
    finish_reason: str | None = None
    metadata: CallMetadata | None = None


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
        messages: list[ChatMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        response_format: dict[str, str] | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> ChatResult:
        """调用 DeepSeek Chat，返回正文与 Token/耗时信息。"""

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": (
                settings.deepseek_chat_max_tokens
                if max_tokens is None
                else max_tokens
            ),
            "stream": False,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if extra_payload is not None:
            payload.update(extra_payload)
        else:
            effort = _chat_reasoning_effort()
            if effort is not None:
                payload["reasoning_effort"] = effort
        try:
            data, latency_ms = await self.post_json("chat/completions", payload)
        except LLMError as exc:
            if "reasoning_effort" not in payload or exc.status_code not in {400, 422}:
                raise
            # 模型不支持思考档位时，去掉该字段后仅重试一次。
            logger.warning(
                "模型不支持 reasoning_effort=%s，改用默认思考模式重试",
                payload["reasoning_effort"],
            )
            payload.pop("reasoning_effort")
            data, latency_ms = await self.post_json("chat/completions", payload)
        none_retry_used = False
        while True:
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices:
                raise LLMError("DeepSeek 返回结果缺少 choices", provider=self.provider)

            choice = choices[0] if isinstance(choices[0], dict) else {}
            message = (
                choice.get("message") if isinstance(choice.get("message"), dict) else {}
            )
            content = message.get("content")
            finish_reason = choice.get("finish_reason")
            if isinstance(content, str) and content.strip():
                break

            reasoning_content = message.get("reasoning_content")
            has_reasoning = isinstance(reasoning_content, str) and bool(
                reasoning_content.strip()
            )
            if (
                not none_retry_used
                and payload.get("reasoning_effort") != "none"
                and (has_reasoning or finish_reason == "length")
            ):
                # 思考 Token 耗尽输出预算时正文为空，关闭思考后仅重试一次。
                logger.warning(
                    "DeepSeek 正文为空（finish_reason=%s，reasoning_content=%s），"
                    "改用 reasoning_effort=none 重试",
                    finish_reason or "unknown",
                    "有" if has_reasoning else "无",
                )
                payload["reasoning_effort"] = "none"
                none_retry_used = True
                data, latency_ms = await self.post_json("chat/completions", payload)
                continue

            usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
            raise LLMError(
                "DeepSeek 返回了空回答"
                f"（model={self.model}, finish_reason={finish_reason or 'unknown'}, "
                f"reasoning_content={'有' if has_reasoning else '无'}, "
                f"completion_tokens={int(usage.get('completion_tokens') or 0)}）",
                provider=self.provider,
            )

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        metadata = CallMetadata(
            provider=self.provider,
            model=self.model,
            latency_ms=latency_ms,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            fallback_used=False,
        )
        return ChatResult(
            content=content.strip(),
            metadata=metadata,
            finish_reason=str(finish_reason) if finish_reason else None,
        )

    async def extract_image_text(
        self,
        image_url_or_data_uri: str,
        *,
        title: str,
    ) -> str:
        """调用 DeepSeek Vision 将校历/纯图片通知转写为结构化中文文本。"""

        image = image_url_or_data_uri.strip()
        if not image:
            raise LLMError("图片地址为空，无法调用多模态解析", provider=self.provider)

        messages: list[ChatMessage] = [
            {"role": "system", "content": VISION_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"材料标题：{title}\n"
                            "请完整转写图片内容。若为校历，必须提取学期起止日期、"
                            "法定节假日、期中/期末考试周、寒暑假等关键日期。"
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            },
        ]
        max_tokens = max(4096, settings.deepseek_vision_max_tokens)
        effort = settings.deepseek_vision_reasoning_effort.strip().lower()
        # 显式传字典（即使为空），避免回退到问答生成使用的思考档位配置。
        extra_payload: dict[str, Any] = {}
        if effort in {"low", "medium", "high"}:
            # 图片转写优先低思考档位，避免思考 token 占满输出预算导致 content 为空。
            extra_payload["reasoning_effort"] = effort
        try:
            result = await self.chat(
                messages,
                temperature=0.0,
                max_tokens=max_tokens,
                extra_payload=extra_payload,
            )
        except LLMError as exc:
            if extra_payload and exc.status_code in {400, 422}:
                logger.warning(
                    "模型不支持 reasoning_effort=%s，改用默认思考模式重试图片转写",
                    effort,
                )
                result = await self.chat(
                    messages,
                    temperature=0.0,
                    max_tokens=max_tokens,
                    extra_payload={},
                )
            else:
                raise
        return result.content

    async def stream_chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> AsyncIterator[ChatStreamChunk]:
        """流式调用 DeepSeek；最后一个分片携带 Token 与耗时元数据。"""

        if not self.is_configured:
            raise LLMError("DeepSeek 未配置 API Key", provider=self.provider)

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": (
                settings.deepseek_chat_max_tokens
                if max_tokens is None
                else max_tokens
            ),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if extra_payload is not None:
            payload.update(extra_payload)
        else:
            effort = _chat_reasoning_effort()
            if effort is not None:
                payload["reasoning_effort"] = effort
        url = self._resolve_url("chat/completions")
        started = time.perf_counter()
        prompt_estimate = _estimate_text_tokens(
            "\n".join(_message_text(message.get("content", "")) for message in messages)
        )
        last_error: Exception | None = None
        attempt = 0
        reasoning_retry_used = False
        none_retry_used = False

        while attempt <= self.max_retries:
            emitted = False
            reasoning_seen = False
            content_parts: list[str] = []
            usage: dict[str, Any] = {}
            finish_reason: str | None = None
            try:
                async with self._client.stream(
                    "POST",
                    url,
                    json=payload,
                    headers=self._headers(),
                ) as response:
                    if (
                        response.status_code in {400, 422}
                        and "reasoning_effort" in payload
                        and not reasoning_retry_used
                        and not emitted
                    ):
                        # 模型不支持思考档位时，仅在尚未产出任何内容前去掉参数重试一次。
                        logger.warning(
                            "模型不支持 reasoning_effort=%s，流式请求去掉该参数重试",
                            payload["reasoning_effort"],
                        )
                        payload.pop("reasoning_effort")
                        reasoning_retry_used = True
                        continue
                    if response.status_code == 429 or response.status_code >= 500:
                        last_error = LLMError(
                            f"DeepSeek 流式接口暂时不可用：HTTP {response.status_code}",
                            provider=self.provider,
                            status_code=response.status_code,
                            retryable=True,
                        )
                        if attempt < self.max_retries:
                            await self._backoff(attempt)
                            attempt += 1
                            continue
                        raise last_error
                    if response.status_code >= 400:
                        raise LLMError(
                            f"DeepSeek 流式接口返回 HTTP {response.status_code}",
                            provider=self.provider,
                            status_code=response.status_code,
                            retryable=False,
                        )

                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw or raw == "[DONE]":
                            continue
                        try:
                            chunk = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(chunk, dict):
                            continue
                        chunk_usage = chunk.get("usage")
                        if isinstance(chunk_usage, dict):
                            usage = chunk_usage
                        choices = chunk.get("choices")
                        if not isinstance(choices, list) or not choices:
                            continue
                        choice = choices[0]
                        if not isinstance(choice, dict):
                            continue
                        if choice.get("finish_reason"):
                            finish_reason = str(choice["finish_reason"])
                        delta = choice.get("delta")
                        content = delta.get("content") if isinstance(delta, dict) else None
                        if isinstance(delta, dict):
                            reasoning = delta.get("reasoning_content")
                            if isinstance(reasoning, str) and reasoning:
                                reasoning_seen = True
                        if isinstance(content, str) and content:
                            emitted = True
                            content_parts.append(content)
                            yield ChatStreamChunk(delta=content)

                if (
                    not content_parts
                    and (reasoning_seen or finish_reason == "length")
                    and payload.get("reasoning_effort") != "none"
                    and not none_retry_used
                ):
                    # 思考 Token 耗尽输出预算时正文为空，关闭思考后仅重试一次。
                    logger.warning(
                        "DeepSeek 流式正文为空（finish_reason=%s，reasoning_content=%s），"
                        "改用 reasoning_effort=none 重试",
                        finish_reason or "unknown",
                        "有" if reasoning_seen else "无",
                    )
                    payload["reasoning_effort"] = "none"
                    none_retry_used = True
                    continue

                latency_ms = int((time.perf_counter() - started) * 1000)
                completion_estimate = _estimate_text_tokens("".join(content_parts))
                metadata = CallMetadata(
                    provider=self.provider,
                    model=self.model,
                    latency_ms=latency_ms,
                    prompt_tokens=int(usage.get("prompt_tokens") or prompt_estimate),
                    completion_tokens=int(
                        usage.get("completion_tokens") or completion_estimate
                    ),
                    fallback_used=False,
                )
                logger.info(
                    "外部模型流式调用完成 provider=%s latency_ms=%s retries=%s",
                    self.provider,
                    latency_ms,
                    attempt,
                )
                yield ChatStreamChunk(finish_reason=finish_reason, metadata=metadata)
                return
            except LLMError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if emitted or attempt >= self.max_retries:
                    raise LLMError(
                        "DeepSeek 流式响应中断或超时",
                        provider=self.provider,
                        retryable=True,
                    ) from exc
                await self._backoff(attempt)
                attempt += 1
            except Exception:
                raise

        raise LLMError(
            f"DeepSeek 流式调用失败：{last_error}",
            provider=self.provider,
            retryable=True,
        )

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
        result = await self.chat(
            messages,
            temperature=0.0,
            max_tokens=900,
            response_format={"type": "json_object"},
        )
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


def _chat_reasoning_effort() -> str | None:
    """读取问答思考档位；空串或非法值不注入，保持服务端默认。"""

    effort = settings.deepseek_chat_reasoning_effort.strip().lower()
    return effort if effort in _REASONING_EFFORTS else None


def _message_text(content: ChatContent) -> str:
    """从纯文本或多模态 content blocks 中提取可估算的文字。"""

    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts)


def _estimate_text_tokens(text: str) -> int:
    han_count = len(re.findall(r"[一-鿿]", text))
    word_count = len(re.findall(r"[A-Za-z0-9]+", text))
    punctuation_count = len(re.findall(r"[^一-鿿A-Za-z0-9\s]", text))
    return max(1, han_count + int(word_count * 1.4) + int(punctuation_count * 0.25))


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
