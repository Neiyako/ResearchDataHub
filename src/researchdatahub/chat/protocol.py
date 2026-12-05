"""Anthropic 兼容请求 ↔ RDH 中立消息的翻译，以及人类可读的错误解释。

官方 DeepSeek chat-demo 发送的是 Messages API 形状（内容块、``latest_reminder``
角色、工具声明）。RDH 的下游可能是 OpenAI 兼容或 Anthropic 兼容 Provider，因此
这里做一层**单向瘦身**：

* 只保留对话语义（文本），历史里的思考块、工具块不回传——它们不属于下一轮上下文；
* ``latest_reminder`` 折叠进紧随其后的用户消息，不丢失上下文；
* 图片/文档块转成明确的占位说明，绝不假装模型能看见内容。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

__all__ = [
    "AttachmentRefs",
    "collect_attachment_ids",
    "explain_provider_error",
    "translate_messages",
]

_IMAGE_NOTE = "（用户附了一张图片「{name}」；当前配置的模型没有启用图片理解，请不要猜测图片内容。）"
_DOCUMENT_NOTE = "（用户附了文件「{name}」。）"
_REMINDER_PREFIX = "[环境提示] "


class AttachmentRefs:
    """把 ``file_id`` 解析成可读名字的回调集合（由 :class:`ChatFileStore` 提供）。"""

    def __init__(self, lookup: Mapping[str, str] | None = None) -> None:
        self._lookup = dict(lookup or {})

    def name_for(self, file_id: str) -> str:
        """附件显示名；查不到时退回 id，翻译层不该因附件缺失失败。"""
        return self._lookup.get(file_id, file_id)


def _message_list(payload: Mapping[str, object]) -> list[Mapping[str, object]]:
    """``messages`` 只接受对象数组；其它形状当成空列表，避免半张消息被误用。"""
    raw = payload.get("messages")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def collect_attachment_ids(payload: Mapping[str, object]) -> list[str]:
    """请求里引用到的附件 id（去重、保序）。"""
    found: list[str] = []
    for message in _message_list(payload):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, Mapping):
                continue
            if block.get("type") not in ("image", "document"):
                continue
            source = block.get("source")
            file_id = source.get("file_id") if isinstance(source, Mapping) else None
            if isinstance(file_id, str) and file_id and file_id not in found:
                found.append(file_id)
    return found


def translate_messages(
    payload: Mapping[str, object], *, attachments: AttachmentRefs | None = None
) -> tuple[str, list[dict[str, object]]]:
    """返回 ``(system, 中立消息列表)``。

    中立消息只含 ``role`` / ``content`` 两个键，与 :mod:`researchdatahub.studio.llm`
    的 ``_neutral_to_*`` 直接兼容。
    """
    names = attachments or AttachmentRefs()
    system = str(payload.get("system") or "").strip()
    history: list[dict[str, object]] = []
    pending_reminder = ""

    for message in _message_list(payload):
        role = str(message.get("role") or "")
        if role == "latest_reminder":
            pending_reminder = str(message.get("content") or "").strip()
            continue
        if role not in ("user", "assistant"):
            continue
        text = _content_text(message.get("content"), role=role, names=names)
        if role == "user" and pending_reminder:
            text = (
                f"{_REMINDER_PREFIX}{pending_reminder}\n\n{text}"
                if text
                else (f"{_REMINDER_PREFIX}{pending_reminder}")
            )
            pending_reminder = ""
        if not text.strip():
            continue
        history.append({"role": role, "content": text})

    return system, history


def _content_text(content: object, *, role: str, names: AttachmentRefs) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        elif kind == "image":
            source = block.get("source")
            file_id = source.get("file_id") if isinstance(source, Mapping) else ""
            parts.append(_IMAGE_NOTE.format(name=names.name_for(str(file_id or ""))))
        elif kind == "document":
            source = block.get("source")
            file_id = source.get("file_id") if isinstance(source, Mapping) else ""
            parts.append(_DOCUMENT_NOTE.format(name=names.name_for(str(file_id or ""))))
        # thinking / server_tool_use / tool_use / *_tool_result 属于历史轨迹，
        # 不回传给下一轮：它们既不是用户意图，也不是可复用的证据。
    return "\n\n".join(part for part in parts if part.strip())


_ERROR_TABLE: dict[str, tuple[str, str]] = {
    "ai.unauthorized": (
        "API Key 无法通过认证",
        "请确认 Key 复制完整、没有被撤销，并且来自当前选择的服务商。",
    ),
    "ai.endpoint_not_found": (
        "服务地址或模型不可用",
        "接口返回 404：请检查服务地址是否正确，或换一个已验证的模型。",
    ),
    "ai.rate_limited": (
        "请求过于频繁",
        "服务商限流了：稍等片刻再试，或换用额度更充足的 Key。",
    ),
    "ai.server_error": (
        "服务商暂时不可用",
        "对方返回 5xx。稍后重试；如果持续出现，换一个服务商或模型。",
    ),
    "ai.bad_request": (
        "请求被服务商拒绝",
        "多半是模型不支持当前参数（例如工具调用或该模型 ID）。换模型后再试。",
    ),
}


def explain_provider_error(detail: Mapping[str, object] | None, message: str) -> dict[str, object]:
    """把 Provider 错误翻成可操作的中文提示；原始信息保留在 ``raw`` 里供高级排查。"""
    code = str((detail or {}).get("code") or "")
    title, hint = _ERROR_TABLE.get(
        code, ("AI 服务调用失败", "请检查服务地址、网络与账户状态；高级设置里可看到原始返回。")
    )
    upstream = str((detail or {}).get("hint") or "")
    if "insufficient" in upstream.lower() or "balance" in upstream.lower():
        title, hint = "账户额度不足", "服务商返回余额或额度不足，请检查账户余额与用量限制。"
    return {
        "title": title,
        "hint": hint,
        "raw": _truncate(upstream or message, 400),
        "retryable": bool((detail or {}).get("retryable")),
    }


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def dump_json(value: object) -> str:
    """稳定的 JSON 输出（测试与日志共用）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def dedupe(items: Sequence[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item, None)
    return tuple(seen)
