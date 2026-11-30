"""``rdh policy``：查看策略、对计划事实求值、校验已落库计划。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from researchdatahub.cli._console import con_console, render_error
from researchdatahub.cli._services import load_context, open_repository
from researchdatahub.core.errors import RdhError
from researchdatahub.policy import (
    PlanFacts,
    build_engine,
    evaluate_acquisition_plan,
    load_registry,
)

__all__ = ["register_policy_commands"]

_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="defaults.yaml 路径。"),
]
_RootOption = Annotated[str | None, typer.Option("--root", help="覆盖 storage.root。")]


def _print(payload: dict[str, Any]) -> None:
    con_console.print_json(json.dumps(payload, ensure_ascii=False))


def register_policy_commands(app: typer.Typer) -> None:
    """注册 ``rdh policy`` 命令组。"""
    policy_app = typer.Typer(no_args_is_help=True, help="版本化 Policy Registry 与求值。")
    app.add_typer(policy_app, name="policy")

    @policy_app.command("list", help="列出有效策略。")
    def list_policies(
        source: Annotated[str | None, typer.Option("--source", help="按数据源过滤。")] = None,
        dataset: Annotated[str | None, typer.Option("--dataset", help="按数据集过滤。")] = None,
        scope: Annotated[str | None, typer.Option("--scope", help="按作用域过滤。")] = None,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        context = load_context(config_path=config, storage_root=root)
        registry = load_registry(context.storage_root)
        items = [
            policy.model_dump(mode="json")
            for policy in registry.policies
            if (source is None or policy.source in (None, source))
            and (dataset is None or policy.dataset in (None, dataset))
            and (scope is None or policy.scope.value == scope)
        ]
        _print(
            {
                "registry_version": registry.version,
                "count": len(items),
                "policies": items,
                "issues": [issue.as_dict() for issue in registry.issues],
            }
        )

    @policy_app.command("show", help="查看单条策略。")
    def show(
        policy_id: str,
        version: Annotated[int | None, typer.Option("--version", min=1)] = None,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        context = load_context(config_path=config, storage_root=root)
        registry = load_registry(context.storage_root)
        try:
            policy = registry.get(policy_id, version=version)
        except KeyError as exc:
            typer.echo(f"错误：未找到策略 {policy_id!r}", err=True)
            raise typer.Exit(code=1) from exc
        _print({"policy": policy.model_dump(mode="json"), "registry_version": registry.version})

    @policy_app.command("evaluate", help="对计划事实求值（不落库）。")
    def evaluate(
        source: Annotated[
            list[str] | None, typer.Option("--source", help="数据源 ID，可重复。")
        ] = None,
        dataset: Annotated[str | None, typer.Option("--dataset", help="数据集 ID。")] = None,
        dataset_version: Annotated[str | None, typer.Option("--dataset-version")] = None,
        variables: Annotated[
            str | None, typer.Option("--variables", help="逗号分隔变量名。")
        ] = None,
        level_count: Annotated[int | None, typer.Option("--level-count", min=1)] = None,
        window_hours: Annotated[float | None, typer.Option("--window-hours", min=0.01)] = None,
        request_count: Annotated[int | None, typer.Option("--request-count", min=0)] = None,
        concurrency: Annotated[int | None, typer.Option("--concurrency", min=1)] = None,
        granularity: Annotated[str | None, typer.Option("--granularity", help="拆分粒度。")] = None,
        probe_size: Annotated[
            bool, typer.Option("--probe-size", help="是否请求尺寸探测。")
        ] = False,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        context = load_context(config_path=config, storage_root=root)
        facts = PlanFacts(
            source_ids=tuple(source or ()),
            dataset_id=dataset,
            dataset_version=dataset_version,
            variables=tuple(item.strip() for item in (variables or "").split(",") if item.strip()),
            level_count=level_count,
            total_window_hours=window_hours,
            request_count=request_count,
            concurrency=concurrency,
            split_granularity=granularity,
            probe_size=probe_size,
        )
        evaluation = build_engine(context.storage_root).evaluate(facts)
        _print({"evaluation": evaluation.as_dict()})
        if not evaluation.ok:
            raise typer.Exit(code=1)

    @policy_app.command("validate-plan", help="校验已落库的采集计划。")
    def validate_plan(
        plan_id: str,
        config: _ConfigOption = None,
        root: _RootOption = None,
    ) -> None:
        try:
            context = load_context(config_path=config, storage_root=root)
            with open_repository(context) as repository:
                plan = repository.load_plan(plan_id)
            evaluation = evaluate_acquisition_plan(build_engine(context.storage_root), plan)
        except RdhError as exc:
            render_error(exc)
            raise typer.Exit(code=1) from exc
        _print({"plan_id": plan_id, "evaluation": evaluation.as_dict()})
        if not evaluation.ok:
            raise typer.Exit(code=1)
