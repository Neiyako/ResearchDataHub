"""``rdh source list`` —— 列出配置中声明的数据源及其能力边界。

呈现内容
--------
表格列：``id`` / ``display_name`` / ``provider`` / ``routes`` / ``implemented``。

* 数据来自 :func:`researchdatahub.config.loader.load_sources` 返回的
  :class:`~researchdatahub.config.models.SourcesConfig`；CLI 不解析 YAML，也不补默认值。
* ``routes`` 取自 :attr:`~researchdatahub.config.models.SourceConfig.routes`（访问路径集合）。
* ``implemented`` 直接取自配置：M3 之后 ``cds`` / ``ncar`` 为 ``True``，
  未验证的 ``s3`` / ``globus`` / ``zarr`` 传输绑定仍为 ``False``。
  表格下方按**实测计数**给说明，避免用户把“配置里有”误读成“现在能下载”。
* 凭证只在 loader 内展开，本命令**不读取、不打印**任何凭证值。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.table import Table

from researchdatahub.cli._console import con_console, err_console

if TYPE_CHECKING:
    from researchdatahub.config.models import SourcesConfig

__all__ = ["register_source_commands"]

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_NOT_AVAILABLE = 2

DEFAULT_SOURCES_PATH: Path = Path("configs/sources.example.yaml")
LOCAL_SOURCES_PATH: Path = Path("configs/sources.yaml")


@dataclass(frozen=True, slots=True)
class _SourceRow:
    """表格中的一行数据源信息。``error`` 非空表示该源加载失败。"""

    source_id: str
    display_name: str
    provider: str
    routes: str
    implemented: bool
    error: str | None = None


def _rows_from_sources(
    loaded: SourcesConfig, errors: Mapping[str, str]
) -> list[_SourceRow]:
    """把加载结果（成功的源 + 失败的源）转换为表格行。"""
    rows = [
        _SourceRow(
            source_id=source_id,
            display_name=config.display_name,
            provider=config.provider,
            routes=", ".join(sorted(route.value for route in config.routes)) or "-",
            implemented=config.implemented,
        )
        for source_id, config in loaded.sources.items()
    ]
    # 失败的源也要占一行：界面应显示"这一行出错"，而不是整份配置消失。
    rows.extend(
        _SourceRow(
            source_id=source_id,
            display_name="-",
            provider="-",
            routes="-",
            implemented=False,
            error=reason,
        )
        for source_id, reason in errors.items()
    )
    rows.sort(key=lambda row: row.source_id)
    return rows


def register_source_commands(app: typer.Typer) -> None:
    """注册 ``source`` 命令组及其 ``list`` 子命令。

    Parameters
    ----------
    app:
        CLI 根应用（``rdh``）。
    """
    source_app = typer.Typer(
        no_args_is_help=True,
        add_completion=False,
        help="数据源相关操作（当前只提供只读清单）。",
    )
    app.add_typer(source_app, name="source")

    @source_app.command("list", help="列出配置中声明的数据源（不下载、不联网）。")
    def list_sources(
        sources: Annotated[
            Path | None,
            typer.Option(
                "--sources",
                help="数据源配置文件路径；默认优先 configs/sources.yaml，否则用示例文件。",
            ),
        ] = None,
    ) -> None:
        """渲染数据源表格；加载失败的源单独占一行，不影响其它源。"""
        chosen = sources or (
            LOCAL_SOURCES_PATH if LOCAL_SOURCES_PATH.is_file() else DEFAULT_SOURCES_PATH
        )
        if not chosen.is_file():
            err_console.print(f"[bold red]错误[/] 数据源配置文件不存在：{chosen}")
            raise typer.Exit(code=EXIT_INVALID)

        try:
            from researchdatahub.config.loader import load_sources_isolated
        except ImportError as exc:
            err_console.print(
                f"[bold red]错误[/] 数据源加载器不可用（researchdatahub.config.loader 缺失）：{exc}"
            )
            raise typer.Exit(code=EXIT_NOT_AVAILABLE) from exc

        loaded = load_sources_isolated(chosen)
        if loaded.config is None:
            err_console.print(f"[bold red]错误[/] {loaded.error or '没有可用的数据源配置'}")
            for source_id, reason in sorted(loaded.errors.items()):
                err_console.print(f"  - {source_id}: {reason}")
            raise typer.Exit(code=EXIT_INVALID)

        rows = _rows_from_sources(loaded.config, loaded.errors)
        if not rows:
            err_console.print(f"[bold red]错误[/] 配置中没有任何数据源：{chosen}")
            raise typer.Exit(code=EXIT_INVALID)

        table = Table(title="已声明的数据源", header_style="bold")
        table.add_column("id", style="cyan", no_wrap=True)
        table.add_column("display_name")
        table.add_column("provider")
        table.add_column("routes")
        table.add_column("implemented", justify="center")
        table.add_column("status", overflow="fold")
        for row in rows:
            status = f"[red]加载失败[/] {row.error}" if row.error is not None else "[green]ok[/]"
            implemented = "[green]True[/]" if row.implemented else "[red]False[/]"
            table.add_row(
                row.source_id, row.display_name, row.provider, row.routes, implemented, status
            )
        con_console.print(table)

        available = loaded.config.sources
        pending = sum(1 for config in available.values() if not config.implemented)
        usable = sum(len(config.usable_routes) for config in available.values())
        failed = len(loaded.errors)
        con_console.print(
            f"[yellow]说明[/] 共 {len(available)} 个可用数据源，其中 {pending} 个适配器"
            f"尚未实现（implemented=False）；可用传输路径 {usable} 条。"
            + (f"另有 {failed} 个数据源加载失败，已按源隔离、不影响其它源。" if failed else "")
            + "本命令只读取配置，不联网、不下载任何数据。"
        )
        raise typer.Exit(code=EXIT_OK)
