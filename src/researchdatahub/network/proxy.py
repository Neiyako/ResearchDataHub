"""网络代理：读取系统代理、保存用户选择、真实测试代理链路。

边界
----
* **只读系统配置**（环境变量、macOS ``scutil --proxy``），不修改系统网络设置。
* 区分四件事：系统是否配置代理 / RDH 是否采用 / 代理能否到达目标 / 数据源能否下载。
  代理存在 ≠ 网络正常。
* SOCKS5 需要 ``httpx[socks]``；未安装时如实报 ``UNSUPPORTED``，不假装测试成功。
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Final, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from researchdatahub.core.errors import ConfigError

__all__ = [
    "ProxySettings",
    "describe_proxy",
    "effective_proxy",
    "load_proxy_settings",
    "probe_proxy",
    "save_proxy_settings",
]

_FILE_NAME: Final[str] = "network.json"
Mode = Literal["system", "manual", "none"]

_SCUTIL_RE = re.compile(r"^\s*(HTTP|HTTPS|SOCKS)(Enable|Proxy|Port)\s*:\s*(\S+)\s*$")


class ProxySettings:
    """``mode=manual`` 时用 ``url``；``system`` 时跟随系统；``none`` 显式直连。"""

    def __init__(self, mode: Mode = "system", url: str | None = None) -> None:
        self.mode: Mode = mode
        self.url = url

    def to_dict(self) -> dict[str, object]:
        """可序列化视图（含账号信息的代理 URL 会被脱敏）。"""
        return {"mode": self.mode, "url": sanitize_proxy_url(self.url)}


def sanitize_proxy_url(url: str | None) -> str | None:
    """去掉 ``user:pass@``，避免把代理口令写进界面或日志。"""
    if not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit((parts.scheme, f"{host}{port}", parts.path, "", ""))


def _settings_path(home: Path) -> Path:
    return Path(home) / _FILE_NAME


def load_proxy_settings(home: Path) -> ProxySettings:
    """读取用户选择；文件不存在视为 ``system``。"""
    path = _settings_path(home)
    if not path.is_file():
        return ProxySettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(
            "cannot read network settings", detail={"path": str(path), "reason": str(exc)}
        ) from exc
    mode = payload.get("mode", "system")
    if mode not in {"system", "manual", "none"}:
        raise ConfigError("invalid proxy mode", detail={"mode": mode})
    url = payload.get("url")
    return ProxySettings(mode=mode, url=str(url) if url else None)


def save_proxy_settings(home: Path, *, mode: Mode, url: str | None) -> ProxySettings:
    """保存代理选择（0600）；``manual`` 必须给出 http(s) 或 socks5 URL。"""
    if mode == "manual":
        if not url:
            raise ConfigError("manual proxy mode requires a url")
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https", "socks5", "socks5h"}:
            raise ConfigError("unsupported proxy scheme", detail={"scheme": parts.scheme})
        if not parts.hostname:
            raise ConfigError("proxy url has no host")
    directory = Path(home)
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".network-", dir=directory)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                ProxySettings(mode=mode, url=url if mode == "manual" else None).to_dict(),
                handle,
                ensure_ascii=False,
                indent=2,
            )
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, _settings_path(home))
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ConfigError(
            "cannot write network settings",
            detail={"path": str(_settings_path(home)), "reason": str(exc)},
        ) from exc
    return load_proxy_settings(home)


def _env_proxy() -> tuple[str | None, str | None]:
    names = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
    for name in names:
        value = os.environ.get(name)
        if value:
            return value, f"env:{name}"
    return None, None


def _macos_proxy() -> tuple[str | None, str | None]:
    if platform.system() != "Darwin":
        return None, None
    try:
        completed = subprocess.run(
            ["scutil", "--proxy"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    if completed.returncode != 0:
        return None, None
    return _parse_scutil(completed.stdout)


def _parse_scutil(text: str) -> tuple[str | None, str | None]:
    entries: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        match = _SCUTIL_RE.match(line)
        if not match:
            continue
        kind, field, value = match.groups()
        entries.setdefault(kind, {})[field] = value
    for kind, scheme in (("HTTPS", "http"), ("HTTP", "http"), ("SOCKS", "socks5")):
        item = entries.get(kind, {})
        if item.get("Enable") == "1" and item.get("Proxy") and item.get("Port"):
            return f"{scheme}://{item['Proxy']}:{item['Port']}", f"macos:{kind.lower()}"
    return None, None


def system_proxy() -> dict[str, object]:
    """系统里**存在**的代理（不代表 RDH 或数据源会使用它）。"""
    url, source = _env_proxy()
    if url is None:
        url, source = _macos_proxy()
    return {
        "configured": url is not None,
        "url": sanitize_proxy_url(url),
        "source": source,
        "platform": platform.system(),
    }


def effective_proxy(home: Path) -> str | None:
    """RDH **实际会使用**的代理；``None`` 表示直连。

    * ``manual``：使用用户填写的地址（探测与测试会显式传入）；
    * ``system``：只采用**环境变量**（httpx 默认 ``trust_env=True`` 会自动读取）。
      macOS 的「系统设置 → 代理」不会被 httpx 自动采用，因此不能算"已生效"——
      界面会提示用户点一下「使用该代理」，把它变成 ``manual``。
    """
    settings = load_proxy_settings(home)
    if settings.mode == "none":
        return None
    if settings.mode == "manual":
        return settings.url
    url, _ = _env_proxy()
    return url


def describe_proxy(home: Path) -> dict[str, object]:
    """给界面用的完整视图：系统事实 + 用户选择 + 实际生效值（三层分开）。"""
    settings = load_proxy_settings(home)
    system = system_proxy()
    effective = effective_proxy(home)
    system_url = system.get("url")
    detected_not_applied = bool(system["configured"]) and not effective
    if settings.mode == "none":
        note = "当前为直连（不使用代理）；系统代理即使存在也不会被采用。"
        detected_not_applied = False
    elif effective:
        note = "代理已启用；「测试代理链路」会验证它是否真的可达。"
    elif detected_not_applied:
        note = (
            "检测到系统代理，但 RDH 不会自动采用 macOS 系统设置里的代理；"
            "点「使用该代理」把它写入手动配置后才会生效。"
        )
    else:
        note = "未检测到系统代理；如需代理请手动填写。"
    return {
        "mode": settings.mode,
        "manual_url": sanitize_proxy_url(settings.url),
        "system": system,
        "effective": sanitize_proxy_url(effective),
        "suggested_url": system_url if detected_not_applied else None,
        "socks_support": _socks_available(),
        "note": note,
    }


def _socks_available() -> bool:
    return importlib.util.find_spec("socksio") is not None


def probe_proxy(
    home: Path, *, target: str = "https://gdex.ucar.edu/", timeout: float = 8.0
) -> dict[str, object]:
    """用**当前生效的代理**请求目标；只报可达性与耗时，不返回响应正文。

    如果生效代理是 SOCKS 且缺少依赖，返回 ``UNSUPPORTED``——这不是"失败"，
    而是"本机没有测试该协议所需组件"。
    """
    proxy = effective_proxy(home)
    if proxy and proxy.startswith("socks") and not _socks_available():
        return {
            "state": "UNSUPPORTED",
            "reason": "SOCKS proxy requires httpx[socks]",
            "latency_ms": None,
            "http_status": None,
        }
    started = time.monotonic()
    try:
        response = httpx.get(
            target,
            timeout=timeout,
            proxy=proxy,
            # 显式代理已在 ``proxy`` 里；禁止 httpx 再叠加环境代理，
            # 否则 ``mode=none`` 仍会走 HTTPS_PROXY，探测结果与实际策略不一致。
            trust_env=False,
            follow_redirects=True,
            headers={"user-agent": "ResearchDataHub-proxy-probe/2.0"},
        )
    except httpx.TimeoutException:
        return _failure("timeout", started)
    except httpx.HTTPError as exc:
        return _failure(type(exc).__name__, started)
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    return {
        "state": "SLOW" if latency_ms > 3000 else "CONNECTED",
        "reason": None,
        "latency_ms": latency_ms,
        "http_status": response.status_code,
        "via_proxy": bool(proxy),
        "target": target,
    }


def _failure(reason: str, started: float) -> dict[str, object]:
    return {
        "state": "UNREACHABLE",
        "reason": reason,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "http_status": None,
    }
