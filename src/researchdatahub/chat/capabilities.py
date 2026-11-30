"""Provider 能力登记表。

原则
----
* **不猜**。目录里没有声明、也没有探测到的能力一律是 ``UNKNOWN``；
  ``UNKNOWN`` 不能当成 ``SUPPORTED`` 用，界面要据此隐藏或禁用对应功能。
* 能力是**会话可用性**的一部分：任何一个可选能力不支持，都不应让普通对话失败。
* ``NOT_CONFIGURED`` 表示还没有 Provider，和"不支持"是两件事。
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from researchdatahub.studio.models import AIProviderConfig, ProviderProtocol

__all__ = [
    "Capability",
    "CapabilityState",
    "baseline_capabilities",
    "describe",
    "merge_capabilities",
    "unconfigured_capabilities",
]


class Capability(StrEnum):
    """一项可独立开关的模型/服务能力。"""

    STREAMING = "streaming"
    TOOL_CALLING = "tool_calling"
    REASONING = "reasoning"
    VISION = "vision"
    FILE_UPLOAD = "file_upload"
    WEB_SEARCH = "web_search"
    CITATION = "citation"
    SPEECH = "speech"
    STRUCTURED_OUTPUT = "structured_output"


class CapabilityState(StrEnum):
    """能力状态；顺序即"可信度"，``UNKNOWN`` 不能被折叠成 ``SUPPORTED``。"""

    SUPPORTED = "SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    UNKNOWN = "UNKNOWN"
    NOT_CONFIGURED = "NOT_CONFIGURED"


_BASELINE: Final[dict[ProviderProtocol, dict[Capability, CapabilityState]]] = {
    ProviderProtocol.OPENAI_COMPATIBLE: {
        # 流式是 OpenAI 兼容协议的基本面；工具调用与推理字段各家差异很大，不能假设。
        Capability.STREAMING: CapabilityState.SUPPORTED,
        Capability.TOOL_CALLING: CapabilityState.UNKNOWN,
        Capability.REASONING: CapabilityState.UNKNOWN,
        Capability.VISION: CapabilityState.UNKNOWN,
        # 附件由 RDH 后端接收：文本类内容会内联进上下文，所以这一项与模型能力无关。
        Capability.FILE_UPLOAD: CapabilityState.SUPPORTED,
        # RDH 不代理厂商的联网搜索/引用接口，默认不支持，避免发送不兼容参数。
        Capability.WEB_SEARCH: CapabilityState.UNSUPPORTED,
        Capability.CITATION: CapabilityState.UNSUPPORTED,
        Capability.SPEECH: CapabilityState.UNSUPPORTED,
        Capability.STRUCTURED_OUTPUT: CapabilityState.UNKNOWN,
    },
    ProviderProtocol.ANTHROPIC_COMPATIBLE: {
        Capability.STREAMING: CapabilityState.SUPPORTED,
        Capability.TOOL_CALLING: CapabilityState.SUPPORTED,
        Capability.REASONING: CapabilityState.SUPPORTED,
        Capability.VISION: CapabilityState.UNKNOWN,
        Capability.FILE_UPLOAD: CapabilityState.SUPPORTED,
        Capability.WEB_SEARCH: CapabilityState.UNSUPPORTED,
        Capability.CITATION: CapabilityState.UNSUPPORTED,
        Capability.SPEECH: CapabilityState.UNSUPPORTED,
        Capability.STRUCTURED_OUTPUT: CapabilityState.UNKNOWN,
    },
}


def baseline_capabilities(protocol: ProviderProtocol) -> dict[Capability, CapabilityState]:
    """协议的保守基线（目录/Live 探测可以在其上覆盖）。"""
    return dict(_BASELINE[protocol])


def merge_capabilities(
    protocol: ProviderProtocol, declared: Mapping[str, str] | None
) -> dict[Capability, CapabilityState]:
    """基线 + 目录声明。未知键与非法值被忽略，保持保守。"""
    merged = baseline_capabilities(protocol)
    for key, value in (declared or {}).items():
        try:
            capability = Capability(str(key))
            state = CapabilityState(str(value).upper())
        except ValueError:
            continue
        merged[capability] = state
    return merged


def unconfigured_capabilities() -> dict[Capability, CapabilityState]:
    """没有任何 Provider 时的能力表。"""
    return dict.fromkeys(Capability, CapabilityState.NOT_CONFIGURED)


def describe(
    config: AIProviderConfig | None, declared: Mapping[str, str] | None = None
) -> dict[str, str]:
    """给浏览器的能力视图：``{capability: state}`` 的扁平 JSON。"""
    if config is None:
        states = unconfigured_capabilities()
    else:
        states = merge_capabilities(config.protocol, declared)
    return {capability.value: state.value for capability, state in states.items()}
