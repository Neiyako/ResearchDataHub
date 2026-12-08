"""本地应用组合根：配置、数据库、服务、适配器的唯一装配点。

CLI / MCP / HTTP API 都复用这里装配出来的对象（ADR-0009：入口不同，业务同一份）。
装配失败必须显式暴露：数据源配置缺失不影响应用启动，但相关接口会返回结构化
``sources_unavailable``，而不是假装"没有数据源"。
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from researchdatahub.api.approvals import ApprovalStore
from researchdatahub.benchmark.service import BenchmarkService
from researchdatahub.config.loader import load_defaults, load_sources_isolated
from researchdatahub.config.models import AppConfig, SourcesConfig
from researchdatahub.core.errors import RdhError
from researchdatahub.manifest.cli_service import DbTarget, resolve_db_target
from researchdatahub.manifest.connection import ManifestConnectionFactory
from researchdatahub.manifest.repository import SqliteManifestRepository
from researchdatahub.routing.registry import RouteExperienceRegistry
from researchdatahub.studio.conversation import PlanningConversationService, RouteProvider
from researchdatahub.studio.evidence import registry_capability_lookup
from researchdatahub.studio.providers import ProviderStore
from researchdatahub.studio.secrets import default_secret_store
from researchdatahub.studio.service import PlanStudioService
from researchdatahub.studio.store import StudioStore

__all__ = ["AppContext", "AppSettings", "Settings"]

_LOG = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[3]
"""``src/researchdatahub/api/context.py`` → 仓库根；用于在 cwd 不是仓库时兜底找配置。"""


def _default_config_path() -> Path:
    candidate = Path("configs/defaults.yaml")
    if candidate.is_file():
        return candidate
    fallback = _REPO_ROOT / "configs" / "defaults.yaml"
    return fallback if fallback.is_file() else candidate


def _default_sources_path() -> Path | None:
    for candidate in (Path("configs/sources.yaml"), Path("configs/sources.example.yaml")):
        if candidate.is_file():
            return candidate
    fallback = _REPO_ROOT / "configs" / "sources.yaml"
    if fallback.is_file():
        return fallback
    example = _REPO_ROOT / "configs" / "sources.example.yaml"
    return example if example.is_file() else None


@dataclass(frozen=True)
class AppSettings:
    """启动参数（环境变量/CLI 参数解析后传入）。"""

    config_path: Path | None = None
    sources_path: Path | None = None
    storage_root: str | None = None
    ai_home: Path | None = None
    include_disabled_sources: bool = False


Settings = AppSettings


@dataclass
class AppContext:
    """一次进程内的全部装配结果。创建即完成 DB 初始化（幂等）。"""

    settings: AppSettings
    app_config: AppConfig
    db_target: DbTarget
    factory: ManifestConnectionFactory
    store: StudioStore
    providers: ProviderStore
    studio: PlanStudioService
    benchmark: BenchmarkService
    conversations: PlanningConversationService
    storage_root: Path
    ai_home: Path
    approvals: ApprovalStore = field(default_factory=ApprovalStore)
    route_registry: RouteExperienceRegistry | None = None
    sources_config: SourcesConfig | None = None
    sources_error: str | None = None
    #: 单个数据源加载失败的原因（source_id → 不含密钥的说明）。缺一个源的凭据
    #: 只让该源不可用，其余源照常工作。
    sources_errors: dict[str, str] = field(default_factory=dict)
    adapter_override: Sequence[Any] | None = None
    transport_override: Sequence[Any] | None = None
    extras: dict[str, Any] = field(default_factory=dict)
    _source_registry: Any = field(default=None, repr=False)
    _progress_broker: Any = field(default=None, repr=False)
    _progress_journal: Any = field(default=None, repr=False)
    _progress_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # -- 实时进度 -------------------------------------------------------- #
    def progress_bus(self) -> Any:
        """进程内事件总线（首次访问时创建；生命周期事件写入 SQLite 日志）。"""
        from researchdatahub.progress import EventBroker, ProgressJournal

        if self._progress_broker is None:
            with self._progress_lock:
                if self._progress_broker is None:
                    journal = ProgressJournal(self.db_target.db_path)
                    self._progress_journal = journal
                    self._progress_broker = EventBroker(journal=journal)
        return self._progress_broker

    def new_progress_recorder(self, *, job_id: str | None = None) -> Any:
        """为一次下载作业创建记录器（共享全局总线，携带 job_id）。"""
        from researchdatahub.progress import ProgressRecorder

        return ProgressRecorder(self.progress_bus(), job_id=job_id)

    def progress_events_since(self, since: int, *, limit: int = 2000) -> list[dict[str, Any]]:
        """回放 ``sequence > since`` 的事件：内存优先，缺口由 SQLite 日志补齐。

        进度事件不落库，因此跨重启只能回放生命周期事件；实时字节数由快照里的
        ``live`` 叠加给出，不需要回放每一条进度。
        """
        bus = self.progress_bus()
        memory, _gap = bus.events_since(since)
        merged: dict[int, dict[str, Any]] = {event.sequence: event.to_dict() for event in memory}
        journal = self._progress_journal
        if journal is not None:
            for row in journal.read_since(since, limit=limit):
                merged.setdefault(int(row["sequence"]), row)
        ordered = [merged[key] for key in sorted(merged)]
        return ordered[: max(1, limit)]

    def close_progress(self) -> None:
        """关闭总线与日志写入线程（应用退出时调用）。"""
        broker, journal = self._progress_broker, self._progress_journal
        self._progress_broker = None
        self._progress_journal = None
        if broker is not None:
            broker.close()
        if journal is not None:
            journal.close()

    # -- 按源执行域 ------------------------------------------------------ #
    def execution_registry(self) -> Any:
        """数据源执行域注册表（进程内单例；首次访问时创建）。"""
        from researchdatahub.scheduler.source_isolation import SourceExecutionRegistry

        if self._source_registry is None:
            self._source_registry = SourceExecutionRegistry()
            self._source_registry.hydrate(self._source_runtime_rows())
        return self._source_registry

    def _source_runtime_rows(self) -> dict[str, dict[str, object]]:
        try:
            with contextlib.closing(self.factory.connect()) as connection:
                rows = connection.execute(
                    "SELECT source_id, paused, health, last_error, updated_at FROM source_runtime"
                ).fetchall()
        except Exception:  # 旧库 / 未迁移：退回空状态，不伪造
            return {}
        return {
            str(row[0]): {
                "paused": bool(row[1]),
                "health": str(row[2]),
                "last_error": None if row[3] is None else str(row[3]),
                "updated_at": str(row[4]),
            }
            for row in rows
        }

    # -- 仓库 ------------------------------------------------------------ #
    def repository(self) -> SqliteManifestRepository:
        """打开一个 Manifest 仓库（每个调用方持有并关闭自己的连接）。"""
        from researchdatahub.manifest.cli_service import open_manifest

        return open_manifest(self.db_target)

    # -- 适配器 ---------------------------------------------------------- #
    def registry(self) -> Any:
        """构建数据源注册表；未配置 sources 时抛 ``RdhError``。"""
        from researchdatahub.sources.registry import SourceRegistry

        if self.sources_config is None:
            raise RdhError(
                "数据源配置不可用",
                detail={"error": self.sources_error or "configs/sources.yaml 不存在"},
            )
        return SourceRegistry.with_defaults().build(
            self.sources_config, include_disabled=self.settings.include_disabled_sources
        )

    def adapters(self) -> Sequence[Any]:
        """已启用数据源的适配器列表（供规划器使用）。"""
        if self.adapter_override is not None:
            return list(self.adapter_override)
        registry = self.registry()
        return [entry.adapter for entry in registry.entries if entry.enabled]

    def agent_runtime(self) -> Any:
        """Agent Enablement 的只读运行时视图（数据根与配置根分开）。"""
        from researchdatahub.enablement.runtime import AgentRuntime
        from researchdatahub.sources.registry import SourceRegistry

        try:
            registry = self.registry()
        except RdhError:
            registry = SourceRegistry.with_defaults()
        return AgentRuntime(
            storage_root=self.storage_root,
            app_config=self.app_config,
            sources_config=self.sources_config,
            registry=registry,
            adapters=(),
            db_path=self.db_target.db_path,
            home=self.ai_home,
        )

    def storage_config(self) -> Any:
        """存储配置：``defaults.storage`` 的副本，根目录已应用启动覆盖。"""
        return self.app_config.defaults.storage.model_copy(update={"root": str(self.storage_root)})

    # -- 数据根（用户可改） ---------------------------------------------- #
    def storage_settings(self) -> Any:
        """读取用户选择的存储设置（``<ai_home>/storage.json``）。"""
        from researchdatahub.storage.settings import load_storage_settings

        return load_storage_settings(self.ai_home)

    def save_storage_settings(self, *, default_root: str | None) -> Any:
        """持久化用户选择的新数据默认根；**不搬动任何已存在的数据**。"""
        from researchdatahub.storage.settings import (
            StorageSettings,
            load_storage_settings,
            save_storage_settings,
        )

        current = load_storage_settings(self.ai_home)
        updated = save_storage_settings(
            self.ai_home,
            StorageSettings(default_root=default_root, per_project=dict(current.per_project)),
        )
        # 让对话服务的默认落盘位置立即跟随（新计划用新根，老计划用确认时的快照）。
        self.conversations.set_default_storage_root(self.default_data_root())
        return updated

    def default_data_root(self, *, project: str | None = None, override: str | None = None) -> str:
        """解析新下载计划的数据根：任务覆盖 > 项目 > 全局设置 > 启动配置。"""
        from researchdatahub.storage.settings import resolve_data_root

        return resolve_data_root(
            self.storage_settings(),
            override=override,
            project=project,
            fallback=str(self.storage_root),
        )

    def transports(self, *, on_progress: Callable[[Any], None] | None = None) -> Sequence[Any]:
        """传输适配器；调用方负责关闭。``on_progress`` 用于实时进度回调。"""
        if self.transport_override is not None:
            return list(self.transport_override)
        from researchdatahub.transfer.cds_api import CdsApiTransport
        from researchdatahub.transfer.http import HttpTransportAdapter
        from researchdatahub.transfer.retry import RetryPolicy
        from researchdatahub.transfer.s3 import S3TransportAdapter

        retry = RetryPolicy.from_config(self.app_config.defaults.retry)
        transfer_config = self.app_config.defaults.transfer
        proxy = self.proxy_url()
        return (
            HttpTransportAdapter(
                config=transfer_config,
                retry=retry,
                on_progress=on_progress,
                proxy=proxy,
                trust_env=False,
            ),
            S3TransportAdapter(
                config=transfer_config,
                s3_config=transfer_config.s3,
                retry=retry,
                on_progress=on_progress,
            ),
            CdsApiTransport(
                config=transfer_config,
                retry=retry,
                on_progress=on_progress,
                proxy=proxy,
                trust_env=False,
            ),
        )

    def close_transports(self, transports: Sequence[Any]) -> None:
        """尽力关闭全部传输适配器。"""
        for adapter in transports:
            try:
                adapter.close()
            except RdhError as exc:  # 关闭失败只记录，不遮住主流程
                _LOG.warning("closing transport %s failed: %s", type(adapter).__name__, exc)

    def proxy_url(self) -> str | None:
        """用户选择下**实际生效**的代理；``None`` 表示直连。

        传输层必须显式传入该值并关闭 ``trust_env``，否则 ``mode=none`` 仍会被
        ``HTTPS_PROXY`` 等环境变量劫持，界面显示与真实出网路径不一致。
        """
        from researchdatahub.network.proxy import effective_proxy

        return effective_proxy(self.ai_home)

    def source_proxy(self, source_id: str) -> str | None:
        """该数据源显式配置的代理 URL（未配置时返回 ``None``，走系统代理）。"""
        if self.sources_config is None:
            return None
        config = self.sources_config.sources.get(source_id)
        if config is None:
            return None
        value = config.extensions.get("network.proxy")
        return value if isinstance(value, str) and value.strip() else None

    def transports_for_source(
        self,
        source_id: str,
        *,
        on_progress: Callable[[Any], None] | None = None,
    ) -> Sequence[Any]:
        """构建该数据源**专属**的传输实例（独立连接池与代理）。

        与 :meth:`transports` 的差别只有两处：``proxy`` 按源注入、每次调用返回新实例。
        一个源的代理配错只会让该源失败（第三轮 §3.4 场景 6）。
        ``on_progress`` 在本地应用里由作业级进度记录器传入。
        """
        if self.transport_override is not None:
            return list(self.transport_override)
        from researchdatahub.transfer.cds_api import CdsApiTransport
        from researchdatahub.transfer.http import HttpTransportAdapter
        from researchdatahub.transfer.retry import RetryPolicy
        from researchdatahub.transfer.s3 import S3TransportAdapter

        retry = RetryPolicy.from_config(self.app_config.defaults.retry)
        transfer_config = self.app_config.defaults.transfer
        # 源级代理优先；否则采用用户选择的全局代理（system/manual/none 已归一）。
        proxy = self.source_proxy(source_id) or self.proxy_url()
        return (
            HttpTransportAdapter(
                config=transfer_config,
                retry=retry,
                proxy=proxy,
                trust_env=False,
                on_progress=on_progress,
            ),
            S3TransportAdapter(
                config=transfer_config,
                s3_config=transfer_config.s3,
                retry=retry,
                on_progress=on_progress,
            ),
            CdsApiTransport(
                config=transfer_config,
                retry=retry,
                on_progress=on_progress,
                proxy=proxy,
                trust_env=False,
            ),
        )

    # -- 展示 ------------------------------------------------------------ #
    def describe(self) -> dict[str, object]:
        """健康检查用的装配摘要（不含任何凭据；只读，不触发迁移）。"""
        from researchdatahub.manifest.connection import read_schema_version

        version: int | None = None
        try:
            with contextlib.closing(self.factory.connect()) as connection:
                version = read_schema_version(connection)
        except RdhError:  # 数据库不可用不影响健康检查返回其它事实
            version = None
        return {
            "db_path": str(self.db_target.db_path),
            "storage_root": str(self.storage_root),
            "ai_home": str(self.ai_home),
            "sources_ready": self.sources_config is not None,
            "sources_error": self.sources_error,
            # 单源故障不影响整体就绪；界面按源提示，而不是整段停摆。
            "sources_errors": dict(self.sources_errors),
            "sources_degraded": sorted(self.sources_errors),
            "schema_version": version,
        }


def build_context(settings: AppSettings | None = None) -> AppContext:
    """装配应用上下文。

    Raises
    ------
    ConfigError
        ``defaults.yaml`` 缺失或非法。
    """
    resolved = settings or AppSettings()
    config_path = resolved.config_path or _default_config_path()
    app_config = load_defaults(config_path)
    root_override = resolved.storage_root or str(app_config.defaults.storage.root)
    db_target = resolve_db_target(defaults_path=config_path, storage_root=root_override)

    factory = ManifestConnectionFactory(db_target.db_path, config=app_config.defaults.manifest)
    # 应用启动等价于 `rdh db init`：建目录 + 幂等迁移。目录不存在时 SQLite 不会自己创建。
    db_target.db_path.parent.mkdir(parents=True, exist_ok=True)
    factory.initialize()

    storage_root = Path(root_override).expanduser().resolve(strict=False)
    ai_home = (resolved.ai_home or storage_root).expanduser().resolve(strict=False)

    store = StudioStore(factory)
    secrets = default_secret_store(ai_home)
    providers = ProviderStore(ai_home, secrets=secrets)
    route_registry = RouteExperienceRegistry(ai_home / "routes.json")
    from researchdatahub.policy import build_engine

    policy_engine = build_engine(ai_home)
    studio = PlanStudioService(
        store,
        capability_lookup=registry_capability_lookup(route_registry),
        policy_engine=policy_engine,
    )
    benchmark = BenchmarkService(store)

    from researchdatahub.storage.settings import load_storage_settings, resolve_data_root

    data_root = resolve_data_root(load_storage_settings(ai_home), fallback=str(storage_root))
    conversations = PlanningConversationService(
        store,
        providers,
        route_provider=RouteProvider(),
        storage_root=data_root,
    )

    sources_config: SourcesConfig | None = None
    sources_error: str | None = None
    sources_errors: dict[str, str] = {}
    sources_path = resolved.sources_path or _default_sources_path()
    if sources_path is not None and sources_path.is_file():
        # 按源隔离：一个源的凭据缺失不能拖垮其它源（否则 CDS 缺 key 会让 NCAR 也不可用）。
        loaded = load_sources_isolated(sources_path)
        sources_config = loaded.config
        sources_error = loaded.error
        sources_errors = dict(loaded.errors)
        if sources_errors:
            _LOG.warning(
                "部分数据源配置不可用（其它源照常工作）：%s",
                ", ".join(loaded.failed_ids),
            )
        if sources_error is not None:
            _LOG.warning("数据源配置加载失败：%s", sources_error)
    else:
        sources_error = "未找到 sources.yaml / sources.example.yaml"

    context = AppContext(
        settings=resolved,
        app_config=app_config,
        db_target=db_target,
        factory=factory,
        store=store,
        providers=providers,
        studio=studio,
        benchmark=benchmark,
        conversations=conversations,
        storage_root=storage_root,
        ai_home=ai_home,
        route_registry=route_registry,
        sources_config=sources_config,
        sources_error=sources_error,
        sources_errors=sources_errors,
    )
    # 工具需要完整的 AppContext；在构造完成后注入，避免装配期循环依赖。
    from researchdatahub.api.toolbox import LocalToolbox

    toolbox = LocalToolbox(context)
    context.conversations.configure_tools(toolbox.specs, toolbox.run)
    # 路线只能由本地配置与适配器发现，AI 不参与生成。
    from researchdatahub.api.routing_service import LocalRouteProvider

    context.conversations.configure_route_provider(LocalRouteProvider(context))
    return context
