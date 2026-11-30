"""``rdh agent`` —— 面向 MCP 客户端（Claude Code / Codex / OpenCode / DSH）的接入辅助。

本命令是**只读建议**：打印真实配置片段、注册/移除命令和 Skill 安装方式，
不自动改写用户已有的客户端配置。真正写入 MCP 注册由各客户端官方 CLI 完成，
这样不会覆盖用户在 ``~/.claude.json``、``~/.codex/config.toml`` 里的其它设置。
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from rich.table import Table

from researchdatahub.cli._console import con_console
from researchdatahub.platform import state_root

__all__ = ["register_agent_commands"]

_SERVER_NAME: Final[str] = "rdh-mcp"
_CLIENT_KEYS: Final[tuple[str, ...]] = ("claude", "codex", "opencode", "dsh")


@dataclass(frozen=True)
class Client:
    """一个受支持的 MCP 客户端及其已知路径。"""

    key: str
    name: str
    config_paths: tuple[Path, ...]
    skills_dir: Path | None
    note: str


def _home() -> Path:
    return Path.home()


def _clients() -> tuple[Client, ...]:
    home = _home()
    codex_env = os.environ.get("CODEX_HOME")
    codex_home = Path(codex_env).expanduser() if codex_env else home / ".codex"
    cwd = Path.cwd()
    return (
        Client(
            key="claude",
            name="Claude Code",
            config_paths=(home / ".claude.json", cwd / ".mcp.json"),
            skills_dir=home / ".claude" / "skills",
            note="官方 CLI：claude mcp add / remove；项目级也可写 .mcp.json",
        ),
        Client(
            key="codex",
            name="Codex",
            config_paths=(codex_home / "config.toml",),
            skills_dir=codex_home / "skills",
            note="官方 CLI：codex mcp add / remove；配置写入 config.toml",
        ),
        Client(
            key="opencode",
            name="OpenCode",
            config_paths=(cwd / "opencode.json", home / ".config" / "opencode" / "opencode.json"),
            skills_dir=None,
            note="配置文件 mcp 段；Skill 支持以 OpenCode 当前文档为准",
        ),
        Client(
            key="dsh",
            name="DSH",
            config_paths=(),
            skills_dir=None,
            note="通用 MCP stdio；具体配置格式以 DSH 当前文档为准（本命令不猜测）",
        ),
    )


def _client(key: str) -> Client:
    for client in _clients():
        if client.key == key:
            return client
    raise typer.BadParameter(f"unknown client {key!r}; choose from {', '.join(_CLIENT_KEYS)}")


def _detected_path(client: Client) -> Path | None:
    for path in client.config_paths:
        if path.is_file():
            return path
    return None


def _snippet(client: Client, root: Path) -> str:
    root_text = str(root)
    if client.key == "claude":
        payload = {
            "mcpServers": {
                _SERVER_NAME: {
                    "command": "rdh-mcp",
                    "args": [],
                    "env": {"RDH_ROOT": root_text},
                }
            }
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
    if client.key == "codex":
        return (
            f"[mcp_servers.{_SERVER_NAME}]\n"
            'command = "rdh-mcp"\n'
            "args = []\n"
            "enabled = true\n\n"
            f"[mcp_servers.{_SERVER_NAME}.env]\n"
            f'RDH_ROOT = "{root_text}"\n'
        )
    if client.key == "opencode":
        payload = {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "rdh": {
                    "type": "local",
                    "command": ["rdh-mcp"],
                    "enabled": True,
                    "environment": {"RDH_ROOT": root_text},
                }
            },
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        "transport: stdio\n"
        "command: rdh-mcp\n"
        "args: []\n"
        f"env: RDH_ROOT={root_text}\n"
    )


def _register_command(client: Client, root: Path) -> str:
    root_text = str(root)
    if client.key == "claude":
        return (
            f'claude mcp add --transport stdio --env RDH_ROOT="{root_text}" '
            f"{_SERVER_NAME} -- rdh-mcp"
        )
    if client.key == "codex":
        return f'codex mcp add {_SERVER_NAME} --env RDH_ROOT="{root_text}" -- rdh-mcp'
    return "（无官方 CLI；把上面的配置片段写入客户端配置文件后重启客户端）"


def _remove_command(client: Client) -> str:
    if client.key == "claude":
        return f"claude mcp remove {_SERVER_NAME}"
    if client.key == "codex":
        return f"codex mcp remove {_SERVER_NAME}"
    return "（从客户端配置中删除对应 mcp 条目后重启客户端）"


def _skills_command(client: Client) -> str:
    if client.key == "claude":
        return (
            "bash scripts/install_skills.sh --claude-only"
            "    # Windows: .\\scripts\\install_skills.ps1 -ClaudeOnly"
        )
    if client.key == "codex":
        return (
            "bash scripts/install_skills.sh --codex-only"
            "     # Windows: .\\scripts\\install_skills.ps1 -CodexOnly"
        )
    return "Skill 目录/格式以客户端支持为准；canonical 源在仓库 skills/"


def register_agent_commands(app: typer.Typer) -> None:
    """把 ``agent`` 子命令组注册到根应用。"""
    agent_app = typer.Typer(
        no_args_is_help=True,
        help="Agent/MCP 接入辅助（只读：打印配置片段与命令，不改客户端配置）。",
    )
    app.add_typer(agent_app, name="agent")

    @agent_app.command("list", help="列出受支持的客户端、检测到的配置路径与 Skill 目录。")
    def list_clients() -> None:
        """打印客户端与路径检测结果。"""
        table = Table(title="RDH Agent 客户端", title_justify="left", title_style="bold")
        table.add_column("客户端", style="cyan", no_wrap=True)
        table.add_column("配置已存在", no_wrap=True)
        table.add_column("配置路径", overflow="fold")
        table.add_column("Skill 目录", overflow="fold")
        for client in _clients():
            detected = _detected_path(client)
            paths = "\n".join(str(path) for path in client.config_paths) or "（手工配置）"
            skills = str(client.skills_dir) if client.skills_dir else "以客户端支持为准"
            table.add_row(
                f"{client.name} ({client.key})",
                "是" if detected else "否",
                paths,
                skills,
            )
        con_console.print(table)
        con_console.print(
            "查看某个客户端的完整配置："
            "rdh agent config --client <claude|codex|opencode|dsh>"
        )

    @agent_app.command("config", help="打印某个客户端的 MCP 配置片段与注册命令。")
    def config(
        client: Annotated[
            str,
            typer.Option("--client", "-C", help="claude / codex / opencode / dsh"),
        ],
        root: Annotated[
            Path | None,
            typer.Option("--root", help="RDH 状态根（默认 ~/.rdh）。"),
        ] = None,
        as_json: Annotated[
            bool,
            typer.Option("--json", help="只输出机器可读 JSON。"),
        ] = False,
    ) -> None:
        """打印配置片段、注册/移除命令、重启说明与已知限制。"""
        chosen = _client(client)
        effective_root = Path(root).expanduser() if root else state_root()
        payload: dict[str, Any] = {
            "client": chosen.key,
            "name": chosen.name,
            "transport": "stdio",
            "server_name": _SERVER_NAME,
            "root": str(effective_root),
            "config_paths": [str(path) for path in chosen.config_paths],
            "detected_config": str(_detected_path(chosen)) if _detected_path(chosen) else None,
            "skills_dir": str(chosen.skills_dir) if chosen.skills_dir else None,
            "snippet": _snippet(chosen, effective_root),
            "register_command": _register_command(chosen, effective_root),
            "remove_command": _remove_command(chosen),
            "skills_command": _skills_command(chosen),
            "prerequisites": [
                f"pip install researchdatahub[mcp]（或 uv pip install 'researchdatahub[mcp]'）",
                f"rdh init --root {effective_root}",
            ],
            "note": chosen.note,
        }
        if as_json:
            con_console.print_json(json.dumps(payload, ensure_ascii=False))
            return

        con_console.print(f"[bold]{chosen.name}[/] · stdio · server={_SERVER_NAME}")
        con_console.print(f"状态根：{effective_root}")
        con_console.print(
            f"配置路径：{', '.join(payload['config_paths']) or '（手工配置）'}"
        )
        con_console.print("")
        con_console.print("[bold]前置条件[/]")
        for item in payload["prerequisites"]:
            con_console.print(f"  - {item}")
        con_console.print("")
        con_console.print("[bold]注册命令[/]")
        con_console.print(f"  {payload['register_command']}")
        con_console.print("")
        con_console.print("[bold]配置片段[/]")
        con_console.print(payload["snippet"])
        con_console.print("")
        con_console.print("[bold]安装 Skills[/]")
        con_console.print(f"  {payload['skills_command']}")
        con_console.print("")
        con_console.print("[bold]重启 / 移除[/]")
        con_console.print(
            "  重启客户端（或开启新会话）后，调用 MCP 工具确认连接。"
        )
        con_console.print(f"  移除：{payload['remove_command']}")
        if shutil.which("rdh-mcp") is None:
            con_console.print(
                "[yellow]提示：PATH 上未找到 rdh-mcp；"
                "若使用虚拟环境，请把 command 改成绝对路径。[/]"
            )
