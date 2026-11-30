"""与组合根解耦的只读运行时视图。

CLI 的 :class:`~researchdatahub.cli._services.CliContext` 与 MCP 的
:class:`~researchdatahub.interfaces.mcp.context.McpContext` 字段形状不同，但 Agent
层只需要其中一小部分。这里定义一个最小结构 + 两个 duck-typed 适配器，避免 Agent
包反向依赖接口层。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from researchdatahub.config.models import AppConfig, SourcesConfig
from researchdatahub.core.ports import DataSourceAdapter
from researchdatahub.sources.registry import SourceRegistry

__all__ = ["AgentRuntime", "RuntimeLike", "from_context"]


class _ContextLike(Protocol):
    """CLI/MCP 两个组合根共有的最小字段集合（结构类型，不要求继承）。"""

    app_config: AppConfig
    sources_config: SourcesConfig | None
    storage_root: Path
    registry: SourceRegistry


class _McpLike(_ContextLike, Protocol):
    """MCP 额外提供 ``adapters`` 与 ``db_path``（CLI 通过 registry 派生）。"""

    adapters: tuple[DataSourceAdapter, ...]
    db_path: Path


@dataclass(frozen=True)
class AgentRuntime:
    """Agent 层所需的只读运行时快照。"""

    storage_root: Path
    app_config: AppConfig
    sources_config: SourcesConfig | None = None
    registry: SourceRegistry = field(default_factory=SourceRegistry.with_defaults)
    adapters: tuple[DataSourceAdapter, ...] = ()
    db_path: Path | None = None

    @property
    def dataset_entries(self) -> dict[str, tuple[str, ...]]:
        """配置层声明的 ``逻辑数据集 -> 数据源 ID``（不访问远端）。"""
        if self.sources_config is None:
            return {}
        declared: dict[str, list[str]] = {}
        for source_id, config in self.sources_config.sources.items():
            for dataset_id in config.datasets:
                declared.setdefault(dataset_id, []).append(source_id)
        return {key: tuple(sorted(value)) for key, value in declared.items()}


def from_context(context: _ContextLike | Any) -> AgentRuntime:
    """把 CLI/MCP 组合根适配成 :class:`AgentRuntime`（只读，不改变原对象）。"""
    adapters = getattr(context, "adapters", ())
    db_path = getattr(context, "db_path", None)
    registry = getattr(context, "registry", None)
    return AgentRuntime(
        storage_root=Path(context.storage_root),
        app_config=context.app_config,
        sources_config=getattr(context, "sources_config", None),
        registry=registry if registry is not None else SourceRegistry.with_defaults(),
        adapters=tuple(adapters),
        db_path=None if db_path is None else Path(db_path),
    )
