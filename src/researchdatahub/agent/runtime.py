"""RDH Agent 运行时：把「聊天」升级成可观察、可回放的工具执行体。

为什么要独立一层
----------------
参考 DeepSeek Harness（``dsh``）的 turn/step 生命周期：一次用户输入是一个 *turn*，
turn 内每次模型请求是一个 *step*；工具调用与结果按顺序成为事件，而不是只保留
最终答案。这样界面能展示"它查了什么、拿到了什么、为什么这样回答"。

本模块只依赖 :mod:`researchdatahub.studio.llm` 的流式客户端与一个工具执行回调，
不持有任何凭据；Provider 选择与密钥注入由 :mod:`researchdatahub.chat.service` 负责。
"""

from __future__ import annotations

import json
from collections.abc import Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from researchdatahub.agent.prompt import AGENT_SYSTEM_PROMPT
from researchdatahub.agent.tools import TODO_SPEC, TODO_TOOL_NAME, normalize_todos
from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.llm import LLMClient, ToolSpec, ToolStreamEvent

__all__ = ["AGENT_SYSTEM_PROMPT", "MAX_STEPS", "AgentEvent", "AgentReport", "AgentRuntime"]

MAX_STEPS = 8
"""一个 turn 内最多几次模型请求。超过即停止并如实告知，而不是无限循环。"""

_MAX_TOOL_RESULT_FOR_MODEL = 4000
_MAX_TOOL_RESULT_FOR_UI = 1200
_MAX_REPEAT_TOOL_CALLS = 2


@dataclass(frozen=True)
class AgentEvent:
    """agent 运行时对外的一次事件。``kind`` 决定界面怎么渲染。"""

    kind: Literal[
        "step", "delta", "thinking", "tool_call", "tool_result", "todos", "notice"
    ]
    data: Mapping[str, object]


@dataclass(frozen=True)
class AgentReport:
    """一个 turn 的最终结果（不含任何凭据）。"""

    text: str
    model: str
    steps: int
    tool_calls: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    todos: tuple[Mapping[str, object], ...] = field(default_factory=tuple)


class AgentRuntime:
    """执行一次 agent turn。

    Parameters
    ----------
    client:
        已绑定 Provider 与密钥的流式客户端。
    tool_specs / tool_runner:
        RDH Service Layer 暴露的工具（:class:`~researchdatahub.api.toolbox.LocalToolbox`）。
        工具只做读取与"提议"，真正的副作用仍需用户确认。
    model:
        上游模型名；``None`` 时使用 Provider 默认模型。
    """

    def __init__(
        self,
        *,
        client: LLMClient,
        tool_specs: Sequence[ToolSpec],
        tool_runner: object,
        model: str | None = None,
        max_steps: int = MAX_STEPS,
        system_prompt: str = AGENT_SYSTEM_PROMPT,
    ) -> None:
        self._client = client
        self._specs: tuple[ToolSpec, ...] = (*tool_specs, TODO_SPEC)
        self._runner = tool_runner
        self._model = model
        self._max_steps = max_steps
        self._system_prompt = system_prompt

    def run(
        self, history: Sequence[Mapping[str, object]]
    ) -> Generator[AgentEvent, None, AgentReport]:
        """执行一个 turn，按顺序产出事件；最后一个事件是 ``notice``（失败）或自然结束。

        返回值由生成器的 ``return`` 携带 :class:`AgentReport`，供 SSE 层写入
        ``message_delta`` 的用量与标题。
        """
        messages: list[dict[str, object]] = [
            {"role": "system", "content": self._system_prompt},
            *[
                _history_message(item)
                for item in history
                if item.get("role") in ("user", "assistant")
            ],
        ]
        todos: list[dict[str, object]] = []
        repeats: dict[str, int] = {}
        texts: list[str] = []
        tool_count = 0
        model = self._model
        prompt_tokens: int | None = None
        completion_tokens: int | None = None

        for step in range(1, self._max_steps + 1):
            yield AgentEvent("step", {"step": step, "max_steps": self._max_steps})
            turn = None
            for event in self._stream(messages, model):
                if event.kind == "delta" and event.text:
                    texts.append(event.text)
                    yield AgentEvent("delta", {"text": event.text})
                elif event.kind == "thinking" and event.text:
                    yield AgentEvent("thinking", {"text": event.text})
                elif event.turn is not None:
                    turn = event.turn
            if turn is None:
                raise AIProviderError("AI stream ended without a final turn")
            model = turn.model or model
            prompt_tokens = turn.prompt_tokens or prompt_tokens
            completion_tokens = turn.completion_tokens or completion_tokens

            if not turn.tool_calls:
                return AgentReport(
                    text="".join(texts),
                    model=model or "",
                    steps=step,
                    tool_calls=tool_count,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    todos=tuple(todos),
                )

            # 一次 step 里的多次调用按模型给出的顺序执行：RDH 工具是本地只读/提议类，
            # 顺序执行足以保证结果可回放，也避免并发写入同一个工具上下文。
            messages.append(
                {
                    "role": "assistant",
                    "content": turn.text,
                    "tool_calls": [
                        {
                            "id": call.call_id,
                            "name": call.name,
                            "arguments": dict(call.arguments),
                        }
                        for call in turn.tool_calls
                    ],
                }
            )
            for call in turn.tool_calls:
                tool_count += 1
                yield AgentEvent(
                    "tool_call",
                    {
                        "call_id": call.call_id,
                        "name": call.name,
                        "arguments": _clip(dict(call.arguments), 600),
                    },
                )
                result = self._execute(call.name, call.arguments, todos, repeats)
                if call.name == TODO_TOOL_NAME and result.get("ok"):
                    yield AgentEvent("todos", {"items": list(todos)})
                yield AgentEvent(
                    "tool_result",
                    {
                        "call_id": call.call_id,
                        "name": call.name,
                        "ok": bool(result.get("ok")),
                        "summary": _summarize(result),
                        "preview": _clip(result, _MAX_TOOL_RESULT_FOR_UI),
                    },
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.call_id,
                        "name": call.name,
                        "content": json.dumps(result, ensure_ascii=False)[
                            :_MAX_TOOL_RESULT_FOR_MODEL
                        ],
                    }
                )

        raise AIProviderError(
            "agent exceeded maximum steps",
            detail={"steps": self._max_steps, "hint": "模型未在限定轮次内收敛，请缩小任务范围"},
        )

    # -- 内部 ------------------------------------------------------------ #
    def _stream(
        self, messages: Sequence[Mapping[str, object]], model: str | None
    ) -> Iterator[ToolStreamEvent]:
        stream = getattr(self._client, "stream_with_tools", None)
        if stream is None:  # pragma: no cover - 测试用假客户端可能只实现 complete
            raise AIProviderError("provider client does not support streaming")
        result = cast("Iterator[ToolStreamEvent]", stream(messages, self._specs, model=model))
        return result

    def _execute(
        self,
        name: str,
        arguments: Mapping[str, object],
        todos: list[dict[str, object]],
        repeats: dict[str, int],
    ) -> dict[str, object]:
        signature = name + ":" + json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        repeats[signature] = repeats.get(signature, 0) + 1
        if repeats[signature] > _MAX_REPEAT_TOOL_CALLS:
            return {
                "ok": False,
                "error": "duplicate_tool_call_suppressed",
                "hint": "同一工具与同样参数已执行两次；请改用已有结果或换一种查询。",
            }
        if name == TODO_TOOL_NAME:
            todos[:] = normalize_todos(arguments)
            return {"ok": True, "data": {"todos": list(todos)}}
        try:
            result = self._runner(name, arguments)  # type: ignore[operator]
        except AIProviderError:
            raise
        except Exception as exc:  # 工具失败要回给模型，而不是打断整轮对话
            return {"ok": False, "error": type(exc).__name__, "message": str(exc)[:300]}
        return dict(result) if isinstance(result, Mapping) else {"ok": False, "error": "bad result"}


def _history_message(item: Mapping[str, object]) -> dict[str, object]:
    """把客户端历史压成一条中立消息（只保留角色与文本）。"""
    return {"role": str(item.get("role") or ""), "content": str(item.get("content") or "")}


def _summarize(result: Mapping[str, object]) -> str:
    if result.get("ok"):
        data = result.get("data")
        if isinstance(data, Mapping):
            keys = ", ".join(list(data)[:6])
            return f"ok · {keys}" if keys else "ok"
        return "ok"
    return str(result.get("error") or result.get("message") or "failed")[:160]


def _clip(value: object, limit: int) -> object:
    """给界面的摘要：超长结构折叠成字符串，避免把整份 JSON 塞进 DOM。"""
    if isinstance(value, Mapping):
        return {str(key): _clip(item, 400) for key, item in list(value.items())[:12]}
    if isinstance(value, list):
        return [_clip(item, 400) for item in value[:8]]
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"
