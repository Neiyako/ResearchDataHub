"""``rdh doctor`` —— 本机运行前提的只读体检。

只检查"能不能开始用"：Python 版本、平台、配置、存储根、磁盘、Manifest、
可选依赖与凭据环境变量。**不联网、不下载、不修改任何文件**。
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final, Literal

import typer
from rich.table import Table

from researchdatahub.cli._console import con_console
from researchdatahub.config.models import AppConfig
from researchdatahub.core.errors import RdhError
from researchdatahub.platform import (
    PlatformInfo,
    config_dir,
    current,
    data_dir,
    free_bytes,
    log_dir,
    state_root,
    writable,
)

__all__ = ["register_doctor_command"]

DEFAULT_DEFAULTS_PATH: Final[Path] = Path("configs/defaults.yaml")
_MIN_PYTHON: Final[tuple[int, int]] = (3, 12)

_Status = Literal["OK", "WARN", "FAIL"]


@dataclass(frozen=True)
class Check:
    """一条体检结果。"""

    name: str
    status: _Status
    detail: str


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # pragma: no cover - 父包缺失/路径异常
        return False


def _python_check() -> Check:
    version = sys.version_info
    if (version.major, version.minor) >= _MIN_PYTHON:
        return Check("Python", "OK", f"{version.major}.{version.minor}.{version.micro}")
    return Check(
        "Python",
        "FAIL",
        f"{version.major}.{version.minor}.{version.micro} < 3.12；请升级解释器",
    )


def _platform_check(info: PlatformInfo) -> Check:
    return Check("平台", "OK", info.label)


def _config_check(config_path: Path) -> tuple[Check, AppConfig | None]:
    from researchdatahub.config.loader import load_defaults

    try:
        app_config = load_defaults(config_path)
    except RdhError as exc:
        return Check("配置", "FAIL", exc.message), None
    return Check("配置", "OK", str(config_path)), app_config


def _storage_checks(root: Path, free_space_floor_gb: float = 20.0) -> list[Check]:
    checks: list[Check] = []
    if root.exists() and not root.is_dir():
        checks.append(Check("存储根", "FAIL", f"{root} 已存在但不是目录"))
        return checks
    if not root.exists():
        checks.append(Check("存储根", "WARN", f"{root} 尚未创建；运行 `rdh init` 创建"))
    elif not writable(root):
        checks.append(Check("存储根", "FAIL", f"{root} 不可写"))
    else:
        checks.append(Check("存储根", "OK", str(root)))
    free = free_bytes(root)
    if free == 0:
        checks.append(Check("磁盘空间", "WARN", "无法读取剩余空间"))
    elif free < free_space_floor_gb * 1024**3:
        checks.append(
            Check(
                "磁盘空间",
                "WARN",
                f"{free / 1024**3:.1f} GiB 可用（低于配置下限 {free_space_floor_gb:g} GiB）",
            )
        )
    else:
        checks.append(Check("磁盘空间", "OK", f"{free / 1024**3:.1f} GiB 可用"))
    return checks


def _manifest_check(config_path: Path, root: Path | None) -> Check:
    from researchdatahub.manifest.cli_service import db_status, resolve_db_target

    try:
        target = resolve_db_target(defaults_path=config_path, storage_root=root)
        snapshot = db_status(target)
    except RdhError as exc:
        return Check("Manifest", "WARN", f"{exc.message}；运行 `rdh init`")
    return Check(
        "Manifest",
        "OK",
        f"{snapshot.db_path} · schema v{snapshot.db_schema_version} · 文件 {snapshot.file_count}",
    )


def _dependency_checks() -> list[Check]:
    checks: list[Check] = []
    required = [("pydantic", "核心"), ("yaml", "核心"), ("typer", "CLI"), ("rich", "CLI")]
    for module, label in required:
        status: _Status = "OK" if _has_module(module) else "FAIL"
        checks.append(Check(f"依赖 {module}", status, label))
    optional = [
        ("mcp", "MCP Server（rdh-mcp）"),
        ("xarray", "NetCDF 科学检查"),
        ("netCDF4", "NetCDF 科学检查"),
        ("cdsapi", "Copernicus CDS"),
        ("boto3", "S3 传输"),
    ]
    for module, label in optional:
        installed = _has_module(module)
        opt_status: _Status = "OK" if installed else "WARN"
        checks.append(
            Check(
                f"可选 {module}",
                opt_status,
                label if installed else f"{label} 未安装（对应功能不可用）",
            )
        )
    return checks


def _credential_checks() -> list[Check]:
    names = (
        "CDSAPI_KEY",
        "CDSE_TOKEN",
        "CDSE_CLIENT_ID",
        "CDSE_CLIENT_SECRET",
        "EARTHDATA_TOKEN",
        "RDA_API_KEY",
    )
    checks: list[Check] = []
    for name in names:
        present = bool(os.environ.get(name))
        status: _Status = "OK" if present else "WARN"
        checks.append(
            Check(
                f"凭据 {name}",
                status,
                "已设置" if present else "未设置（仅使用该来源时需要）",
            )
        )
    return checks


def _directories_check() -> Check:
    return Check(
        "目录约定",
        "OK",
        f"config={config_dir()} · data={data_dir()} · logs={log_dir()}",
    )


def _render(checks: list[Check]) -> None:
    table = Table(title="RDH doctor", title_justify="left", title_style="bold")
    table.add_column("检查", style="cyan", no_wrap=True)
    table.add_column("状态", no_wrap=True)
    table.add_column("说明", overflow="fold")
    for check in checks:
        style = {"OK": "green", "WARN": "yellow", "FAIL": "red"}[check.status]
        table.add_row(check.name, f"[{style}]{check.status}[/]", check.detail)
    con_console.print(table)


def register_doctor_command(app: typer.Typer) -> None:
    """把 ``doctor`` 子命令注册到根应用。"""

    @app.command("doctor", help="只读体检：Python、平台、配置、存储、Manifest、依赖与凭据。")
    def doctor(
        config: Annotated[
            Path | None,
            typer.Option(
                "--config",
                "-c",
                help="defaults.yaml 路径（默认 configs/defaults.yaml）。",
            ),
        ] = None,
        root: Annotated[
            str | None,
            typer.Option("--root", help="覆盖 storage.root（默认取配置里的值）。"),
        ] = None,
    ) -> None:
        """打印体检表；存在 FAIL 时退出码 1。"""
        info = current()
        config_path = DEFAULT_DEFAULTS_PATH if config is None else config
        checks: list[Check] = [_python_check(), _platform_check(info)]
        config_check, app_config = _config_check(config_path)
        checks.append(config_check)

        effective_root = Path(root).expanduser() if root else state_root()
        floor_gb = 20.0
        if app_config is not None:
            storage = app_config.defaults.storage
            floor_gb = storage.free_space_floor_gb
            if root is None:
                effective_root = Path(storage.root).expanduser()
            checks.extend(_storage_checks(effective_root, floor_gb))
        checks.append(_manifest_check(config_path, Path(root).expanduser() if root else None))
        checks.extend(_dependency_checks())
        checks.extend(_credential_checks())
        checks.append(_directories_check())

        _render(checks)
        if any(check.status == "FAIL" for check in checks):
            raise typer.Exit(code=1)
