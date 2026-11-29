"""OpenAI / Anthropic 兼容协议的极简客户端。

为什么自己写而不是引入 SDK
--------------------------
* 只需要 ``chat/completions`` 与 ``messages`` 两个端点，SDK 会带来额外的传递依赖与版本面；
* 这里必须精确控制"哪些字段可以出现在日志/响应里"，自研只有一个出口；
* 下载引擎与 AI 完全解耦——本模块**不被** scheduler / transfer 引用。

支持的协议
----------
* ``openai-compatible``：OpenAI、DeepSeek、GLM、Moonshot、vLLM、Ollama 等；
* ``anthropic-compatible``：Anthropic Messages API（含兼容网关）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

import httpx

from researchdatahub.studio.errors import AIProviderError, AIServiceUnavailableError
from researchdatahub.studio.models import AIProviderConfig, ProviderProtocol

__all__ = [
    "ChatMessage",
    "HttpLLMClient",
    "LLMClient",
    "LLMResponse",
    "ToolCall",
    "ToolSpec",
    "ToolStreamEvent",
    "ToolTurn",
    "build_client",
    "classify_error",
]

_ANTHROPIC_VERSION: Final[str] = "2023-06-01"


@dataclass(frozen=True)
class ChatMessage:
    """一条对话消息。``role`` 仅支持 system/user/assistant。"""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class LLMResponse:
    """模型返回。``raw_hash`` 是原文摘要，便于审计而不必保存全文。"""

    text: str
    model: str
    latency_ms: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    raw_hash: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        *,
        text: str,
        model: str,
        latency_ms: float,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        finish_reason: str | None = None,
    ) -> LLMResponse:
        """带原文摘要构造。"""
        return cls(
            text=text,
            model=model,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            finish_reason=finish_reason,
            raw_hash="sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24],
        )


class LLMClient(Protocol):
    """一次补全调用；实现必须线程安全且不缓存密钥到磁盘。"""

    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: Literal["text", "json"] = "text",
    ) -> LLMResponse:
        """发送对话并返回结构化结果。"""
        ...

    def list_models(self) -> tuple[str, ...]:
        """查询模型列表；服务不支持时抛 :class:`AIProviderError`。"""
        ...


@dataclass(frozen=True)
class ToolSpec:
    """暴露给模型的一个本地工具（JSON Schema 参数）。"""

    name: str
    description: str
    parameters: Mapping[str, object]


@dataclass(frozen=True)
class ToolCall:
    """模型请求执行的一次工具调用。"""

    call_id: str
    name: str
    arguments: Mapping[str, object]


@dataclass(frozen=True)
class ToolTurn:
    """带工具的一轮模型输出：文本 + 零个或多个工具调用。"""

    text: str
    tool_calls: tuple[ToolCall, ...]
    model: str
    latency_ms: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw_hash: str | None = None

    @classmethod
    def build(
        cls,
        *,
        text: str,
        tool_calls: tuple[ToolCall, ...],
        model: str,
        latency_ms: float,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
    ) -> ToolTurn:
        """带原文摘要构造。"""
        raw = text + json.dumps(
            [{"name": call.name, "arguments": dict(call.arguments)} for call in tool_calls],
            ensure_ascii=False,
            sort_keys=True,
        )
        return cls(
            text=text,
            tool_calls=tool_calls,
            model=model,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            raw_hash="sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24],
        )


class ToolCallingClient(Protocol):
    """支持工具调用的客户端；不实现它的假客户端会自动退化为纯文本模式。"""

    def complete_with_tools(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None = None,
    ) -> ToolTurn:
        """发送带工具的对话。"""
        ...


@dataclass(frozen=True)
class ToolStreamEvent:
    """流式事件：``delta`` 携带正文增量，``thinking`` 携带推理增量，
    ``done`` 携带完整的一轮结果。
    """

    kind: Literal["delta", "thinking", "done"]
    text: str = ""
    turn: ToolTurn | None = None


def classify_error(status_code: int) -> tuple[str, bool]:
    """把 HTTP 状态映射为 ``(错误码, 是否可重试)``。"""
    if status_code in (401, 403):
        return "ai.unauthorized", False
    if status_code == 404:
        return "ai.endpoint_not_found", False
    if status_code == 429:
        return "ai.rate_limited", True
    if 500 <= status_code < 600:
        return "ai.server_error", True
    if 400 <= status_code < 500:
        return "ai.bad_request", False
    return "ai.unexpected_status", False


class HttpLLMClient:
    """基于 httpx 的同步客户端。"""

    def __init__(
        self,
        config: AIProviderConfig,
        api_key: str | None,
        *,
        http: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._api_key = api_key
        self._owns_client = http is None
        self._http = http or httpx.Client(
            timeout=httpx.Timeout(config.timeout_seconds),
            follow_redirects=False,
        )

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        """调试表示：只含 provider id 与协议，绝不含密钥。"""
        return (
            f"HttpLLMClient(provider_id={self._config.provider_id!r}, "
            f"protocol={self._config.protocol.value!r})"
        )

    def close(self) -> None:
        """关闭自建连接池（注入的 client 由调用方负责）。"""
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> HttpLLMClient:
        """进入上下文。"""
        return self

    def __exit__(self, *exc_info: object) -> None:
        """退出上下文并关闭自建连接池。"""
        self.close()

    # -- 补全 ------------------------------------------------------------ #
    def complete(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: Literal["text", "json"] = "text",
    ) -> LLMResponse:
        """调用补全端点。错误分类后抛出可读异常，绝不回显请求头。"""
        if not messages:
            raise AIProviderError("messages must not be empty")
        resolved_model = model or self._config.default_model
        effective_temperature = temperature
        if not self._config.supports_temperature:
            effective_temperature = None
        effective_max = max_tokens or self._config.max_output_tokens

        if self._config.protocol is ProviderProtocol.OPENAI_COMPATIBLE:
            return self._openai(
                messages,
                model=resolved_model,
                temperature=effective_temperature,
                max_tokens=effective_max,
                response_format=response_format,
            )
        return self._anthropic(
            messages,
            model=resolved_model,
            temperature=effective_temperature,
            max_tokens=effective_max,
        )

    def _openai(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        temperature: float | None,
        max_tokens: int | None,
        response_format: Literal["text", "json"],
    ) -> LLMResponse:
        payload: dict[str, object] = {
            "model": model,
            "messages": [
                {"role": message.role, "content": message.content} for message in messages
            ],
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format == "json":
            payload["response_format"] = {"type": "json_object"}

        started = time.monotonic()
        try:
            response = self._http.post(
                f"{self._config.base_url}/chat/completions",
                headers=self._headers(anthropic=False),
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise AIServiceUnavailableError(
                "AI request timed out", detail={"provider_id": self._config.provider_id}
            ) from exc
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "AI service unreachable",
                detail={"provider_id": self._config.provider_id, "reason": type(exc).__name__},
            ) from exc
        latency_ms = (time.monotonic() - started) * 1000.0
        self._raise_for_status(response)
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise AIProviderError(
                "AI response is not JSON", detail={"provider_id": self._config.provider_id}
            ) from exc
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise AIProviderError(
                "AI response has no choices", detail={"provider_id": self._config.provider_id}
            )
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str):
            raise AIProviderError(
                "AI response content is missing",
                detail={"provider_id": self._config.provider_id},
            )
        usage_raw = body.get("usage")
        usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        return LLMResponse.build(
            text=text,
            model=str(body.get("model") or model),
            latency_ms=latency_ms,
            prompt_tokens=_as_int(usage.get("prompt_tokens")),
            completion_tokens=_as_int(usage.get("completion_tokens")),
            finish_reason=str(choices[0].get("finish_reason") or "") or None,
        )

    def _anthropic(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        temperature: float | None,
        max_tokens: int | None,
    ) -> LLMResponse:
        system_parts = [m.content for m in messages if m.role == "system"]
        conversational = [
            {"role": m.role, "content": m.content} for m in messages if m.role != "system"
        ]
        if not conversational:
            raise AIProviderError("anthropic protocol requires at least one user message")
        payload: dict[str, object] = {
            "model": model,
            "max_tokens": max_tokens or 4096,
            "messages": conversational,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if temperature is not None:
            payload["temperature"] = temperature

        started = time.monotonic()
        try:
            response = self._http.post(
                f"{self._config.base_url}/v1/messages",
                headers=self._headers(anthropic=True),
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise AIServiceUnavailableError(
                "AI request timed out", detail={"provider_id": self._config.provider_id}
            ) from exc
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "AI service unreachable",
                detail={"provider_id": self._config.provider_id, "reason": type(exc).__name__},
            ) from exc
        latency_ms = (time.monotonic() - started) * 1000.0
        self._raise_for_status(response)
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise AIProviderError(
                "AI response is not JSON", detail={"provider_id": self._config.provider_id}
            ) from exc
        blocks = body.get("content") if isinstance(body, dict) else None
        if not isinstance(blocks, list):
            raise AIProviderError(
                "AI response has no content blocks",
                detail={"provider_id": self._config.provider_id},
            )
        text = "".join(
            block.get("text", "")
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if not text:
            raise AIProviderError(
                "AI response text is empty", detail={"provider_id": self._config.provider_id}
            )
        usage_raw = body.get("usage")
        usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        return LLMResponse.build(
            text=text,
            model=str(body.get("model") or model),
            latency_ms=latency_ms,
            prompt_tokens=_as_int(usage.get("input_tokens")),
            completion_tokens=_as_int(usage.get("output_tokens")),
            finish_reason=str(body.get("stop_reason") or "") or None,
        )

    # -- 模型清单 -------------------------------------------------------- #
    def list_models(self) -> tuple[str, ...]:
        """查 ``GET /models``。

        Anthropic 的模型列表端点是 ``/v1/models``（base_url 本身不带 ``/v1``），
        OpenAI 兼容服务是 ``<base_url>/models``。两边返回体都是 ``{"data": [...]}``。
        """
        anthropic = self._config.protocol is ProviderProtocol.ANTHROPIC_COMPATIBLE
        url = (
            f"{self._config.base_url}/v1/models"
            if anthropic
            else f"{self._config.base_url}/models"
        )
        try:
            response = self._http.get(url, headers=self._headers(anthropic=anthropic))
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "cannot list models", detail={"provider_id": self._config.provider_id}
            ) from exc
        self._raise_for_status(response)
        try:
            body = response.json()
        except json.JSONDecodeError as exc:
            raise AIProviderError("model list is not JSON") from exc
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise AIProviderError("model list payload has no 'data' array")
        names = sorted(
            str(item.get("id"))
            for item in data
            if isinstance(item, dict) and item.get("id")
        )
        return tuple(names)

    # -- 工具调用 -------------------------------------------------------- #
    def complete_with_tools(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None = None,
    ) -> ToolTurn:
        """带工具的一轮补全；两种协议各自翻译，语义一致。

        工具调用只是**模型请求**：真正执行由调用方（:mod:`researchdatahub.api.toolbox`）
        完成，模型不能直接访问数据库或执行命令。
        """
        if not tools:
            raise AIProviderError("complete_with_tools requires at least one tool")
        if self._config.protocol is ProviderProtocol.ANTHROPIC_COMPATIBLE:
            return self._anthropic_tool_turn(messages, tools, model=model)
        return self._openai_tool_turn(messages, tools, model=model)

    def _openai_tool_turn(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None,
    ) -> ToolTurn:
        payload: dict[str, object] = {
            "model": model or self._config.default_model,
            "messages": [_neutral_to_openai(item) for item in messages],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": dict(tool.parameters),
                    },
                }
                for tool in tools
            ],
            "tool_choice": "auto",
        }
        if self._config.max_output_tokens:
            payload["max_tokens"] = self._config.max_output_tokens
        if self._config.temperature is not None and self._config.supports_temperature:
            payload["temperature"] = self._config.temperature

        started = time.monotonic()
        try:
            response = self._http.post(
                f"{self._config.base_url}/chat/completions",
                headers=self._headers(anthropic=False),
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise AIServiceUnavailableError(
                "AI request timed out", detail={"provider_id": self._config.provider_id}
            ) from exc
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "AI service unreachable",
                detail={"provider_id": self._config.provider_id, "reason": type(exc).__name__},
            ) from exc
        latency_ms = (time.monotonic() - started) * 1000.0
        self._raise_for_status(response)
        body = _json_body(response, self._config.provider_id)
        choices = body.get("choices")
        message = (
            choices[0].get("message")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else None
        )
        if not isinstance(message, dict):
            raise AIProviderError(
                "AI response has no message", detail={"provider_id": self._config.provider_id}
            )
        text = str(message.get("content") or "")
        calls = tuple(
            _parse_openai_tool_call(item, index)
            for index, item in enumerate(message.get("tool_calls") or [])
        )
        if not text and not calls:
            raise AIProviderError("AI response has no text and no tool calls")
        usage_raw = body.get("usage")
        usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        return ToolTurn.build(
            text=text,
            tool_calls=tuple(call for call in calls if call is not None),
            model=str(body.get("model") or model or self._config.default_model),
            latency_ms=latency_ms,
            prompt_tokens=_as_int(usage.get("prompt_tokens")),
            completion_tokens=_as_int(usage.get("completion_tokens")),
        )

    def _anthropic_tool_turn(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None,
    ) -> ToolTurn:
        system_parts = [
            str(item.get("content") or "")
            for item in messages
            if item.get("role") == "system"
        ]
        payload: dict[str, object] = {
            "model": model or self._config.default_model,
            "max_tokens": self._config.max_output_tokens or 4096,
            "messages": _neutral_to_anthropic(messages),
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": dict(tool.parameters),
                }
                for tool in tools
            ],
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if self._config.temperature is not None and self._config.supports_temperature:
            payload["temperature"] = self._config.temperature

        started = time.monotonic()
        try:
            response = self._http.post(
                f"{self._config.base_url}/v1/messages",
                headers=self._headers(anthropic=True),
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise AIServiceUnavailableError(
                "AI request timed out", detail={"provider_id": self._config.provider_id}
            ) from exc
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "AI service unreachable",
                detail={"provider_id": self._config.provider_id, "reason": type(exc).__name__},
            ) from exc
        latency_ms = (time.monotonic() - started) * 1000.0
        self._raise_for_status(response)
        body = _json_body(response, self._config.provider_id)
        raw_blocks = body.get("content")
        if not isinstance(raw_blocks, list):
            raise AIProviderError(
                "AI response has no content blocks",
                detail={"provider_id": self._config.provider_id},
            )
        blocks: list[dict[str, Any]] = [
            block for block in raw_blocks if isinstance(block, dict)
        ]
        text = "".join(
            str(block.get("text") or "") for block in blocks if block.get("type") == "text"
        )
        calls = tuple(
            ToolCall(
                call_id=str(block.get("id")),
                name=str(block.get("name")),
                arguments=_mapping(block.get("input")),
            )
            for block in blocks
            if block.get("type") == "tool_use"
        )
        if not text and not calls:
            raise AIProviderError("AI response has no text and no tool calls")
        usage_raw = body.get("usage")
        usage: dict[str, Any] = usage_raw if isinstance(usage_raw, dict) else {}
        return ToolTurn.build(
            text=text,
            tool_calls=calls,
            model=str(body.get("model") or model or self._config.default_model),
            latency_ms=latency_ms,
            prompt_tokens=_as_int(usage.get("input_tokens")),
            completion_tokens=_as_int(usage.get("output_tokens")),
        )

    # -- 流式工具调用 ---------------------------------------------------- #
    def stream_with_tools(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None = None,
    ) -> Iterator[ToolStreamEvent]:
        """流式版本：边收边吐 ``delta`` / ``thinking``，结束时吐一个 ``done``。

        两种协议都按 SSE 解析；工具调用参数是**增量 JSON 片段**，到 ``done`` 时才解析。
        ``tools`` 为空表示纯文本流（用于不支持工具调用的模型）。
        """
        if self._config.protocol is ProviderProtocol.ANTHROPIC_COMPATIBLE:
            yield from self._anthropic_stream(messages, tools, model=model)
        else:
            yield from self._openai_stream(messages, tools, model=model)

    def _openai_stream(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None,
    ) -> Iterator[ToolStreamEvent]:
        payload: dict[str, object] = {
            "model": model or self._config.default_model,
            "messages": [_neutral_to_openai(item) for item in messages],
            "stream": True,
        }
        if tools:
            payload["tools"] = _openai_tools(tools)
            payload["tool_choice"] = "auto"
        if self._config.max_output_tokens:
            payload["max_tokens"] = self._config.max_output_tokens
        if self._config.temperature is not None and self._config.supports_temperature:
            payload["temperature"] = self._config.temperature
        started = time.monotonic()
        text_parts: list[str] = []
        slots: dict[int, dict[str, str]] = {}
        with self._stream_post(
            f"{self._config.base_url}/chat/completions",
            headers=self._headers(anthropic=False),
            payload=payload,
        ) as lines:
            for raw in lines:
                data = _sse_data(raw)
                if data is None:
                    continue
                if data == "[DONE]":
                    break
                chunk = _json_chunk(data, self._config.provider_id)
                for choice in chunk.get("choices") or []:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        text_parts.append(content)
                        yield ToolStreamEvent("delta", text=content)
                    # DeepSeek / vLLM / OpenRouter 等把推理过程放在
                    # ``reasoning_content`` 或 ``reasoning``；它不进正文，只用于展示。
                    reasoning = delta.get("reasoning_content", delta.get("reasoning"))
                    if isinstance(reasoning, str) and reasoning:
                        yield ToolStreamEvent("thinking", text=reasoning)
                    for call in delta.get("tool_calls") or []:
                        if not isinstance(call, dict):
                            continue
                        index = int(call.get("index") or 0)
                        slot = slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        if call.get("id"):
                            slot["id"] = str(call["id"])
                        function = call.get("function")
                        if isinstance(function, dict):
                            if function.get("name"):
                                slot["name"] = str(function["name"])
                            if function.get("arguments"):
                                slot["arguments"] += str(function["arguments"])
        latency_ms = (time.monotonic() - started) * 1000.0
        calls = tuple(_tool_call_from_slot(index, slot) for index, slot in sorted(slots.items()))
        yield ToolStreamEvent(
            "done",
            turn=ToolTurn.build(
                text="".join(text_parts),
                tool_calls=calls,
                model=model or self._config.default_model,
                latency_ms=latency_ms,
            ),
        )

    def _anthropic_stream(
        self,
        messages: Sequence[Mapping[str, object]],
        tools: Sequence[ToolSpec],
        *,
        model: str | None,
    ) -> Iterator[ToolStreamEvent]:
        system_parts = [
            str(item.get("content") or "")
            for item in messages
            if item.get("role") == "system"
        ]
        payload: dict[str, object] = {
            "model": model or self._config.default_model,
            "max_tokens": self._config.max_output_tokens or 4096,
            "messages": _neutral_to_anthropic(messages),
            "stream": True,
        }
        if tools:
            payload["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": dict(tool.parameters),
                }
                for tool in tools
            ]
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if self._config.temperature is not None and self._config.supports_temperature:
            payload["temperature"] = self._config.temperature
        started = time.monotonic()
        text_parts: list[str] = []
        slots: dict[int, dict[str, str]] = {}
        with self._stream_post(
            f"{self._config.base_url}/v1/messages",
            headers=self._headers(anthropic=True),
            payload=payload,
        ) as lines:
            for raw in lines:
                data = _sse_data(raw)
                if data is None:
                    continue
                event = _json_chunk(data, self._config.provider_id)
                kind = event.get("type")
                if kind == "content_block_start":
                    block = event.get("content_block")
                    index = int(event.get("index") or 0)
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        slots[index] = {
                            "id": str(block.get("id") or ""),
                            "name": str(block.get("name") or ""),
                            "arguments": "",
                        }
                elif kind == "content_block_delta":
                    delta = event.get("delta")
                    index = int(event.get("index") or 0)
                    if not isinstance(delta, dict):
                        continue
                    if delta.get("type") == "text_delta":
                        text = str(delta.get("text") or "")
                        if text:
                            text_parts.append(text)
                            yield ToolStreamEvent("delta", text=text)
                    elif delta.get("type") == "thinking_delta":
                        thinking = str(delta.get("thinking") or "")
                        if thinking:
                            yield ToolStreamEvent("thinking", text=thinking)
                    elif delta.get("type") == "input_json_delta":
                        slot = slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        slot["arguments"] += str(delta.get("partial_json") or "")
                elif kind == "message_stop":
                    break
        latency_ms = (time.monotonic() - started) * 1000.0
        calls = tuple(_tool_call_from_slot(index, slot) for index, slot in sorted(slots.items()))
        yield ToolStreamEvent(
            "done",
            turn=ToolTurn.build(
                text="".join(text_parts),
                tool_calls=calls,
                model=model or self._config.default_model,
                latency_ms=latency_ms,
            ),
        )

    @contextlib.contextmanager
    def _stream_post(
        self, url: str, *, headers: Mapping[str, str], payload: Mapping[str, object]
    ) -> Iterator[Iterator[str]]:
        """打开 SSE 流；HTTP 错误在进入前统一映射为结构化异常。"""
        try:
            with self._http.stream(
                "POST", url, headers=dict(headers), json=dict(payload)
            ) as response:
                self._raise_for_status(response)
                yield response.iter_lines()
        except httpx.TimeoutException as exc:
            raise AIServiceUnavailableError(
                "AI stream timed out", detail={"provider_id": self._config.provider_id}
            ) from exc
        except httpx.HTTPError as exc:
            raise AIServiceUnavailableError(
                "AI service unreachable",
                detail={"provider_id": self._config.provider_id, "reason": type(exc).__name__},
            ) from exc

    # -- 内部 ------------------------------------------------------------ #
    def _headers(self, *, anthropic: bool) -> dict[str, str]:
        headers = {"content-type": "application/json", "accept": "application/json"}
        if self._api_key:
            if anthropic:
                headers["x-api-key"] = self._api_key
                headers["anthropic-version"] = _ANTHROPIC_VERSION
            else:
                headers["authorization"] = f"Bearer {self._api_key}"
        return headers

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.is_success:
            return
        code, retryable = classify_error(response.status_code)
        hint = _extract_error_message(response)
        raise AIProviderError(
            f"AI request failed with HTTP {response.status_code}",
            detail={
                "provider_id": self._config.provider_id,
                "code": code,
                "retryable": retryable,
                "hint": hint,
            },
        )


def _neutral_to_openai(message: Mapping[str, object]) -> dict[str, object]:
    """把中立消息翻译成 OpenAI ``chat/completions`` 的形状。"""
    role = message.get("role")
    if role == "tool":
        return {
            "role": "tool",
            "tool_call_id": str(message.get("tool_call_id") or ""),
            "content": str(message.get("content") or ""),
        }
    if role == "assistant":
        payload: dict[str, object] = {
            "role": "assistant",
            "content": str(message.get("content") or ""),
        }
        raw_tool_calls = message.get("tool_calls")
        raw_calls = raw_tool_calls if isinstance(raw_tool_calls, list) else []
        calls = [
            {
                "id": str(call.get("id")),
                "type": "function",
                "function": {
                    "name": str(call.get("name")),
                    "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                },
            }
            for call in raw_calls
            if isinstance(call, dict)
        ]
        if calls:
            payload["tool_calls"] = calls
        return payload
    return {"role": role, "content": str(message.get("content") or "")}


def _neutral_to_anthropic(messages: Sequence[Mapping[str, object]]) -> list[dict[str, Any]]:
    """把中立消息翻译成 Anthropic ``messages`` 形状（相邻 tool_result 合并）。"""
    result: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            continue
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": str(message.get("tool_call_id") or ""),
                "content": str(message.get("content") or ""),
            }
            previous = result[-1] if result else None
            if (
                previous is not None
                and previous.get("role") == "user"
                and isinstance(previous.get("content"), list)
            ):
                previous["content"].append(block)
            else:
                result.append({"role": "user", "content": [block]})
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            text = message.get("content")
            if text:
                blocks.append({"type": "text", "text": str(text)})
            raw_tool_calls = message.get("tool_calls")
            for call in raw_tool_calls if isinstance(raw_tool_calls, list) else []:
                if not isinstance(call, dict):
                    continue
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id")),
                        "name": str(call.get("name")),
                        "input": call.get("arguments") or {},
                    }
                )
            if blocks:
                result.append({"role": "assistant", "content": blocks})
            continue
        result.append({"role": "user", "content": str(message.get("content") or "")})
    return result


def _openai_tools(tools: Sequence[ToolSpec]) -> list[dict[str, object]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.parameters),
            },
        }
        for tool in tools
    ]


def _sse_data(line: str) -> str | None:
    """从 SSE 行里取出 ``data:`` 内容；注释/心跳行返回 ``None``。"""
    if not line or line.startswith(":"):
        return None
    if line.startswith("data:"):
        return line[5:].strip()
    return None


def _json_chunk(data: str, provider_id: str) -> dict[str, Any]:
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError as exc:
        raise AIProviderError(
            "AI stream chunk is not JSON",
            detail={"provider_id": provider_id, "chunk": data[:200]},
        ) from exc
    if not isinstance(parsed, dict):
        raise AIProviderError("AI stream chunk must be a JSON object")
    return parsed


def _tool_call_from_slot(index: int, slot: Mapping[str, str]) -> ToolCall:
    name = slot.get("name") or ""
    if not name:
        raise AIProviderError("tool call has no name")
    raw = slot.get("arguments") or "{}"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AIProviderError("tool arguments are not JSON", detail={"tool": name}) from exc
    return ToolCall(
        call_id=slot.get("id") or f"call-{index}",
        name=name,
        arguments=parsed if isinstance(parsed, dict) else {},
    )


def _mapping(value: object) -> dict[str, object]:
    """把任意值收敛成 ``dict[str, object]``（工具参数只接受对象）。"""
    return dict(value) if isinstance(value, dict) else {}


def _parse_openai_tool_call(item: object, index: int) -> ToolCall | None:
    if not isinstance(item, dict):
        return None
    function = item.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    if not name:
        raise AIProviderError("tool call has no name")
    raw_arguments = function.get("arguments")
    if isinstance(raw_arguments, dict):
        arguments = raw_arguments
    else:
        try:
            parsed = json.loads(str(raw_arguments or "{}"))
        except json.JSONDecodeError as exc:
            raise AIProviderError(
                "tool arguments are not JSON", detail={"tool": str(name)}
            ) from exc
        arguments = parsed if isinstance(parsed, dict) else {}
    return ToolCall(
        call_id=str(item.get("id") or f"call-{index}"),
        name=str(name),
        arguments=arguments,
    )


def _json_body(response: httpx.Response, provider_id: str) -> dict[str, Any]:
    try:
        body = response.json()
    except json.JSONDecodeError as exc:
        raise AIProviderError(
            "AI response is not JSON", detail={"provider_id": provider_id}
        ) from exc
    if not isinstance(body, dict):
        raise AIProviderError("AI response must be a JSON object")
    return body


def _extract_error_message(response: httpx.Response) -> str:
    """从错误响应里抽取人类可读信息，并截断到 300 字符；绝不含请求头。"""
    try:
        body = response.json()
    except (json.JSONDecodeError, ValueError):
        return response.text[:300]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return str(error["message"])[:300]
        if isinstance(error, str):
            return error[:300]
        if isinstance(body.get("message"), str):
            return str(body["message"])[:300]
    return json.dumps(body, ensure_ascii=False)[:300]


def _as_int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def build_client(
    config: AIProviderConfig, api_key: str | None, *, http: httpx.Client | None = None
) -> HttpLLMClient:
    """按 provider 配置构造客户端。"""
    return HttpLLMClient(config, api_key, http=http)
