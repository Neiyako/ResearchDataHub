"""``rdh profile``：查看、校验、创建与版本化 Scientific Profile。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from researchdatahub.cli._console import con_console, render_error
from researchdatahub.cli._services import load_context
from researchdatahub.core.errors import RdhError
from researchdatahub.policy.registry import load_registry
from researchdatahub.profiles.service import (
    create_profile,
    inspect_profile,
    profile_versions,
    search_profiles,
    update_profile,
    validate_profile,
)
from researchdatahub.profiles.store import ProfileStore

__all__ = ["register_profile_commands"]

_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="defaults.yaml 路径。"),
]
_SourcesOption = Annotated[
    Path | None,
    typer.Option("--sources", help="数据源配置路径。"),
]
_RootOption = Annotated[str | None, typer.Option("--root", help="覆盖 storage.root。")]


def _print(payload: dict[str, Any]) -> None:
    con_console.print_json(json.dumps(payload, ensure_ascii=False))


def _store(config: Path | None, root: str | None) -> ProfileStore:
    context = load_context(config_path=config, storage_root=root)
    return ProfileStore(context.storage_root)


def register_profile_commands(app: typer.Typer) -> None:
    """注册 ``rdh profile`` 命令组。"""
    profile_app = typer.Typer(no_args_is_help=True, help="Scientific Profile Registry。")
    app.add_typer(profile_app, name="profile")

    @profile_app.command("list", help="搜索 Profile。")
    def list_profiles(
        query: Annotated[str | None, typer.Option("--query", "-q", help="关键词。")] = None,
        dataset: Annotated[str | None, typer.Option("--dataset", help="按数据集过滤。")] = None,
        variable: Annotated[str | None, typer.Option("--variable", help="按变量过滤。")] = None,
        region: Annotated[str | None, typer.Option("--region", help="按区域过滤。")] = None,
        limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 20,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        _print(
            search_profiles(
                _store(config, root),
                query=query,
                dataset_id=dataset,
                variable=variable,
                region=region,
                limit=limit,
            )
        )

    @profile_app.command("show", help="查看 Profile 全文与版本历史。")
    def show(
        profile_id: str,
        version: Annotated[int | None, typer.Option("--version", min=1)] = None,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        _print(inspect_profile(_store(config, root), profile_id, version=version))

    @profile_app.command("versions", help="列出 Profile 版本。")
    def versions(profile_id: str, config: _ConfigOption = None, root: _RootOption = None) -> None:
        _print(profile_versions(_store(config, root), profile_id))

    @profile_app.command("validate", help="校验 Profile 与数据源/Policy 的一致性。")
    def validate(
        profile_id: str,
        version: Annotated[int | None, typer.Option("--version", min=1)] = None,
        config: _ConfigOption = None,
        sources: _SourcesOption = None,
        root: _RootOption = None,
    ) -> None:
        try:
            context = load_context(
                config_path=config, sources_path=sources, storage_root=root, with_sources=True
            )
            sources_config = context.sources_config
        except RdhError:
            context = load_context(config_path=config, storage_root=root)
            sources_config = None
        profile = ProfileStore(context.storage_root).get(profile_id, version=version)
        _print(
            validate_profile(
                profile,
                sources_config=sources_config,
                policy_ids=load_registry(context.storage_root).policy_ids(),
            )
        )

    @profile_app.command("create", help="从 YAML 创建 Profile（默认 draft）。")
    def create(
        file: Path,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        try:
            payload = yaml.safe_load(file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Profile YAML must contain a mapping")
            store = _store(config, root)
            profile = create_profile(store, payload)
        except (OSError, ValueError, RdhError) as exc:
            render_error(exc if isinstance(exc, RdhError) else RdhError(str(exc)))
            raise typer.Exit(code=1) from exc
        _print(
            {
                "profile": profile.model_dump(mode="json"),
                "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
            }
        )

    @profile_app.command("update", help="从 YAML 以新版本更新 Profile。")
    def update(
        profile_id: str,
        file: Path,
        expected_version: Annotated[int | None, typer.Option("--expected-version", min=1)] = None,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        try:
            raw = yaml.safe_load(file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Profile YAML must contain a mapping")
            changes = {
                key: value
                for key, value in raw.items()
                if key not in {"profile_id", "version", "created_at", "expected_version"}
            }
            expected = (
                expected_version if expected_version is not None else raw.get("expected_version")
            )
            store = _store(config, root)
            profile = update_profile(store, profile_id, changes, expected_version=expected)
        except (OSError, ValueError, RdhError) as exc:
            render_error(exc if isinstance(exc, RdhError) else RdhError(str(exc)))
            raise typer.Exit(code=1) from exc
        _print(
            {
                "profile": profile.model_dump(mode="json"),
                "path": str(store.user_dir / f"{profile.profile_id}.v{profile.version}.yaml"),
            }
        )
