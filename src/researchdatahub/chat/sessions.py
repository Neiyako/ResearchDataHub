"""聊天会话持久化。

官方 chat-demo 的会话结构（``Session``）直接落盘，避免"官方 UI 一套、RDH 一套"的
双系统。存储位置在 RDH 状态目录内（``<ai_home>/chat/sessions``），权限 0700/0600。

安全约束
--------
* 会话文件只存对话内容，**永远不写入 Provider Key**；写入前还会做一次深度脱敏，
  把形如 ``api_key`` / ``authorization`` / ``token`` 的字段直接丢弃。
* 会话 id 用于拼路径，必须通过白名单正则，杜绝 ``../`` 穿越。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from researchdatahub.core.errors import RdhError

__all__ = ["ChatSessionStore", "SessionInvalidError", "SessionNotFoundError"]

_SESSION_ID: Final = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
_SENSITIVE_KEYS: Final = frozenset(
    {"api_key", "apikey", "authorization", "token", "secret", "password", "x_api_key"}
)
_MAX_SESSIONS: Final = 2000


class SessionNotFoundError(RdhError):
    """会话不存在。"""

    default_code = "CHAT_SESSION_NOT_FOUND"


class SessionInvalidError(RdhError):
    """会话 id 或内容不合法。"""

    default_code = "CHAT_SESSION_INVALID"


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ChatSessionStore:
    """``<home>/chat/sessions/<id>.json`` 的读写。"""

    def __init__(self, home: Path) -> None:
        self._root = Path(home) / "chat" / "sessions"
        self._root.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            with contextlib.suppress(OSError):
                self._root.parent.chmod(0o700)
                self._root.chmod(0o700)

    @property
    def root(self) -> Path:
        """会话目录。"""
        return self._root

    # -- 读取 ------------------------------------------------------------ #
    def list_summaries(self) -> list[dict[str, object]]:
        """按最近更新时间倒序列出摘要（不含消息体）。"""
        summaries: list[dict[str, object]] = []
        for path in self._root.glob("*.json"):
            try:
                session = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(session, dict):
                continue
            summaries.append(
                {
                    "id": str(session.get("id") or path.stem),
                    "title": str(session.get("title") or "未命名会话"),
                    "createdAt": _as_int(session.get("createdAt")),
                    "updatedAt": _as_int(session.get("updatedAt")),
                }
            )
        summaries.sort(key=lambda item: _as_int(item["updatedAt"]), reverse=True)
        return summaries[:_MAX_SESSIONS]

    def get(self, session_id: str) -> dict[str, object]:
        """读取完整会话；不存在抛 :class:`SessionNotFoundError`。"""
        path = self._path(session_id)
        if not path.is_file():
            raise SessionNotFoundError(
                "chat session not found", detail={"session_id": session_id}
            )
        try:
            session = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SessionInvalidError(
                "chat session is unreadable", detail={"session_id": session_id, "reason": str(exc)}
            ) from exc
        if not isinstance(session, dict):
            raise SessionInvalidError("chat session must be an object")
        return session

    # -- 写入 ------------------------------------------------------------ #
    def put(self, session_id: str, session: Mapping[str, object]) -> dict[str, object]:
        """整体覆盖保存（官方前端在每次消息变化后调用）。"""
        self._path(session_id)  # 校验 id
        cleaned = _scrub_dict(session)
        cleaned["id"] = session_id
        cleaned.setdefault("title", "未命名会话")
        cleaned["createdAt"] = _as_int(cleaned.get("createdAt"), _now_ms())
        cleaned["updatedAt"] = _as_int(cleaned.get("updatedAt"), _now_ms())
        if not isinstance(cleaned.get("messages"), list):
            raise SessionInvalidError("chat session.messages must be an array")
        _atomic_write(self._path(session_id), cleaned)
        return cleaned

    def rename(self, session_id: str, title: str) -> dict[str, object]:
        """只改标题，保留消息（列表页可直接重命名）。"""
        session = self.get(session_id)
        session["title"] = title.strip()[:200] or "未命名会话"
        session["updatedAt"] = _now_ms()
        _atomic_write(self._path(session_id), _scrub_dict(session))
        return session

    def delete(self, session_id: str) -> None:
        """删除会话文件；不存在时静默。"""
        with contextlib.suppress(FileNotFoundError):
            self._path(session_id).unlink()

    # -- 迁移 ------------------------------------------------------------ #
    def import_legacy(self, conversations: Iterable[object]) -> int:
        """把旧版规划对话导入成官方会话结构（幂等：已存在的 id 跳过）。

        RDH 2.0 之前的会话保存在 ``studio`` 存储里，换成官方聊天界面后不能让它们
        凭空消失。旧消息是纯文本，这里转换成分支化的多块消息，标记来源为 ``legacy``。
        """
        imported = 0
        for record in conversations:
            conversation_id = getattr(record, "conversation_id", None)
            messages = getattr(record, "messages", None)
            if not isinstance(conversation_id, str) or not isinstance(messages, (list, tuple)):
                continue
            session_id = f"legacy_{conversation_id}"
            if not _SESSION_ID.match(session_id) or self._path(session_id).exists():
                continue
            created = getattr(record, "created_at", None)
            updated = getattr(record, "updated_at", None)
            converted = {
                "id": session_id,
                "title": str(getattr(record, "title", "") or "旧版规划对话")[:200],
                "createdAt": _to_ms(created),
                "updatedAt": _to_ms(updated),
                "origin": "rdh-legacy-planning",
                "messages": _legacy_messages(messages),
                "rootMessageId": None,
            }
            _atomic_write(self._path(session_id), converted)
            imported += 1
        return imported

    # -- 内部 ------------------------------------------------------------ #
    def _path(self, session_id: str) -> Path:
        if not _SESSION_ID.match(session_id):
            raise SessionInvalidError(
                "invalid chat session id", detail={"session_id": session_id[:80]}
            )
        return self._root / f"{session_id}.json"


def _legacy_messages(messages: Iterable[object]) -> list[dict[str, object]]:
    converted: list[dict[str, object]] = []
    for index, item in enumerate(messages):
        if not isinstance(item, Mapping):
            continue
        role = str(item.get("role") or "")
        text = str(item.get("content") or "")
        stamp = _now_ms() + index * 1000
        message_id = f"legacy-{index:04d}"
        if role == "user":
            converted.append(
                {
                    "id": message_id,
                    "role": "user",
                    "content": text,
                    "files": [],
                    "createdAt": stamp,
                }
            )
        elif role == "assistant":
            converted.append(
                {
                    "id": message_id,
                    "role": "assistant",
                    "createdAt": stamp,
                    "model": None,
                    "prefix": False,
                    "status": "done",
                    "blocks": [{"type": "text", "text": text}],
                    "stopReason": "end_turn",
                }
            )
    return converted


def _scrub(value: object) -> object:
    """深度丢弃可能的凭据字段；会话文件只允许出现对话内容。"""
    if isinstance(value, dict):
        return {
            str(key): _scrub(item)
            for key, item in value.items()
            if str(key).strip().lower() not in _SENSITIVE_KEYS
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _scrub_dict(value: Mapping[str, object]) -> dict[str, object]:
    """脱敏并保证返回可修改的字典。"""
    cleaned = _scrub(dict(value))
    return cleaned if isinstance(cleaned, dict) else {}


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return default


def _now_ms() -> int:
    return int(_utc_now().timestamp() * 1000)


def _to_ms(value: object) -> int:
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000)
    if isinstance(value, (int, float)):
        return int(value)
    return _now_ms()


def _atomic_write(path: Path, payload: Mapping[str, object]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".session-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise SessionInvalidError("cannot write chat session", detail={"reason": str(exc)}) from exc
