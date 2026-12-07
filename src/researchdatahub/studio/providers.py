"""AI Provider 管理：配置的增删改查、模型清单与凭据绑定。

边界
----
* 本模块**不做任何网络调用**；连通性测试在 :mod:`researchdatahub.studio.llm`。
* 明文密钥只在本模块与 ``llm`` 之间的内存里出现，落库只落引用（``keyring:`` / ``file:``）。
* 删除 provider 时连带删除其密钥，避免"配置没了、钥匙还在"的残留。
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from pydantic import ValidationError

from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.models import AIProviderConfig, ProviderProtocol
from researchdatahub.studio.secrets import (
    ChainedSecretStore,
    FileSecretStore,
    SecretStore,
    keyring_available,
    ref_for,
)

__all__ = ["ProviderStore", "preferred_secret_backend"]

_FILE_NAME: Final[str] = "providers.json"
_PREFS_NAME: Final[str] = "preferences.json"


def preferred_secret_backend() -> str:
    """默认后端：系统钥匙串可用则 ``keyring``，否则受限文件。"""
    return "keyring" if keyring_available() else "file"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _atomic_write_json(path: Path, payload: object) -> None:
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):  # pragma: no cover - 平台不支持权限位
            directory.chmod(0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".providers-", dir=directory)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise AIProviderError(
            "cannot write provider config", detail={"path": str(path), "reason": str(exc)}
        ) from exc


class ProviderStore:
    """``<home>/ai/providers.json`` 的读写与凭据绑定。

    Parameters
    ----------
    home:
        RDH 状态根（通常是 ``~/.rdh``）。
    secrets:
        凭据存储；API 层注入 :func:`~researchdatahub.studio.secrets.default_secret_store`，
        测试注入 :class:`~researchdatahub.studio.secrets.FileSecretStore`。
    clock:
        可注入时钟，便于确定性测试。
    """

    def __init__(
        self,
        home: Path,
        *,
        secrets: SecretStore,
        clock: Any = None,
    ) -> None:
        self._path = Path(home) / "ai" / _FILE_NAME
        self._prefs_path = Path(home) / "ai" / _PREFS_NAME
        self._secrets = secrets
        self._clock = clock or _utc_now

    def _preferred_backend(self) -> str:
        """按**注入的**存储能力选择引用前缀，而不是只看系统是否装了 keyring。"""
        preferred = preferred_secret_backend()
        if preferred != "keyring":
            return preferred
        if isinstance(self._secrets, FileSecretStore):
            return "file"
        if isinstance(self._secrets, ChainedSecretStore) and self._secrets._keyring is None:
            return "file"
        return preferred

    @property
    def path(self) -> Path:
        """配置文件路径。"""
        return self._path

    # -- 读取 ------------------------------------------------------------ #
    def _load_raw(self) -> list[dict[str, object]]:
        if not self._path.exists():
            return []
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AIProviderError(
                "cannot read provider config",
                detail={"path": str(self._path), "reason": str(exc)},
            ) from exc
        if not isinstance(raw, list):
            raise AIProviderError("provider config must be a JSON array")
        return [item for item in raw if isinstance(item, dict)]

    def list_all(self) -> list[AIProviderConfig]:
        """全部 provider（按 ``provider_id`` 排序），不包含任何密钥。"""
        configs: list[AIProviderConfig] = []
        for item in self._load_raw():
            try:
                configs.append(AIProviderConfig.model_validate(item))
            except ValidationError as exc:
                raise AIProviderError(
                    "invalid provider entry in config file",
                    detail={"provider_id": item.get("provider_id"), "reason": exc.errors()[:1]},
                ) from exc
        return sorted(configs, key=lambda config: config.provider_id)

    def get(self, provider_id: str) -> AIProviderConfig:
        """按 ID 读取；不存在抛 :class:`AIProviderError`。"""
        for config in self.list_all():
            if config.provider_id == provider_id:
                return config
        raise AIProviderError(f"provider {provider_id!r} not found")

    def has_secret(self, provider_id: str) -> bool:
        """是否已保存密钥（只返回布尔，绝不返回值）。"""
        config = self.get(provider_id)
        if config.api_key_ref is None:
            return False
        try:
            return bool(self._secrets.get(config.api_key_ref))
        except Exception:  # pragma: no cover - 钥匙串异常按"没有"处理
            return False

    def resolve_secret(self, provider_id: str) -> str:
        """取出明文密钥供 LLM 客户端使用；只在内存里存在，禁止进入日志/响应。"""
        config = self.get(provider_id)
        if config.api_key_ref is None:
            raise AIProviderError(
                f"provider {provider_id!r} has no credential reference",
                detail={"hint": "先在 Provider 设置中保存 API Key"},
            )
        secret = self._secrets.get(config.api_key_ref)
        if not secret:
            raise AIProviderError(
                f"provider {provider_id!r} has no stored secret",
                detail={"hint": "重新输入 API Key 并保存"},
            )
        return secret

    # -- 写入 ------------------------------------------------------------ #
    def create(
        self,
        *,
        provider_id: str,
        label: str,
        protocol: ProviderProtocol | str,
        base_url: str,
        default_model: str,
        models: list[str] | None = None,
        api_key: str | None = None,
        timeout_seconds: float = 60.0,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        supports_temperature: bool = True,
    ) -> AIProviderConfig:
        """新增 provider。``api_key`` 只为当前调用持有，不写入配置文件。"""
        if any(config.provider_id == provider_id for config in self.list_all()):
            raise AIProviderError(f"provider {provider_id!r} already exists")
        now = self._clock()
        backend = self._preferred_backend()
        api_key_ref = ref_for(provider_id, backend=backend) if api_key else None
        config = AIProviderConfig(
            provider_id=provider_id,
            label=label,
            protocol=ProviderProtocol(protocol),
            base_url=base_url,
            default_model=default_model,
            models=models or [default_model],
            api_key_ref=api_key_ref,
            timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            supports_temperature=supports_temperature,
            created_at=now,
            updated_at=now,
        )
        if api_key:
            self._secrets.set(api_key_ref, api_key)  # type: ignore[arg-type]
        self._persist([*self.list_all(), config])
        return config

    def update(
        self,
        provider_id: str,
        *,
        label: str | None = None,
        base_url: str | None = None,
        default_model: str | None = None,
        models: list[str] | None = None,
        api_key: str | None = None,
        clear_api_key: bool = False,
        timeout_seconds: float | None = None,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        supports_temperature: bool | None = None,
        clear_temperature: bool = False,
    ) -> AIProviderConfig:
        """修改 provider。``api_key=None`` 表示"不变"，空串表示"清除"。"""
        if api_key is not None and clear_api_key:
            raise AIProviderError("api_key and clear_api_key are mutually exclusive")
        configs = self.list_all()
        current = self.get(provider_id)
        api_key_ref = current.api_key_ref

        if clear_api_key or api_key == "":
            if api_key_ref is not None:
                self._secrets.delete(api_key_ref)
            api_key_ref = None
        elif api_key is not None:
            if api_key_ref is None:
                api_key_ref = ref_for(provider_id, backend=self._preferred_backend())
            self._secrets.set(api_key_ref, api_key)

        payload = current.model_dump()
        payload.update(
            {
                "label": label if label is not None else current.label,
                "base_url": base_url if base_url is not None else current.base_url,
                "default_model": (
                    default_model if default_model is not None else current.default_model
                ),
                "models": models if models is not None else current.models,
                "api_key_ref": api_key_ref,
                "timeout_seconds": (
                    timeout_seconds if timeout_seconds is not None else current.timeout_seconds
                ),
                "max_output_tokens": (
                    max_output_tokens
                    if max_output_tokens is not None
                    else current.max_output_tokens
                ),
                "temperature": (
                    None
                    if clear_temperature
                    else (temperature if temperature is not None else current.temperature)
                ),
                "supports_temperature": (
                    supports_temperature
                    if supports_temperature is not None
                    else current.supports_temperature
                ),
                "updated_at": self._clock(),
            }
        )
        updated = AIProviderConfig.model_validate(payload)
        self._persist([updated if item.provider_id == provider_id else item for item in configs])
        return updated

    def delete(self, provider_id: str) -> None:
        """删除 provider 及其密钥；若它是默认 Provider 则一并清除默认设置。"""
        current = self.get(provider_id)
        if current.api_key_ref is not None:
            self._secrets.delete(current.api_key_ref)
        self._persist([item for item in self.list_all() if item.provider_id != provider_id])
        if self.get_default() == provider_id:
            self.set_default(None)

    # -- 默认 Provider --------------------------------------------------- #
    def get_default(self) -> str | None:
        """默认 Planner Provider 的 ID；未设置或已被删除时返回 ``None``。"""
        if not self._prefs_path.exists():
            return None
        try:
            payload = json.loads(self._prefs_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        candidate = payload.get("default_provider_id") if isinstance(payload, dict) else None
        if not isinstance(candidate, str):
            return None
        return candidate if any(c.provider_id == candidate for c in self.list_all()) else None

    def set_default(self, provider_id: str | None) -> str | None:
        """设置或清除默认 Provider（``None`` 表示清除）。"""
        if provider_id is not None:
            self.get(provider_id)  # 不存在则抛错
        _atomic_write_json(
            self._prefs_path,
            {"default_provider_id": provider_id} if provider_id else {},
        )
        return provider_id

    def _persist(self, configs: list[AIProviderConfig]) -> None:
        ordered: list[AIProviderConfig] = sorted(configs, key=lambda config: config.provider_id)
        _atomic_write_json(self._path, [config.to_json_dict() for config in ordered])


def public_view(config: AIProviderConfig, *, has_secret: bool) -> Mapping[str, object]:
    """浏览器可见的 provider 视图：绝不含密钥或密钥引用明文。"""
    payload = config.to_json_dict()
    payload["credential_backend"] = (
        config.api_key_ref.split(":", 1)[0] if config.api_key_ref else None
    )
    payload.pop("api_key_ref", None)
    payload["has_secret"] = has_secret
    return payload
