"""AI Provider 预置目录：厂商官方地址 + 模型发现方式，**不含任何模型 ID**。

为什么不做"一键写好模型名"
--------------------------
厂商模型名变化很快，任何写死的清单都会在几周内变成错误推荐。这里只保存
官方 base_url 与协议，模型由运行时 ``GET /models`` 取得；取不到就让用户按
文档手填。这样界面上永远不出现"推荐了一个不存在的模型"。

目录数据在 ``ai_providers.yaml``（随包分发），普通用户无需编辑。
"""

from __future__ import annotations

from importlib import resources
from typing import Final

import yaml
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator

from researchdatahub.studio.errors import StudioError
from researchdatahub.studio.models import ProviderProtocol

__all__ = [
    "PresetCatalogError",
    "ProviderPreset",
    "UnknownPresetError",
    "get_preset",
    "load_presets",
]

_FILE_NAME: Final[str] = "ai_providers.yaml"


class PresetCatalogError(StudioError):
    """预置目录缺失或格式非法（本机配置问题，不是网络问题）。"""

    default_code = "PRESET_CATALOG_INVALID"


class UnknownPresetError(StudioError):
    """请求的预置 ID 不在目录里。"""

    default_code = "PRESET_UNKNOWN"


class ProviderPreset(BaseModel):
    """一条预置配置。``model_listing`` 为真表示已验证 ``GET /models`` 可用。

    ``capabilities`` 是**目录声明**的能力（按厂商官方文档在 ``last_verified_at``
    核对过）；没有声明的能力保持保守的 ``UNKNOWN``，界面不能当成可用。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    preset_id: str = Field(
        validation_alias=AliasChoices("preset_id", "id"),
        pattern=r"^[a-z0-9][a-z0-9._-]*$",
        max_length=63,
    )
    label: str = Field(min_length=1, max_length=128)
    protocol: ProviderProtocol
    base_url: str = Field(min_length=8, max_length=512)
    model_listing: bool = True
    key_url: str = Field(min_length=8, max_length=512)
    docs_url: str = Field(min_length=8, max_length=512)
    notes: str | None = Field(default=None, max_length=512)
    capabilities: dict[str, str] = Field(default_factory=dict)
    last_verified_at: str | None = Field(default=None, max_length=32)
    console_url: str | None = Field(default=None, max_length=512)

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must be http(s)")
        return value.rstrip("/")

    @field_validator("key_url", "docs_url")
    @classmethod
    def _https_url(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("documentation links must be https")
        return value

    @field_validator("console_url")
    @classmethod
    def _optional_https_url(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("https://"):
            raise ValueError("console link must be https")
        return value

    def to_public(self) -> dict[str, object]:
        """浏览器视图（本来就没有秘密，显式列字段避免将来误加字段）。"""
        return {
            "preset_id": self.preset_id,
            "label": self.label,
            "protocol": self.protocol.value,
            "base_url": self.base_url,
            "model_listing": self.model_listing,
            "key_url": self.key_url,
            "docs_url": self.docs_url,
            "console_url": self.console_url,
            "notes": self.notes,
            "capabilities": dict(self.capabilities),
            "last_verified_at": self.last_verified_at,
        }


class _Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(ge=1)
    providers: tuple[ProviderPreset, ...]


def _read_catalog() -> _Catalog:
    try:
        text = resources.files("researchdatahub.studio").joinpath(_FILE_NAME).read_text("utf-8")
    except (OSError, ModuleNotFoundError) as exc:
        raise PresetCatalogError(
            "provider preset catalog is missing",
            detail={"file": _FILE_NAME, "reason": str(exc)},
        ) from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PresetCatalogError(
            "provider preset catalog is not valid YAML",
            detail={"file": _FILE_NAME, "reason": str(exc)},
        ) from exc
    try:
        catalog = _Catalog.model_validate(raw)
    except ValidationError as exc:
        raise PresetCatalogError(
            "provider preset catalog is invalid",
            detail={"file": _FILE_NAME, "errors": exc.errors()[:3]},
        ) from exc
    seen: set[str] = set()
    for preset in catalog.providers:
        if preset.preset_id in seen:
            raise PresetCatalogError(
                "duplicate preset id in catalog", detail={"preset_id": preset.preset_id}
            )
        seen.add(preset.preset_id)
    return catalog


def load_presets() -> tuple[ProviderPreset, ...]:
    """按目录顺序返回全部预置（顺序即界面推荐顺序）。"""
    return _read_catalog().providers


def get_preset(preset_id: str) -> ProviderPreset:
    """按 ID 取预置；不存在抛 :class:`UnknownPresetError`。"""
    for preset in load_presets():
        if preset.preset_id == preset_id:
            return preset
    raise UnknownPresetError(f"unknown provider preset {preset_id!r}")
