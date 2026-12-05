"""``rdh app init`` / ``key`` / ``rotate-key``：本地应用初始化与本地访问密钥。

``init`` 做的是部署 Agent 必须精确复现的那几步：创建数据库、创建存储根、生成
Local API Key、检查写入权限与剩余空间，并把地址和下一步打印出来（``--json`` 给
Agent 直接机器读取）。它**不会**创建任何第三方 AI 账号，也不会伪造连通性。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from researchdatahub.api.context import AppSettings, build_context
from researchdatahub.api.local_auth import (
    ensure_local_api_key,
    key_path,
    load_local_api_key,
    rotate_local_api_key,
)
from researchdatahub.cli._console import con_console, err_console, render_error
from researchdatahub.core.errors import RdhError

__all__ = ["register_app_commands"]

EXIT_OK = 0
EXIT_FAILED = 1

_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="defaults.yaml 路径（默认 configs/defaults.yaml）。"),
]
_RootOption = Annotated[
    str | None,
    typer.Option("--root", help="覆盖 storage.root（例如外置硬盘路径）。"),
]


def _probe_writable(root: Path) -> tuple[bool, str, int, int]:
    """创建目录并真实写一次；返回 (可写, 说明, 剩余字节, 总字节)。"""
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".rdh-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        usage = shutil.disk_usage(root)
    except OSError as exc:
        return False, str(exc), 0, 0
    return True, "ok", usage.free, usage.total


def register_app_commands(target: typer.Typer) -> None:
    """把 ``rdh app`` 子命令挂到根应用。"""
    app_cmd = typer.Typer(
        no_args_is_help=True,
        help="本地应用：初始化、Local API Key、启动与地址说明。",
    )

    @app_cmd.command("init")
    def init_command(
        config: _ConfigOption = None,
        root: _RootOption = None,
        as_json: Annotated[bool, typer.Option("--json", help="输出机器可读 JSON。")] = False,
        check: Annotated[
            bool, typer.Option("--check", help="顺带探测已启动的服务是否健康。")
        ] = False,
    ) -> None:
        """初始化本地应用：数据库、存储目录、Local API Key。幂等。"""
        try:
            settings = AppSettings(
                config_path=config,
                storage_root=root,
            )
            context = build_context(settings)
            token = ensure_local_api_key(context.ai_home)
            (context.ai_home / "ai").mkdir(parents=True, exist_ok=True)
            writable, reason, free, total = _probe_writable(context.storage_root)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(EXIT_FAILED) from exc

        health: dict[str, object] = {"checked": False}
        if check:
            health = _probe_health()

        payload = {
            "app_url": "http://127.0.0.1:8765/",
            "api_base": "http://127.0.0.1:8765/api",
            "ws_url": "ws://127.0.0.1:8765/ws/downloads",
            "health_url": "http://127.0.0.1:8765/api/health",
            "storage_root": str(context.storage_root),
            "storage_writable": writable,
            "storage_free_bytes": free,
            "storage_total_bytes": total,
            "db_path": str(context.db_target.db_path),
            "ai_home": str(context.ai_home),
            "local_api_key_path": str(key_path(context.ai_home)),
            "local_api_key_generated": bool(token),
            "sources_ready": context.sources_config is not None,
            "sources_error": context.sources_error,
            "mcp": {"transport": "stdio", "command": "rdh-mcp"},
            "health": health,
        }
        if as_json:
            con_console.print_json(json.dumps(payload, ensure_ascii=False))
        else:
            _render_summary(payload)
        if not writable:
            err_console.print(f"[red]存储目录不可写：{reason}[/red]")
            raise typer.Exit(EXIT_FAILED)

    @app_cmd.command("key")
    def key_command(
        config: _ConfigOption = None,
        root: _RootOption = None,
        show: Annotated[
            bool, typer.Option("--show", help="打印完整密钥（默认只显示掩码）。")
        ] = False,
    ) -> None:
        """显示 Local API Key 的位置；``--show`` 才输出完整值。"""
        try:
            context = build_context(AppSettings(config_path=config, storage_root=root))
            token = load_local_api_key(context.ai_home) or ensure_local_api_key(context.ai_home)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(EXIT_FAILED) from exc
        con_console.print(f"文件：{key_path(context.ai_home)}")
        con_console.print(f"长度：{len(token)} 字符（前缀 {token[:4]}）")
        if show:
            con_console.print(token)
        else:
            con_console.print(f"掩码：{token[:8]}…{token[-4:]}（加 --show 查看完整值）")

    @app_cmd.command("rotate-key")
    def rotate_key_command(
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        """生成新的 Local API Key；旧密钥在服务重启后失效。"""
        try:
            context = build_context(AppSettings(config_path=config, storage_root=root))
            rotate_local_api_key(context.ai_home)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(EXIT_FAILED) from exc
        con_console.print(f"已生成新密钥：{key_path(context.ai_home)}")
        con_console.print("正在运行的服务需要重启后才会使用新密钥。")

    @app_cmd.command("open")
    def open_command(
        host: Annotated[str, typer.Option("--host", help="监听地址（默认仅本机）。")] = "127.0.0.1",
        port: Annotated[int, typer.Option("--port", help="端口（默认 8765）。")] = 8765,
        no_browser: Annotated[
            bool, typer.Option("--no-browser", help="只确保服务运行，不打开浏览器。")
        ] = False,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        """确保本地 API 运行，并打开 Vue 下载中心。"""
        from researchdatahub.api.launcher import open_downloads_ui

        result = open_downloads_ui(
            host=host,
            port=port,
            open_browser=not no_browser,
            config=config,
            root=root,
        )
        if result.error:
            err_console.print(f"[red]{result.error}[/]")
            con_console.print(f"应用地址：{result.app_url}")
            raise typer.Exit(EXIT_FAILED)
        state = "已打开" if result.opened else "服务已就绪（浏览器未自动打开）"
        con_console.print(f"{state}：{result.app_url}")
        if result.started:
            con_console.print("[dim]已启动 rdh-api（独立进程），关闭终端不会停止下载。[/]")

    target.add_typer(app_cmd, name="app")


def _probe_health() -> dict[str, object]:
    """探测 127.0.0.1:8765；服务没启动不是错误，只是如实报告。"""
    try:
        import httpx

        response = httpx.get("http://127.0.0.1:8765/api/health", timeout=2.0)
    except Exception as exc:
        return {"checked": True, "reachable": False, "reason": type(exc).__name__}
    return {
        "checked": True,
        "reachable": response.status_code == 200,
        "status_code": response.status_code,
    }


def _render_summary(payload: dict[str, object]) -> None:
    table = Table(title="RDH 本地应用已初始化", show_header=False)
    table.add_column("项目", style="bold")
    table.add_column("值")
    table.add_row("打开应用", str(payload["app_url"]))
    table.add_row("REST API", str(payload["api_base"]))
    table.add_row("健康检查", str(payload["health_url"]))
    table.add_row("存储根", str(payload["storage_root"]))
    free = payload["storage_free_bytes"]
    if isinstance(free, int) and free:
        table.add_row("剩余空间", f"{free / 1024**3:.1f} GiB")
    table.add_row("数据库", str(payload["db_path"]))
    table.add_row("Local API Key", str(payload["local_api_key_path"]))
    table.add_row("MCP", "stdio：rdh-mcp")
    sources_ready = payload["sources_ready"]
    table.add_row(
        "数据源配置", "已加载" if sources_ready else f"未就绪：{payload['sources_error']}"
    )
    con_console.print(table)
    health = payload.get("health") or {}
    if isinstance(health, dict) and health.get("checked"):
        state = "健康" if health.get("reachable") else "未启动或不可达"
        con_console.print(f"服务状态：{state}")
    con_console.print(
        "下一步：`rdh-api` 启动服务 → 浏览器打开上面的地址 → "
        "在「AI 服务」里选择厂商并填入 API Key。"
    )
