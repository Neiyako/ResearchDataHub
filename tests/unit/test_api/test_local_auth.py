"""本地 API Key 鉴权：外部程序必须带密钥，同源网页与健康检查放行。"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchdatahub.api.app import create_app
from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.api.local_auth import (
    KEY_FILENAME,
    ensure_local_api_key,
    load_local_api_key,
    rotate_local_api_key,
)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "rdh"


@pytest.fixture
def client(home: Path) -> TestClient:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(home))
    )
    return TestClient(create_app(context=context))


def test_key_is_generated_once_and_reused(home: Path) -> None:
    first = ensure_local_api_key(home)
    second = ensure_local_api_key(home)
    assert first == second
    assert first.startswith("rdh_")
    assert len(first) >= 40
    path = home / KEY_FILENAME
    assert path.is_file()
    if stat.S_IMODE(path.stat().st_mode) != 0o600:  # Windows 无 POSIX 权限位
        pytest.skip("platform does not expose POSIX permission bits")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_rotate_invalidates_previous_key(home: Path) -> None:
    old = ensure_local_api_key(home)
    new = rotate_local_api_key(home)
    assert new != old
    assert load_local_api_key(home) == new


def test_api_requires_key_for_external_clients(client: TestClient) -> None:
    denied = client.get("/api/providers")
    assert denied.status_code == 401
    assert denied.json()["error"]["code"] == "LOCAL_AUTH_REQUIRED"

    token = client.app.state.local_api_key  # type: ignore[attr-defined]
    allowed = client.get("/api/providers", headers={"x-rdh-key": token})
    assert allowed.status_code == 200

    bearer = client.get("/api/providers", headers={"authorization": f"Bearer {token}"})
    assert bearer.status_code == 200


def test_same_origin_browser_is_allowed(client: TestClient) -> None:
    response = client.get("/api/providers", headers={"sec-fetch-site": "same-origin"})
    assert response.status_code == 200


def test_cross_site_browser_is_denied(client: TestClient) -> None:
    response = client.get(
        "/api/providers",
        headers={"sec-fetch-site": "cross-site", "origin": "https://evil.example"},
    )
    assert response.status_code == 401


def test_health_stays_public(client: TestClient, home: Path) -> None:
    assert client.get("/api/health").status_code == 200
    assert (home / KEY_FILENAME).is_file()


def test_wrong_key_is_rejected(client: TestClient) -> None:
    response = client.get("/api/providers", headers={"x-rdh-key": "rdh_wrong"})
    assert response.status_code == 401


def test_disabling_requires_key_makes_local_app_usable(tmp_path: Path) -> None:
    context = build_context(
        AppSettings(config_path=Path("configs/defaults.yaml"), storage_root=str(tmp_path))
    )
    open_client = TestClient(create_app(context=context, require_local_key=False))
    assert open_client.get("/api/providers").status_code == 200
    assert not (tmp_path / KEY_FILENAME).exists()


def test_local_key_never_appears_in_responses(client: TestClient) -> None:
    """密钥只用于请求头；任何响应体都不得回显它。"""
    token = client.app.state.local_api_key  # type: ignore[attr-defined]
    payload = client.get("/api/health").text
    payload += client.get("/api/providers", headers={"x-rdh-key": token}).text
    payload += client.get("/api/sources/setup", headers={"x-rdh-key": token}).text
    assert token not in payload
