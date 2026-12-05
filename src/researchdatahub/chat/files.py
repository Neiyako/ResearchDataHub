"""聊天附件存储。

官方 chat-demo 把文件上传到 DeepSeek Files API 并拿到 ``file_id``。RDH 不接受
"浏览器把文件直传第三方"，改成上传到本机后端：文件落在
``<ai_home>/chat/files``，只在**后端**把可读内容内联进模型上下文。

边界
----
* 只解析纯文本类附件（txt/md/csv/json/yaml/代码/日志），其余类型只登记元数据，
  由 :mod:`researchdatahub.chat.protocol` 给出"模型看不到内容"的明确说明。
* 单文件上限 8 MiB，个人附件总量上限 512 MiB；超限返回结构化错误。
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import uuid4

from researchdatahub.core.errors import RdhError

__all__ = ["ChatFileStore", "FileTooLargeError"]

_MAX_FILE_BYTES: Final = 8 * 1024 * 1024
_MAX_TOTAL_BYTES: Final = 512 * 1024 * 1024
_TEXT_EXCERPT_LIMIT: Final = 20_000
_TEXT_SUFFIXES: Final = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".log",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".go",
        ".rs",
        ".java",
        ".c",
        ".h",
        ".cpp",
        ".sh",
        ".sql",
        ".nc.meta",
        ".xml",
        ".html",
    }
)


class FileTooLargeError(RdhError):
    """单个附件或总配额超限。"""

    default_code = "CHAT_FILE_TOO_LARGE"


class ChatFileStore:
    """附件元数据 + 原始字节。"""

    def __init__(self, home: Path) -> None:
        self._root = Path(home) / "chat" / "files"
        self._root.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            with contextlib.suppress(OSError):
                self._root.chmod(0o700)

    def save(self, *, filename: str, mime_type: str, data: bytes) -> dict[str, object]:
        """登记一个附件，返回官方 Files API 形状的响应。"""
        if len(data) > _MAX_FILE_BYTES:
            raise FileTooLargeError(
                "attachment exceeds 8 MiB",
                detail={"size_bytes": len(data), "limit": _MAX_FILE_BYTES},
            )
        if self._total_bytes() + len(data) > _MAX_TOTAL_BYTES:
            raise FileTooLargeError("attachment quota exceeded", detail={"limit": _MAX_TOTAL_BYTES})
        file_id = f"rdhf_{uuid4().hex[:16]}"
        safe_name = Path(filename or "attachment").name[:160] or "attachment"
        meta = {
            "id": file_id,
            "type": "file",
            "size_bytes": len(data),
            "created_at": datetime.now(UTC).isoformat(),
            "filename": safe_name,
            "mime_type": (mime_type or "application/octet-stream")[:120],
        }
        _atomic_write(self._root / f"{file_id}.bin", data)
        _atomic_write(
            self._root / f"{file_id}.json",
            json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        )
        return dict(meta)

    def delete(self, file_id: str) -> None:
        """删除附件与其元数据；不存在时静默。"""
        if not _valid_id(file_id):
            return
        for suffix in (".bin", ".json"):
            with contextlib.suppress(FileNotFoundError):
                (self._root / f"{file_id}{suffix}").unlink()

    def name_for(self, file_id: str) -> str:
        """附件显示名；查不到时返回 id（不抛异常，翻译层不该因为附件缺失失败）。"""
        meta = self.meta(file_id)
        return str(meta.get("filename") or file_id) if meta else file_id

    def meta(self, file_id: str) -> Mapping[str, object] | None:
        """元数据；不存在或不可读返回 ``None``。"""
        if not _valid_id(file_id):
            return None
        path = self._root / f"{file_id}.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return raw if isinstance(raw, dict) else None

    def text_excerpt(self, file_id: str, *, limit: int = _TEXT_EXCERPT_LIMIT) -> str | None:
        """文本类附件的可读片段；二进制附件返回 ``None``。"""
        meta = self.meta(file_id)
        if meta is None:
            return None
        name = str(meta.get("filename") or "")
        if Path(name).suffix.lower() not in _TEXT_SUFFIXES:
            return None
        try:
            raw = (self._root / f"{file_id}.bin").read_bytes()
        except OSError:
            return None
        text = raw.decode("utf-8", errors="replace")
        return text if len(text) <= limit else text[:limit] + "\n…（已截断）"

    def names(self, file_ids: list[str]) -> dict[str, str]:
        """批量解析显示名，供请求翻译使用。"""
        return {file_id: self.name_for(file_id) for file_id in file_ids}

    def _total_bytes(self) -> int:
        total = 0
        for path in self._root.glob("*.bin"):
            with contextlib.suppress(OSError):
                total += path.stat().st_size
        return total


def _valid_id(file_id: str) -> bool:
    return bool(file_id) and file_id.isascii() and file_id.replace("_", "").isalnum()


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".blob-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
