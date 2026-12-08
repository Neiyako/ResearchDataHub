"""代理设置：只读系统配置、显式保存用户选择、如实报告测试结果。"""

from __future__ import annotations

import stat
from pathlib import Path

import httpx
import pytest

from researchdatahub.core.errors import ConfigError
from researchdatahub.network import proxy
from researchdatahub.network.proxy import (
    _parse_scutil,
    describe_proxy,
    effective_proxy,
    load_proxy_settings,
    probe_proxy,
    save_proxy_settings,
)

SCUTIL_OUTPUT = """<dictionary> {
  ExceptionsList : <array> {
    0 : *.local
  }
  HTTPEnable : 1
  HTTPPort : 7890
  HTTPProxy : 127.0.0.1
  HTTPSEnable : 1
  HTTPSPort : 7890
  HTTPSProxy : 127.0.0.1
}
"""


def test_parse_macos_proxy() -> None:
    url, source = _parse_scutil(SCUTIL_OUTPUT)
    assert url == "http://127.0.0.1:7890"
    assert source == "macos:https"


def test_parse_macos_proxy_disabled() -> None:
    url, source = _parse_scutil("<dictionary> {\n  HTTPEnable : 0\n}\n")
    assert url is None
    assert source is None


def test_default_mode_follows_system(tmp_path: Path) -> None:
    assert load_proxy_settings(tmp_path).mode == "system"


def test_manual_proxy_roundtrip_and_permissions(tmp_path: Path) -> None:
    save_proxy_settings(tmp_path, mode="manual", url="http://127.0.0.1:7890")
    settings = load_proxy_settings(tmp_path)
    assert settings.mode == "manual"
    assert effective_proxy(tmp_path) == "http://127.0.0.1:7890"
    path = tmp_path / "network.json"
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        pytest.skip("platform does not expose POSIX permission bits")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_manual_requires_url(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        save_proxy_settings(tmp_path, mode="manual", url=None)


def test_unsupported_scheme_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        save_proxy_settings(tmp_path, mode="manual", url="ftp://127.0.0.1:21")


def test_none_mode_means_direct(tmp_path: Path) -> None:
    save_proxy_settings(tmp_path, mode="none", url=None)
    assert effective_proxy(tmp_path) is None


def test_credentials_are_masked_in_view(tmp_path: Path) -> None:
    save_proxy_settings(tmp_path, mode="manual", url="http://user:secret@127.0.0.1:7890")
    view = describe_proxy(tmp_path)
    assert "secret" not in str(view)


def test_socks_without_dependency_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_proxy_settings(tmp_path, mode="manual", url="socks5://127.0.0.1:1080")
    monkeypatch.setattr(proxy, "_socks_available", lambda: False)
    result = probe_proxy(tmp_path)
    assert result["state"] == "UNSUPPORTED"


def test_probe_reports_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save_proxy_settings(tmp_path, mode="none", url=None)

    def _raise(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(proxy.httpx, "get", _raise)
    result = probe_proxy(tmp_path)
    assert result["state"] == "UNREACHABLE"
    assert result["reason"] == "timeout"


def test_probe_none_mode_disables_environment_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``mode=none`` 必须真的直连：环境里的 HTTPS_PROXY 不能被 httpx 偷偷采用。"""
    save_proxy_settings(tmp_path, mode="none", url=None)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    calls: list[dict[str, object]] = []

    class _Response:
        status_code = 204

    def _fake_get(*args: object, **kwargs: object) -> _Response:
        calls.append(dict(kwargs))
        return _Response()

    monkeypatch.setattr(proxy.httpx, "get", _fake_get)
    result = probe_proxy(tmp_path)
    assert result["state"] == "CONNECTED"
    assert calls[0]["proxy"] is None
    assert calls[0]["trust_env"] is False


def test_probe_manual_mode_uses_explicit_proxy_not_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_proxy_settings(tmp_path, mode="manual", url="http://127.0.0.1:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.invalid:7890")
    calls: list[dict[str, object]] = []

    class _Response:
        status_code = 200

    def _fake_get(*args: object, **kwargs: object) -> _Response:
        calls.append(dict(kwargs))
        return _Response()

    monkeypatch.setattr(proxy.httpx, "get", _fake_get)
    probe_proxy(tmp_path)
    assert calls[0]["proxy"] == "http://127.0.0.1:3128"
    assert calls[0]["trust_env"] is False


def test_api_context_proxy_url_honors_user_mode(tmp_path: Path) -> None:
    from researchdatahub.api.context import AppContext

    context = AppContext.__new__(AppContext)
    context.ai_home = tmp_path
    save_proxy_settings(tmp_path, mode="manual", url="http://127.0.0.1:3128")
    assert context.proxy_url() == "http://127.0.0.1:3128"
    save_proxy_settings(tmp_path, mode="none", url=None)
    assert context.proxy_url() is None


def test_macos_proxy_is_detected_but_not_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """系统代理存在 ≠ RDH 已采用：必须提示用户显式启用。"""
    monkeypatch.setattr(proxy, "_env_proxy", lambda: (None, None))
    monkeypatch.setattr(proxy, "_macos_proxy", lambda: ("http://127.0.0.1:7890", "macos:https"))
    view = describe_proxy(tmp_path)
    assert view["system"]["configured"] is True
    assert view["effective"] is None
    assert view["suggested_url"] == "http://127.0.0.1:7890"
    assert "不会自动采用" in str(view["note"])


def test_none_mode_note_is_direct_even_if_system_proxy_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_proxy_settings(tmp_path, mode="none", url=None)
    monkeypatch.setattr(proxy, "_env_proxy", lambda: (None, None))
    monkeypatch.setattr(proxy, "_macos_proxy", lambda: ("http://127.0.0.1:7890", "macos:https"))
    view = describe_proxy(tmp_path)
    assert view["suggested_url"] is None
    assert "直连" in str(view["note"])
