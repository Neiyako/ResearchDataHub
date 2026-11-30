"""凭据与 Provider：明文不得出现在配置文件、日志或 HTTP 响应里。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from researchdatahub.studio.errors import AIProviderError, SecretStoreError
from researchdatahub.studio.providers import ProviderStore, public_view
from researchdatahub.studio.secrets import (
    ChainedSecretStore,
    FileSecretStore,
    ref_for,
)

SENTINEL = "sk-sentinel-do-not-leak-123456"


@pytest.fixture
def file_store(tmp_path: Path) -> FileSecretStore:
    return FileSecretStore(tmp_path / "ai" / "secrets.json")


def test_file_store_roundtrip_and_permissions(tmp_path: Path, file_store: FileSecretStore) -> None:
    ref = ref_for("demo", backend="file")
    file_store.set(ref, SENTINEL)
    assert file_store.get(ref) == SENTINEL
    if os.name == "posix":
        assert oct(file_store.path.stat().st_mode & 0o777) == oct(0o600)
    file_store.delete(ref)
    assert file_store.get(ref) is None


def test_invalid_reference_rejected(file_store: FileSecretStore) -> None:
    with pytest.raises(SecretStoreError):
        file_store.get("plaintext:demo")
    with pytest.raises(SecretStoreError):
        file_store.set("keyring:demo", SENTINEL)


def test_chain_dispatches_by_reference(tmp_path: Path) -> None:
    file_store = FileSecretStore(tmp_path / "secrets.json")
    chain = ChainedSecretStore(keyring_store=None, file_store=file_store)
    with pytest.raises(SecretStoreError):
        chain.set(ref_for("demo", backend="keyring"), SENTINEL)
    assert chain.get(ref_for("demo", backend="keyring")) is None
    chain.set(ref_for("demo", backend="file"), SENTINEL)
    assert chain.get(ref_for("demo", backend="file")) == SENTINEL


def test_provider_config_never_contains_plaintext(
    tmp_path: Path, file_store: FileSecretStore
) -> None:
    store = ProviderStore(tmp_path, secrets=file_store)
    config = store.create(
        provider_id="demo",
        label="Demo",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="demo-model",
        api_key=SENTINEL,
    )
    raw = Path(store.path).read_text(encoding="utf-8")
    assert SENTINEL not in raw
    assert config.api_key_ref is not None
    assert SENTINEL not in json.dumps(config.to_json_dict())

    view = dict(public_view(config, has_secret=store.has_secret("demo")))
    assert SENTINEL not in json.dumps(view)
    assert "api_key_ref" not in view
    assert view["has_secret"] is True
    assert view["credential_backend"] in ("keyring", "file")


def test_provider_resolves_secret_only_in_memory(
    tmp_path: Path, file_store: FileSecretStore
) -> None:
    store = ProviderStore(tmp_path, secrets=file_store)
    store.create(
        provider_id="demo",
        label="Demo",
        protocol="openai-compatible",
        base_url="https://example.invalid/v1",
        default_model="demo-model",
        api_key=SENTINEL,
    )
    assert store.resolve_secret("demo") == SENTINEL

    store.update("demo", clear_api_key=True)
    assert store.has_secret("demo") is False
    with pytest.raises(AIProviderError):
        store.resolve_secret("demo")


def test_delete_provider_removes_secret(tmp_path: Path, file_store: FileSecretStore) -> None:
    store = ProviderStore(tmp_path, secrets=file_store)
    config = store.create(
        provider_id="demo",
        label="Demo",
        protocol="anthropic-compatible",
        base_url="https://example.invalid",
        default_model="demo-model",
        api_key=SENTINEL,
    )
    ref = config.api_key_ref
    assert ref is not None
    assert file_store.get(ref) == SENTINEL
    store.delete("demo")
    assert file_store.get(ref) is None
    assert store.list_all() == []
