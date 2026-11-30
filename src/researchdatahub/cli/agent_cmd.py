"""``rdh agent``：在终端查看 Bootstrap、Manifest、Skills、环境与健康状态。

输出为 JSON，便于脚本与人工排查共用同一份事实；命令本身只读，不修改状态。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from researchdatahub.cli._console import con_console
from researchdatahub.cli._services import build_registry, load_context
from researchdatahub.core.errors import RdhError
from researchdatahub.enablement import service as enablement
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.interfaces.mcp.schemas import TOOL_NAMES
from researchdatahub.sources.registry import SourceRegistry

__all__ = ["register_agent_commands"]

_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="defaults.yaml 路径（默认 configs/defaults.yaml）。"),
]
_SourcesOption = Annotated[
    Path | None,
    typer.Option("--sources", help="数据源配置路径（默认 configs/sources.yaml，缺失时用示例）。"),
]
_RootOption = Annotated[str | None, typer.Option("--root", help="覆盖 storage.root。")]


def _runtime(
    config: Path | None, sources: Path | None, root: str | None
) -> tuple[Any, AgentRuntime]:
    """装配只读运行时；数据源配置失败不阻断 Bootstrap。"""
    try:
        context = load_context(
            config_path=config, sources_path=sources, storage_root=root, with_sources=True
        )
    except RdhError:
        context = load_context(
            config_path=config, sources_path=sources, storage_root=root, with_sources=False
        )
    registry = SourceRegistry.with_defaults()
    if context.sources_config is not None:
        try:
            registry = build_registry(context)
        except RdhError:
            registry = SourceRegistry.with_defaults()
    runtime = AgentRuntime(
        storage_root=context.storage_root,
        app_config=context.app_config,
        sources_config=context.sources_config,
        registry=registry,
        db_path=context.db_target.db_path,
        home=context.storage_root,
    )
    return context, runtime


def _print(payload: dict[str, Any]) -> None:
    con_console.print_json(json.dumps(payload, ensure_ascii=False))


def register_agent_commands(app: typer.Typer) -> None:
    """注册 ``rdh agent`` 命令组。"""
    agent_app = typer.Typer(
        no_args_is_help=True, help="Agent Enablement：Bootstrap / Skills / 环境。"
    )
    app.add_typer(agent_app, name="agent")

    @agent_app.command("bootstrap", help="打印紧凑初始化包（新 Agent 的第一个调用）。")
    def bootstrap(
        config: _ConfigOption = None, sources: _SourcesOption = None, root: _RootOption = None
    ) -> None:
        _, runtime = _runtime(config, sources, root)
        _print(enablement.bootstrap(runtime, tool_names=TOOL_NAMES))

    @agent_app.command("manifest", help="打印完整 Agent Manifest。")
    def manifest(
        config: _ConfigOption = None, sources: _SourcesOption = None, root: _RootOption = None
    ) -> None:
        _, runtime = _runtime(config, sources, root)
        _print(enablement.manifest(runtime, tool_names=TOOL_NAMES))

    @agent_app.command("instructions", help="打印权威操作说明。")
    def instructions(
        level: Annotated[str, typer.Option("--level", help="compact 或 detailed。")] = "compact",
        config: _ConfigOption = None,
        sources: _SourcesOption = None,
        root: _RootOption = None,
    ) -> None:
        _, runtime = _runtime(config, sources, root)
        _print(enablement.instructions(runtime, level=level))

    @agent_app.command("environment", help="打印实际运行环境（包版本/DB/数据源/存储）。")
    def environment(
        config: _ConfigOption = None, sources: _SourcesOption = None, root: _RootOption = None
    ) -> None:
        _, runtime = _runtime(config, sources, root)
        _print(enablement.environment(runtime))

    @agent_app.command("health", help="打印 Agent 集成就绪度。")
    def health(
        config: _ConfigOption = None, sources: _SourcesOption = None, root: _RootOption = None
    ) -> None:
        _, runtime = _runtime(config, sources, root)
        _print(enablement.health(runtime))

    @agent_app.command("compatibility", help="打印客户端/协议兼容矩阵。")
    def compatibility() -> None:
        _print(enablement.compatibility())

    @agent_app.command("skills", help="列出可用 Skill 或读取一个 Skill 的正文。")
    def skills(
        name: Annotated[str | None, typer.Argument(help="Skill 名称；省略时列出全部。")] = None,
    ) -> None:
        if name is None:
            _print(enablement.skills_list())
            return
        try:
            _print(enablement.skill_detail(name))
        except KeyError as exc:
            typer.echo(f"错误：未找到 Skill {name!r}", err=True)
            raise typer.Exit(code=1) from exc
