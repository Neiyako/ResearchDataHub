"""Chat API Adapter：官方聊天界面与 RDH 后端之间唯一的通道。

数据流（与官方 chat-demo 的协议保持一致，仅替换端点）
------------------------------------------------------
Official React UI → ``/api/ai/chat/v1/messages`` → 本模块 → AgentRuntime →
Provider（OpenAI 兼容 / Anthropic 兼容）。浏览器不持有任何 Provider Key。

能力降级
--------
``tool_calling`` 为 ``UNKNOWN`` 时先带工具试一次；如果上游以 400 拒绝（说明该模型
不支持函数调用），自动降级为纯对话重跑，本次进程内记住结论。任何一个可选项不支持
都不能让普通对话失败。
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Literal

from researchdatahub.agent import AGENT_SYSTEM_PROMPT, AgentEvent, AgentRuntime
from researchdatahub.chat.capabilities import (
    Capability,
    CapabilityState,
    merge_capabilities,
)
from researchdatahub.chat.capabilities import (
    describe as describe_capabilities,
)
from researchdatahub.chat.files import ChatFileStore
from researchdatahub.chat.protocol import (
    AttachmentRefs,
    collect_attachment_ids,
    explain_provider_error,
    translate_messages,
)
from researchdatahub.chat.sessions import ChatSessionStore
from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.llm import build_client
from researchdatahub.studio.models import AIProviderConfig
from researchdatahub.studio.presets import ProviderPreset, load_presets
from researchdatahub.studio.providers import public_view

__all__ = ["ChatService", "sse_frame"]

_MAX_TITLE = 32


def sse_frame(event: str, data: Mapping[str, object]) -> str:
    """标准 SSE 帧（事件名与 ``type`` 字段一致，官方客户端两者都会读）。"""
    body = {"type": event, **{key: value for key, value in data.items() if key != "type"}}
    return f"event: {event}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"


class _BlockWriter:
    """把 agent 事件写成 Anthropic 兼容的内容块序列。"""

    def __init__(self) -> None:
        self._index = 0
        self._open: str | None = None
        self._open_index = 0

    def start(self, block_type: str, block: Mapping[str, object]) -> str:
        self.close()
        self._open = block_type
        self._open_index = self._index
        self._index += 1
        return sse_frame(
            "content_block_start",
            {"index": self._open_index, "content_block": {"type": block_type, **block}},
        )

    def ensure(self, block_type: str, block: Mapping[str, object]) -> str:
        """已经打开同类块就复用，否则新开一个。"""
        if self._open == block_type:
            return ""
        return self.start(block_type, block)

    def delta(self, delta_type: str, payload: Mapping[str, object]) -> str:
        if self._open is None:
            return ""
        return sse_frame(
            "content_block_delta",
            {"index": self._open_index, "delta": {"type": delta_type, **payload}},
        )

    def close(self) -> str:
        if self._open is None:
            return ""
        frame = sse_frame("content_block_stop", {"index": self._open_index})
        self._open = None
        return frame


class ChatService:
    """一次进程内的聊天适配服务（无状态，除了能力探测缓存）。"""

    def __init__(self, context: object) -> None:
        self._ctx = context
        self.sessions = ChatSessionStore(context.ai_home)  # type: ignore[attr-defined]
        self.files = ChatFileStore(context.ai_home)  # type: ignore[attr-defined]
        self._tool_support: dict[str, bool] = {}

    # -- 状态 ------------------------------------------------------------ #
    def status(self, *, provider_id: str | None = None) -> dict[str, object]:
        """浏览器需要的配置状态与能力表（不含任何密钥）。"""
        providers = self._ctx.providers  # type: ignore[attr-defined]
        default_id = provider_id or providers.get_default()
        config = providers.get(default_id) if default_id else None
        preset = self._preset_for(config) if config else None
        from researchdatahub.api.toolbox import LocalToolbox

        toolbox = LocalToolbox(self._ctx)  # type: ignore[arg-type]
        configured = config is not None and providers.has_secret(config.provider_id)
        return {
            "configured": configured,
            "provider": (
                dict(public_view(config, has_secret=providers.has_secret(config.provider_id)))
                if config is not None
                else None
            ),
            "preset": preset.preset_id if preset else None,
            "capabilities": describe_capabilities(
                config, preset.capabilities if preset else None
            ),
            "providers": [
                dict(
                    public_view(item, has_secret=providers.has_secret(item.provider_id))
                )
                for item in providers.list_all()
            ],
            "tools": [spec.name for spec in toolbox.specs],
            "secret_backend": "keyring"
            if self._secret_backend().startswith("keyring")
            else "file",
        }

    # -- 流式对话 -------------------------------------------------------- #
    def stream(
        self,
        payload: Mapping[str, object],
        *,
        provider_id: str | None = None,
        model: str | None = None,
    ) -> Iterator[str]:
        """产出 SSE 帧：``message_start`` → 若干内容块 → ``message_delta`` → ``message_stop``。"""
        writer = _BlockWriter()
        try:
            config, key = self._resolve_provider(provider_id)
            client = build_client(config, key)
        except AIProviderError as exc:
            yield self._error_frame(exc)
            return

        chosen_model = self._resolve_model(config, payload.get("model"), model)
        preset = self._preset_for(config)
        capabilities = merge_capabilities(
            config.protocol, preset.capabilities if preset else None
        )
        stream_id = (
            f"msg_{chosen_model}_"
            f"{abs(hash((config.provider_id, chosen_model))) & 0xFFFFFF:06x}"
        )

        try:
            system, history, extra = self._prepare(payload)
            self._ensure_attachments(extra)
            yield sse_frame(
                "message_start",
                {"message": {"id": stream_id, "model": chosen_model}},
            )
            agent, degraded = self._build_agent(
                config=config,
                client=client,
                capabilities=capabilities,
                model=chosen_model,
                system_prompt=_compose_system(system),
            )
            report = None
            events = agent.run(history)
            emitted = False
            while True:
                try:
                    event = next(events)
                except StopIteration as stop:
                    report = stop.value
                    break
                except AIProviderError as exc:
                    if not emitted and _is_tool_rejection(exc, capabilities):
                        # 模型不支持函数调用：记住结论并用纯对话重跑（本轮尚无输出，安全）。
                        self._tool_support[config.provider_id] = False
                        yield from _drain(writer.close())
                        agent, _ = self._build_agent(
                            config=config,
                            client=client,
                            capabilities=capabilities,
                            model=chosen_model,
                            allow_tools=False,
                            system_prompt=_compose_system(system),
                        )
                        events = agent.run(history)
                        continue
                    raise
                if event.kind in ("delta", "thinking", "tool_call", "tool_result", "todos"):
                    emitted = True
                yield from self._render(writer, event)

            yield from _drain(writer.close())
            yield self._final_frame(
                report, payload, chosen_model, tool_degraded=degraded is not None
            )
        except AIProviderError as exc:
            yield from _drain(writer.close())
            yield self._error_frame(exc)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    # -- 内部 ------------------------------------------------------------ #
    def _resolve_provider(self, provider_id: str | None) -> tuple[AIProviderConfig, str]:
        providers = self._ctx.providers  # type: ignore[attr-defined]
        target = provider_id or providers.get_default()
        if not target:
            raise AIProviderError(
                "no AI provider configured",
                detail={
                    "code": "ai.not_configured",
                    "hint": "在「凭据与连接」里配置一个 AI 服务商",
                },
            )
        config = providers.get(target)
        key = providers.resolve_secret(target)
        if not key:
            raise AIProviderError(
                "AI provider has no credential",
                detail={"code": "ai.not_configured", "provider_id": target},
            )
        return config, key

    def _resolve_model(
        self, config: AIProviderConfig, requested: object, override: str | None
    ) -> str:
        for candidate in (override, requested):
            if isinstance(candidate, str) and candidate in config.models:
                return candidate
        return config.default_model

    def _prepare(
        self, payload: Mapping[str, object]
    ) -> tuple[str, list[dict[str, object]], list[str]]:
        file_ids = collect_attachment_ids(payload)
        names = self.files.names(file_ids)
        system, history = translate_messages(payload, attachments=AttachmentRefs(names))
        excerpts: list[str] = []
        for file_id in file_ids:
            excerpt = self.files.text_excerpt(file_id)
            if excerpt:
                excerpts.append(f"【附件 {names.get(file_id, file_id)}】\n{excerpt}")
        if excerpts and history:
            # 文本类附件的正文追加到最后一条用户消息里（官方 Files API 的等价物）。
            history[-1]["content"] = (
                str(history[-1]["content"]) + "\n\n" + "\n\n".join(excerpts)
            )
        return system, history, file_ids

    def _ensure_attachments(self, file_ids: Sequence[str]) -> None:
        """附件必须真实存在；缺失时明确报错，而不是让模型面对空文件。"""
        missing = [file_id for file_id in file_ids if self.files.meta(file_id) is None]
        if missing:
            raise AIProviderError(
                "attachment is missing",
                detail={"code": "chat.attachment_missing", "file_ids": missing[:5]},
            )

    def _build_agent(
        self,
        *,
        config: AIProviderConfig,
        client: object,
        capabilities: Mapping[Capability, CapabilityState],
        model: str,
        allow_tools: bool | None = None,
        system_prompt: str | None = None,
    ) -> tuple[AgentRuntime, Literal["degraded"] | None]:
        known = self._tool_support.get(config.provider_id)
        tool_state = capabilities.get(Capability.TOOL_CALLING, CapabilityState.UNKNOWN)
        if allow_tools is False or tool_state is CapabilityState.UNSUPPORTED or known is False:
            tools_enabled = False
        else:
            tools_enabled = True
        from researchdatahub.api.toolbox import LocalToolbox

        toolbox = LocalToolbox(self._ctx)  # type: ignore[arg-type]
        specs = toolbox.specs if tools_enabled else ()
        runtime = AgentRuntime(
            client=client,  # type: ignore[arg-type]
            tool_specs=specs,
            tool_runner=toolbox.run,
            model=model,
            system_prompt=system_prompt or AGENT_SYSTEM_PROMPT,
        )
        degraded: Literal["degraded"] | None = (
            "degraded"
            if not tools_enabled and tool_state is not CapabilityState.UNSUPPORTED
            else None
        )
        return runtime, degraded

    def _render(self, writer: _BlockWriter, event: AgentEvent) -> Iterator[str]:
        data = event.data
        if event.kind == "step":
            frame = writer.start(
                "rdh_step",
                {"step": data.get("step"), "max_steps": data.get("max_steps")},
            )
            yield frame
            yield from _drain(writer.close())
            return
        if event.kind == "delta":
            for frame in (
                writer.ensure("text", {"text": ""}),
                writer.delta("text_delta", {"text": str(data.get("text") or "")}),
            ):
                if frame:
                    yield frame
            return
        if event.kind == "thinking":
            for frame in (
                writer.ensure("thinking", {"thinking": ""}),
                writer.delta("thinking_delta", {"thinking": str(data.get("text") or "")}),
            ):
                if frame:
                    yield frame
            return
        if event.kind == "tool_call":
            yield writer.close()
            yield writer.start(
                "tool_use",
                {
                    "id": str(data.get("call_id")),
                    "name": str(data.get("name")),
                    "input": data.get("arguments") or {},
                },
            )
            yield from _drain(writer.close())
            return
        if event.kind == "tool_result":
            yield writer.close()
            yield writer.start(
                "tool_result",
                {
                    "tool_use_id": str(data.get("call_id")),
                    "name": str(data.get("name")),
                    "ok": bool(data.get("ok")),
                    "summary": str(data.get("summary") or ""),
                    "preview": data.get("preview") or {},
                },
            )
            yield from _drain(writer.close())
            return
        if event.kind == "todos":
            yield writer.close()
            yield writer.start("rdh_todos", {"items": data.get("items") or []})
            yield from _drain(writer.close())
            return
        if event.kind == "notice":
            yield writer.close()
            yield writer.start(
                "rdh_notice", {"level": data.get("level") or "info", "text": data.get("text") or ""}
            )
            yield from _drain(writer.close())

    def _final_frame(
        self,
        report: object,
        payload: Mapping[str, object],
        model: str,
        *,
        tool_degraded: bool,
    ) -> str:
        delta: dict[str, object] = {"stop_reason": "end_turn", "stop_sequence": None}
        usage = {
            "input_tokens": int(getattr(report, "prompt_tokens", 0) or 0),
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "output_tokens": int(getattr(report, "completion_tokens", 0) or 0),
        }
        title = payload.get("title")
        if isinstance(title, Mapping) and title.get("enabled"):
            generated = _title_from_payload(payload)
            if generated:
                delta["title"] = generated
        self._notify_degraded(tool_degraded)
        body = sse_frame("message_delta", {"delta": delta, "usage": usage})
        return body + sse_frame("message_stop", {})

    def _notify_degraded(self, degraded: bool) -> None:
        """能力降级不是错误，但要在日志里留痕（不含任何消息内容）。"""
        if degraded:
            import logging

            logging.getLogger(__name__).info(
                "chat: tool calling degraded to plain conversation for this provider"
            )

    def _error_frame(self, exc: AIProviderError) -> str:
        detail = getattr(exc, "detail", None)
        info = explain_provider_error(detail if isinstance(detail, Mapping) else None, str(exc))
        # 官方客户端把 ``error`` 帧当作终止错误显示；这里给出人能直接照做的说明。
        return sse_frame(
            "error",
            {
                "error": {
                    "message": f"{info['title']}：{info['hint']}",
                    "type": "rdh_provider_error",
                    "code": getattr(exc, "code", "AI_PROVIDER_ERROR"),
                    "raw": info["raw"],
                }
            },
        )

    def _preset_for(self, config: AIProviderConfig) -> ProviderPreset | None:
        for preset in load_presets():
            if preset.base_url.rstrip("/") == config.base_url.rstrip("/"):
                return preset
        return None

    def _secret_backend(self) -> str:
        from researchdatahub.studio.providers import preferred_secret_backend

        return preferred_secret_backend()


def _drain(frame: str) -> Iterator[str]:
    if frame:
        yield frame


def _compose_system(client_system: str) -> str:
    """客户端传来的 system（官方界面里是空串）追加在 RDH agent 提示之后。"""
    text = client_system.strip()
    if not text:
        return AGENT_SYSTEM_PROMPT
    return f"{AGENT_SYSTEM_PROMPT}\n\n[界面附加说明]\n{text[:4000]}"


def _title_from_payload(payload: Mapping[str, object]) -> str | None:
    """在没有额外模型调用的前提下，从首条用户消息生成会话标题。"""
    raw_messages = payload.get("messages")
    entries = raw_messages if isinstance(raw_messages, list) else []
    for message in entries:
        if not isinstance(message, Mapping) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = " ".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, Mapping) and block.get("type") == "text"
            )
        else:
            text = ""
        text = " ".join(text.split())
        if not text:
            continue
        return text[:_MAX_TITLE] + ("…" if len(text) > _MAX_TITLE else "")
    return None


def _is_tool_rejection(
    exc: AIProviderError, capabilities: Mapping[Capability, CapabilityState]
) -> bool:
    if capabilities.get(Capability.TOOL_CALLING) is CapabilityState.SUPPORTED:
        return False
    detail = getattr(exc, "detail", None)
    code = str((detail or {}).get("code") or "") if isinstance(detail, Mapping) else ""
    return code in ("ai.bad_request", "ai.endpoint_not_found")
