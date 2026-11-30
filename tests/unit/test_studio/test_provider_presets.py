"""Stage 1：AI Provider 预置目录与默认 Provider。

这些测试只验证**本地事实**：目录能被解析、地址是 HTTPS、没有把模型 ID 写死、
默认 Provider 能设置/清除、HTTP 响应里没有密钥。真实厂商调用不在默认套件里。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.studio.errors import AIProviderError
from researchdatahub.studio.presets import UnknownPresetError, get_preset, load_presets
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.secrets import FileSecretStore

SENTINEL = "sk-preset-sentinel-246810"

# “模型 ID 形状”：带连字符的字母数字串，例如 deepseek-chat / glm-4-flash。
_MODEL_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)+$")
_MODELISH_WORDS = {
    "openai-compatible",
    "anthropic-compatible",
    "api",
    "v1",
    "paas",
    "compatible-mode",
}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path / "rdh"))
    )
    return TestClient(create_app(context=context, require_local_key=False))


def test_catalog_covers_required_vendors() -> None:
    presets = load_presets()
    ids = {preset.preset_id for preset in presets}
    assert {
        "openai",
        "anthropic",
        "deepseek",
        "zhipu",
        "moonshot",
        "dashscope",
        "siliconflow",
    } <= ids


def test_catalog_uses_https_and_well_known_base_urls() -> None:
    for preset in load_presets():
        assert preset.base_url.startswith("https://")
        assert preset.key_url.startswith("https://")
        assert not preset.base_url.endswith("/")
    # Anthropic 客户端自己补 /v1/messages，base_url 不能再带 /v1
    assert get_preset("anthropic").base_url == "https://api.anthropic.com"
    assert get_preset("anthropic").protocol.value == "anthropic-compatible"


def test_catalog_does_not_pin_model_ids() -> None:
    """模型 ID 会过时；目录里只允许地址与元数据，不允许模型名。"""
    for preset in load_presets():
        for field, value in preset.to_public().items():
            if not isinstance(value, str) or field in {"label", "notes", "protocol"}:
                continue
            assert not _MODEL_ID_PATTERN.match(value), f"{preset.preset_id}.{field} pins a model"
            assert value not in _MODELISH_WORDS


def test_unknown_preset_is_reported() -> None:
    with pytest.raises(UnknownPresetError):
        get_preset("no-such-vendor")


def test_default_provider_lifecycle(tmp_path: Path) -> None:
    store = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "secrets.json"))
    store.create(
        provider_id="deepseek",
        label="DeepSeek",
        protocol="openai-compatible",
        base_url="https://api.deepseek.com",
        default_model="m",
        api_key="sk-test",
    )
    assert store.get_default() is None
    store.set_default("deepseek")
    assert store.get_default() == "deepseek"

    store.delete("deepseek")
    assert store.get_default() is None


def test_default_provider_must_exist(tmp_path: Path) -> None:
    store = ProviderStore(tmp_path, secrets=FileSecretStore(tmp_path / "secrets.json"))
    with pytest.raises(AIProviderError):
        store.set_default("ghost")


def test_presets_endpoint_exposes_no_secret(client: TestClient) -> None:
    response = client.get("/api/providers/presets")
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["presets"]) >= 7
    # key_url 里出现 "api_keys" 是文档链接，不是凭据字段
    assert '"api_key"' not in response.text
    assert SENTINEL not in response.text
    assert body["presets"][0]["model_listing"] is True


def test_create_from_preset_sets_first_provider_as_default(client: TestClient) -> None:
    created = client.post(
        "/api/providers/from-preset",
        json={
            "preset_id": "deepseek",
            "api_key": SENTINEL,
            "model": "whatever-the-model-endpoint-returned",
        },
    )
    assert created.status_code == 201, created.text
    assert SENTINEL not in created.text
    assert created.json()["has_secret"] is True
    assert created.json()["base_url"] == "https://api.deepseek.com"

    listed = client.get("/api/providers").json()
    assert listed["default_provider_id"] == "deepseek"
    assert SENTINEL not in client.get("/api/providers").text


def test_unknown_preset_returns_structured_error(client: TestClient) -> None:
    response = client.post(
        "/api/providers/from-preset",
        json={"preset_id": "ghost", "api_key": SENTINEL, "model": "m"},
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "PRESET_UNKNOWN"
    assert SENTINEL not in response.text


def test_set_default_provider_endpoint(client: TestClient) -> None:
    for provider_id in ("deepseek", "moonshot"):
        created = client.post(
            "/api/providers/from-preset",
            json={"preset_id": provider_id, "api_key": SENTINEL, "model": "m"},
        )
        assert created.status_code == 201, created.text

    response = client.put("/api/providers/default", json={"provider_id": "moonshot"})
    assert response.status_code == 200
    assert response.json()["default_provider_id"] == "moonshot"
