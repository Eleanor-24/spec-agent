"""LLM 与 Embedding 客户端（OpenAI 兼容协议）。

一个客户端对象、两套端点：
  - 对话模型（DeepSeek）：https://api.deepseek.com
  - 向量模型（硅基流动 bge-m3）：https://api.siliconflow.cn/v1

四个刻意的设计：
  1. 只对网络/5xx 重试，4xx 立刻失败（鉴权错、参数错重试一万次也没用）；
  2. 向量维度第一次调用就校验，维度不符直接报错，别等到入库写失败；
  3. 所有调用的 token 用量都返回给上层，由上层记 usage_log —— 成本可核算；
  4. 支持 Function Calling：把模型的 tool_calls 原样结构化返回，由上层决定执行什么。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import Settings
from app.obs import metrics
from app.obs.usage import record_usage, token_cost

logger = logging.getLogger(__name__)

RETRY_TIMES = 2
RETRY_BACKOFF_S = 1.5


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._chat = AsyncOpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout_s,
            max_retries=0,          # 重试由本类统一控制，避免与 SDK 叠加
        )
        self._embed = AsyncOpenAI(
            api_key=settings.embed_api_key,
            base_url=settings.embed_base_url,
            timeout=60.0,
            max_retries=0,
        )
        self._dim_checked = False

    # ------------------------------------------------------------------
    async def chat(
        self,
        messages: list[dict],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        tools: list[dict] | None = None,
        stage: str = "chat",
        trace_id: str = "",
    ) -> ChatResult:
        kwargs: dict = {
            "model": self.settings.llm_model,
            "messages": messages,
            "max_tokens": self.settings.llm_max_tokens,
            "temperature": (
                self.settings.llm_temperature if temperature is None else temperature
            ),
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
            kwargs["parallel_tool_calls"] = False

        last_error: Exception | None = None
        started = time.perf_counter()
        for attempt in range(RETRY_TIMES + 1):
            try:
                resp = await self._chat.chat.completions.create(**kwargs)
            except Exception as exc:  # noqa: BLE001
                status = getattr(exc, "status_code", None)
                metrics.LLM_ERRORS.labels(stage=stage, kind="http").inc()
                if isinstance(status, int) and 400 <= status < 500 and status != 429:
                    raise RuntimeError(f"LLM 调用失败（客户端错误，不重试）: {exc}") from exc
                last_error = exc
                logger.warning("LLM 调用失败 第%d次: %s", attempt + 1, exc)
                if attempt < RETRY_TIMES:
                    await asyncio.sleep(RETRY_BACKOFF_S * (attempt + 1))
                    continue
                raise RuntimeError(f"LLM 调用失败: {last_error}") from last_error

            result = self._parse(resp)
            await self._record(
                stage, trace_id, result.prompt_tokens, result.completion_tokens,
                time.perf_counter() - started,
            )
            return result
        raise RuntimeError("LLM 调用失败：重试循环异常结束")

    async def _record(self, stage: str, trace_id: str, prompt_tokens: int,
                      completion_tokens: int, latency_s: float) -> None:
        """指标 + 落库。指标给看板，落库给排查。"""
        model = self.settings.llm_model
        metrics.LLM_TOKENS.labels(model=model, stage=stage, kind="prompt").inc(prompt_tokens)
        metrics.LLM_TOKENS.labels(model=model, stage=stage,
                                  kind="completion").inc(completion_tokens)
        metrics.LLM_LATENCY.labels(stage=stage).observe(latency_s)
        metrics.LLM_COST.labels(stage=stage).inc(
            token_cost(self.settings, prompt_tokens, completion_tokens)
        )
        await record_usage(
            self.settings, trace_id or "-", stage, model,
            prompt_tokens, completion_tokens, int(latency_s * 1000),
        )

    @staticmethod
    def _parse(resp) -> ChatResult:
        message = resp.choices[0].message
        usage = getattr(resp, "usage", None)

        tool_calls: list[ToolCall] = []
        for tc in (getattr(message, "tool_calls", None) or []):
            raw = tc.function.arguments or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                # 参数不是合法 JSON 时不抛异常，交给 Schema 校验去报"参数非法"
                args = {"__raw__": raw}
            if not isinstance(args, dict):
                args = {"__raw__": raw}
            tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))

        return ChatResult(
            content=message.content or "",
            tool_calls=tool_calls,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )

    async def stream(self, messages: list[dict], *, stage: str = "answer",
                     trace_id: str = "") -> AsyncIterator[str]:
        started = time.perf_counter()
        stream = await self._chat.chat.completions.create(
            model=self.settings.llm_model,
            messages=messages,
            max_tokens=self.settings.llm_max_tokens,
            temperature=self.settings.llm_temperature,
            stream=True,
            # 让服务端在最后一个 chunk 带上 usage —— 否则流式调用的 token 无法记账
            stream_options={"include_usage": True},
        )
        usage = None
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if chunk.choices and chunk.choices[0].delta:
                text = chunk.choices[0].delta.content
                if text:
                    yield text

        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        await self._record(stage, trace_id, prompt_tokens, completion_tokens,
                           time.perf_counter() - started)

    # ------------------------------------------------------------------
    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        batch = self.settings.embed_batch
        for start in range(0, len(texts), batch):
            piece = texts[start : start + batch]
            resp = await self._embed.embeddings.create(
                model=self.settings.embed_model,
                input=piece,
                encoding_format="float",
            )
            for item in resp.data:
                vec = list(item.embedding)
                if not self._dim_checked:
                    if len(vec) != self.settings.embed_dim:
                        raise RuntimeError(
                            f"向量维度不匹配：模型返回 {len(vec)} 维，"
                            f"配置 EMBED_DIM={self.settings.embed_dim}。"
                            "请改配置或重建 chunks.embed 列（见 docs/02-知识层.md）"
                        )
                    self._dim_checked = True
                vectors.append(vec)
        return vectors

    async def close(self) -> None:
        await self._chat.close()
        await self._embed.close()
