"""运行环境快照：Agent 在动手前必须知道"实际跑的是哪份代码、哪个库"。

真实事故（2026-11-30）：Agent 按 worktree 源码推断行为，实际 CLI 执行的是安装版
site-packages，导致拆分粒度与 probe 行为判断全错。因此这里明确报告：

* 包版本、包路径、安装形态（worktree / source-checkout / site-packages）；
* SQLite schema 版本与数据库位置；
* 数据源配置（只报凭证**名称**，绝不返回值）；
* 存储根与剩余空间；
* DBAS 是否配置（只回答状态，不读取配置内容）。
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Final

from researchdatahub import __version__
from researchdatahub.core.models import MODELS_VERSION
from researchdatahub.enablement.runtime import AgentRuntime

__all__ = ["inspect_environment", "install_mode"]

_OPTIONAL_MODULES: Final[tuple[str, ...]] = (
    "researchdatahub.environment",
    "researchdatahub.providers",
    "researchdatahub.network",
    "researchdatahub.studio",
    "researchdatahub.integrations",
    "researchdatahub.api",
)


def install_mode() -> dict[str, Any]:
    """判断当前导入的包来自哪里（worktree / 源码目录 / 已安装）。"""
    import researchdatahub

    package_path = Path(researchdatahub.__file__).resolve()
    text = str(package_path)
    if ".claude/worktrees/" in text or ".claude\\worktrees\\" in text:
        mode = "worktree"
    elif "site-packages" in text or "dist-packages" in text:
        mode = "site-packages"
    else:
        mode = "source-checkout"
    return {
        "package_version": __version__,
        "package_path": text,
        "install_mode": mode,
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "models_version": MODELS_VERSION,
    }


def inspect_environment(runtime: AgentRuntime) -> dict[str, Any]:
    """返回结构化环境快照（不发起网络请求，不输出凭证值）。"""
    warnings: list[str] = []
    storage = _storage_status(runtime.storage_root)
    if not storage["exists"]:
        warnings.append(f"storage root does not exist: {storage['root']}")
    elif not storage["writable"]:
        warnings.append(f"storage root is not writable: {storage['root']}")

    database = _database_status(runtime)
    if not database["exists"]:
        warnings.append(f"manifest database not initialized: {database['path']}")

    sources = _sources_status(runtime)
    if not sources:
        warnings.append("no data sources are configured")

    dbas = _dbas_status(runtime.home_dir)
    return {
        "runtime": install_mode(),
        "storage": storage,
        "database": database,
        "sources": sources,
        "dbas": dbas,
        "optional_packages": {
            name.rsplit(".", 1)[-1]: importlib.util.find_spec(name) is not None
            for name in _OPTIONAL_MODULES
        },
        "connectivity": "NOT_RUN",
        "warnings": warnings,
    }


def _storage_status(root: Path) -> dict[str, Any]:
    resolved = Path(root).expanduser()
    exists = resolved.is_dir()
    writable = os.access(resolved, os.W_OK) if exists else False
    payload: dict[str, Any] = {
        "root": str(resolved),
        "exists": exists,
        "writable": writable,
    }
    probe = resolved if exists else resolved.parent
    try:
        usage = shutil.disk_usage(probe)
        payload["free_bytes"] = usage.free
        payload["total_bytes"] = usage.total
    except OSError:
        payload["free_bytes"] = None
        payload["total_bytes"] = None
    return payload


def _database_status(runtime: AgentRuntime) -> dict[str, Any]:
    path = runtime.db_path
    if path is None:
        path = (
            Path(runtime.storage_root).expanduser()
            / runtime.app_config.defaults.manifest.db_filename
        )
    exists = path.is_file()
    schema_version: int | None = None
    if exists:
        schema_version = _read_schema_version(path)
    return {
        "path": str(path),
        "exists": exists,
        "schema_version": schema_version,
        "exists_and_readable": exists and schema_version is not None,
    }


def _read_schema_version(path: Path) -> int | None:
    """只读连接读取 schema 版本；失败返回 ``None``（不触发迁移）。"""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        row = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if row is None:
            return 0
        version = connection.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return int(version[0]) if version and version[0] is not None else 0
    except sqlite3.Error:
        return None
    finally:
        connection.close()


def _sources_status(runtime: AgentRuntime) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    config = runtime.sources_config
    if config is None:
        return entries
    adapters = {entry.source_id: entry for entry in getattr(runtime.registry, "entries", ())}
    for source_id, source in sorted(config.sources.items()):
        entry = adapters.get(source_id)
        adapter = getattr(entry, "adapter", None) if entry is not None else None
        datasets = list(source.datasets)
        entries.append(
            {
                "source_id": source_id,
                "display_name": source.display_name,
                "provider": source.provider,
                "enabled": source.enabled,
                "adapter_configured": source.adapter,
                "adapter_built": adapter is not None,
                "implemented": source.implemented,
                "datasets": datasets,
                "routes": sorted(route.value for route in source.routes),
                "implemented_routes": sorted(route.value for route in source.usable_routes),
                "rate_limit_per_minute": source.rate_limit_per_minute,
                "rate_limit_enforced": False,
                "credential_names": sorted(source.credentials),
                "endpoint_host": _host(source.endpoint),
                "connectivity": "NOT_RUN",
            }
        )
    return entries


def _host(endpoint: str | None) -> str | None:
    """只返回端点主机名，避免把带签名的 URL 放进 Bootstrap。"""
    if not endpoint:
        return None
    from urllib.parse import urlparse

    parsed = urlparse(endpoint)
    return parsed.hostname or None


def _dbas_status(storage_root: Path) -> dict[str, Any]:
    available = importlib.util.find_spec("researchdatahub.integrations.dbas") is not None
    config_path = Path(storage_root).expanduser() / "dbas.json"
    return {
        "available": available,
        "configured": available and config_path.is_file(),
        "config_path": str(config_path),
        "note": "configuration contents are never returned; check the DBAS page for details",
    }
