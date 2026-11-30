"""聊天适配层：官方 DeepSeek chat-demo 与 RDH 后端之间的边界。

* :mod:`capabilities` — Provider 能力登记（SUPPORTED/UNSUPPORTED/UNKNOWN/NOT_CONFIGURED）
* :mod:`protocol`     — Anthropic 兼容请求 → 中立消息；错误的人话解释
* :mod:`service`      — SSE 编排：Provider 选择、工具回路、降级
* :mod:`sessions`     — 官方会话结构落盘（RDH 状态目录）
* :mod:`files`        — 附件存储与文本内联
"""

from __future__ import annotations

from researchdatahub.chat.files import ChatFileStore
from researchdatahub.chat.service import ChatService
from researchdatahub.chat.sessions import ChatSessionStore

__all__ = ["ChatFileStore", "ChatService", "ChatSessionStore"]
