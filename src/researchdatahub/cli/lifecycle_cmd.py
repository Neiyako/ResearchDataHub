"""顶层生命周期命令：``rdh init`` 与 ``rdh status``。

它们是 ``rdh db init`` / ``rdh db status`` 的等价入口，给"安装后只记两条命令"
的用户使用；真正的数据库逻辑仍在 :mod:`researchdatahub.manifest.cli_service`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from researchdatahub.cli._console import con_console, render_error
from researchdatahub.core.errors import RdhError

__all__ = ["register_lifecycle_commands"]

EXIT_FAILED = 1

_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="defaults.yaml 路径（默认 configs/defaults.yaml）。"),
]
_RootOption = Annotated[
    str | None,
    typer.Option("--root", help="覆盖 storage.root（便携部署/外置盘用）。"),
]


def register_lifecycle_commands(app: typer.Typer) -> None:
    """把 ``init`` 与 ``status`` 注册到根应用。"""

    @app.command("init", help="初始化存储目录与 Manifest 数据库（幂等，可重复运行）。")
    def init(config: _ConfigOption = None, root: _RootOption = None) -> None:
        """创建数据库与存储目录；不会覆盖已有数据。"""
        from researchdatahub.cli.db_cmd import _prepare_storage_dirs
        from researchdatahub.manifest.cli_service import db_init, resolve_db_target

        try:
            target = resolve_db_target(defaults_path=config, storage_root=root)
            result = db_init(target)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(code=EXIT_FAILED) from exc

        con_console.print(f"数据库：{result.db_path}")
        con_console.print(
            f"新建：{'是' if result.created else '否'}    "
            f"schema：v{result.previous_version} -> v{result.schema_version}"
        )
        if result.applied_versions:
            con_console.print("已应用迁移：" + ", ".join(f"v{v}" for v in result.applied_versions))

        try:
            dirs = _prepare_storage_dirs(config, root)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(code=EXIT_FAILED) from exc
        if dirs:
            con_console.print("存储目录已就绪：")
            for directory in dirs:
                con_console.print(f"  {directory}")
        con_console.print(
            "下一步：运行 `rdh doctor` 体检，或 `rdh app open` 打开下载中心。"
        )

    @app.command("status", help="显示 Manifest 数据库状态与任务计数（只读）。")
    def status(config: _ConfigOption = None, root: _RootOption = None) -> None:
        """打印数据库状态快照。"""
        from researchdatahub.cli.db_cmd import render_status
        from researchdatahub.manifest.cli_service import db_status, resolve_db_target

        try:
            target = resolve_db_target(defaults_path=config, storage_root=root)
            snapshot = db_status(target)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(code=EXIT_FAILED) from exc
        render_status(snapshot)
