"""AI 凭据存储：优先系统钥匙串，退化时使用 0600 受限文件。

威胁模型（与指令 §2 安全要求对齐）
----------------------------------
* **浏览器永远拿不到明文**：API 层只返回 ``has_secret: bool`` 与引用类型。
* **日志不落明文**：本模块的 ``__repr__`` / 异常信息都只含 provider id。
* **计划不落明文**：:class:`~researchdatahub.studio.models.AIProviderConfig` 只存引用。
* **文件权限**：POSIX 下目录 ``0700``、文件 ``0600``；写入采用临时文件 + ``os.replace``，
  避免半写状态。Windows 不支持 POSIX 权限位，退化为依赖用户目录 ACL（如实记录）。

不使用 ``keyring`` 作为硬依赖：未安装时自动退化，行为可预测。
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Final, Protocol, runtime_checkable

from researchdatahub.studio.errors import SecretStoreError

__all__ = [
    "ChainedSecretStore",
    "FileSecretStore",
    "KeyringSecretStore",
    "SecretStore",
    "default_secret_store",
    "keyring_available",
    "ref_for",
]

_KEYRING_SERVICE: Final[str] = "researchdatahub"
_FILE_STORE_NAME: Final[str] = "secrets.json"


def ref_for(provider_id: str, *, backend: str = "keyring") -> str:
    """构造凭据引用。``backend`` 只能是 ``keyring`` 或 ``file``。"""
    if backend not in ("keyring", "file"):
        raise SecretStoreError(f"unknown secret backend {backend!r}")
    return f"{backend}:{provider_id}"


@runtime_checkable
class SecretStore(Protocol):
    """凭据存储的最小接口；实现必须线程安全。"""

    def get(self, ref: str) -> str | None:
        """读取明文密钥；不存在返回 ``None``（不抛异常，便于探测）。"""
        ...

    def set(self, ref: str, value: str) -> None:
        """写入或覆盖密钥。"""
        ...

    def delete(self, ref: str) -> None:
        """删除密钥（不存在时静默）。"""
        ...


def _split_ref(ref: str) -> tuple[str, str]:
    backend, _, name = ref.partition(":")
    if backend not in ("keyring", "file") or not name:
        raise SecretStoreError(
            "invalid secret reference", detail={"expected": "keyring:<id> or file:<id>"}
        )
    return backend, name


class KeyringSecretStore:
    """系统钥匙串（macOS Keychain / Secret Service / Windows Credential Locker）。"""

    def __init__(self, *, service: str = _KEYRING_SERVICE) -> None:
        try:
            import keyring  # type: ignore[import-not-found]  # 可选依赖
        except ImportError as exc:
            raise SecretStoreError(
                "keyring is not installed", detail={"hint": "pip install keyring"}
            ) from exc
        self._keyring = keyring
        self._service = service

    def get(self, ref: str) -> str | None:
        """从系统钥匙串读取密钥；不存在返回 ``None``。"""
        backend, name = _split_ref(ref)
        if backend != "keyring":
            raise SecretStoreError(f"KeyringSecretStore cannot handle {backend!r} refs")
        try:
            value = self._keyring.get_password(self._service, name)
            return None if value is None else str(value)
        except Exception as exc:  # pragma: no cover - 取决于系统钥匙串后端
            raise SecretStoreError("keyring read failed", detail={"reason": str(exc)}) from exc

    def set(self, ref: str, value: str) -> None:
        """写入系统钥匙串。"""
        backend, name = _split_ref(ref)
        if backend != "keyring":
            raise SecretStoreError(f"KeyringSecretStore cannot handle {backend!r} refs")
        if not value:
            raise SecretStoreError("secret value must not be empty")
        try:
            self._keyring.set_password(self._service, name, value)
        except Exception as exc:  # pragma: no cover
            raise SecretStoreError("keyring write failed", detail={"reason": str(exc)}) from exc

    def delete(self, ref: str) -> None:
        """从系统钥匙串删除密钥（不存在时静默）。"""
        backend, name = _split_ref(ref)
        if backend != "keyring":
            raise SecretStoreError(f"KeyringSecretStore cannot handle {backend!r} refs")
        try:
            self._keyring.delete_password(self._service, name)
        except Exception:  # pragma: no cover - 不存在时各后端抛不同异常
            return


class FileSecretStore:
    """受限权限的本地 JSON 文件。仅在没有可用钥匙串时使用。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """密钥文件路径（供权限检查与文档使用）。"""
        return self._path

    def _read(self) -> dict[str, str]:
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SecretStoreError(
                "cannot read secret file", detail={"path": str(self._path), "reason": str(exc)}
            ) from exc
        if not isinstance(raw, dict):
            raise SecretStoreError("secret file must contain a JSON object")
        return {str(key): str(value) for key, value in raw.items()}

    def _write(self, payload: Mapping[str, str]) -> None:
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            with contextlib.suppress(OSError):  # 文件系统不支持时如实忽略
                directory.chmod(0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".secrets-", dir=directory)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(dict(payload), handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "posix":
                tmp.chmod(stat.S_IRUSR | stat.S_IWUSR)
            os.replace(tmp, self._path)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            raise SecretStoreError(
                "cannot write secret file", detail={"path": str(self._path), "reason": str(exc)}
            ) from exc

    def get(self, ref: str) -> str | None:
        """从受限文件读取密钥。"""
        backend, name = _split_ref(ref)
        if backend != "file":
            raise SecretStoreError(f"FileSecretStore cannot handle {backend!r} refs")
        return self._read().get(name)

    def set(self, ref: str, value: str) -> None:
        """写入受限文件（原子替换，权限 0600）。"""
        backend, name = _split_ref(ref)
        if backend != "file":
            raise SecretStoreError(f"FileSecretStore cannot handle {backend!r} refs")
        if not value:
            raise SecretStoreError("secret value must not be empty")
        payload = self._read()
        payload[name] = value
        self._write(payload)

    def delete(self, ref: str) -> None:
        """从受限文件删除密钥。"""
        backend, name = _split_ref(ref)
        if backend != "file":
            raise SecretStoreError(f"FileSecretStore cannot handle {backend!r} refs")
        payload = self._read()
        if name in payload:
            del payload[name]
            self._write(payload)


class ChainedSecretStore:
    """按引用前缀分派，并支持 keyring → file 的**显式**退化。

    设计取舍：读时只走引用指定的后端，不做隐式跨后端查找——否则同一 provider
    换后端后可能读到旧值，产生"改了 key 还是旧 key"的幽灵问题。
    """

    def __init__(self, *, keyring_store: SecretStore | None, file_store: SecretStore) -> None:
        self._keyring = keyring_store
        self._file = file_store

    def get(self, ref: str) -> str | None:
        """按引用前缀分派读取；不做跨后端隐式回退。"""
        backend, _ = _split_ref(ref)
        if backend == "keyring":
            if self._keyring is None:
                return None
            return self._keyring.get(ref)
        return self._file.get(ref)

    def set(self, ref: str, value: str) -> None:
        """按引用前缀分派写入。"""
        backend, _ = _split_ref(ref)
        if backend == "keyring":
            if self._keyring is None:
                raise SecretStoreError(
                    "keyring backend requested but unavailable",
                    detail={"hint": "install keyring, or switch the provider to a file: reference"},
                )
            self._keyring.set(ref, value)
            return
        self._file.set(ref, value)

    def delete(self, ref: str) -> None:
        """按引用前缀分派删除。"""
        backend, _ = _split_ref(ref)
        if backend == "keyring":
            if self._keyring is not None:
                self._keyring.delete(ref)
            return
        self._file.delete(ref)


def keyring_available() -> bool:
    """``keyring`` 包是否可导入（不触发安装或网络）。"""
    import importlib.util

    try:
        return importlib.util.find_spec("keyring") is not None
    except (ImportError, ValueError):  # pragma: no cover - 损坏的环境
        return False


def default_secret_store(home: Path) -> SecretStore:
    """按环境选择后端：有 keyring 用它，否则用 ``<home>/ai/secrets.json``。

    Parameters
    ----------
    home:
        RDH 状态根（通常是 ``~/.rdh``）。
    """
    file_store = FileSecretStore(Path(home) / "ai" / _FILE_STORE_NAME)
    if keyring_available():
        try:
            keyring_store: SecretStore | None = KeyringSecretStore()
        except SecretStoreError:  # pragma: no cover - 装了但后端不可用
            keyring_store = None
    else:
        keyring_store = None
    return ChainedSecretStore(keyring_store=keyring_store, file_store=file_store)
