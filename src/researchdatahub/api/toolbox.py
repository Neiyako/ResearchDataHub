"""AI 可调用的本地工具：只读查询 + 一次显式连通性测试。

设计原则
--------
* 模型只能通过这张白名单操作 RDH；**没有**任意 SQL、Shell 或 Python 执行入口。
* 所有工具走已有 Service/Repository，不直接拼 SQL。
* 默认只读；唯一有外部副作用的是 ``test_source_connection``（发一次 GET），
  它的描述里明确写了这一点。
* 派发下载、删除文件、修改凭据等动作**不在工具列表里**——这些必须由用户在界面上确认。
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

from researchdatahub.api.context import AppContext
from researchdatahub.api.routing_service import describe_sources
from researchdatahub.api.source_setup import SOURCE_PRESETS, preset_status, probe_endpoint
from researchdatahub.api.views import download_snapshot, task_rows
from researchdatahub.core.errors import RdhError
from researchdatahub.network.proxy import describe_proxy, probe_proxy
from researchdatahub.studio.llm import ToolSpec
from researchdatahub.studio.providers import public_view
from researchdatahub.studio.validator import probe_storage

__all__ = ["TOOL_SPECS", "LocalToolbox"]

_EMPTY_PARAMS: Mapping[str, object] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}
_SOURCE_ID: Mapping[str, object] = {"type": "string", "enum": ["ncar", "cds", "gee"]}


def _as_dict(value: object) -> dict[str, object]:
    """把工具结果里的 JSON 片段收窄成 dict（不猜结构，只做类型收窄）。"""
    return value if isinstance(value, dict) else {}


def _as_dicts(value: object) -> list[dict[str, object]]:
    """收窄成 ``list[dict]``；非列表/非字典元素被丢弃。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _as_int(value: object, default: int = 0) -> int:
    """把 JSON 数字收窄成 int；布尔与无法解析的值退回默认值。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _object(
    properties: Mapping[str, object], required: list[str] | None = None
) -> dict[str, object]:
    schema: dict[str, object] = {
        "type": "object",
        "properties": dict(properties),
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="list_data_sources",
        description="列出已配置的数据源及其实现/配置状态。不发起网络请求。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="get_source_status",
        description="查看单个数据源（ncar/cds/gee）的认证方式、配置状态与下一步建议。",
        parameters=_object({"source_id": _SOURCE_ID}, ["source_id"]),
    ),
    ToolSpec(
        name="test_source_connection",
        description=(
            "对该数据源端点发起一次真实 GET，判断本机能否连接。"
            "会访问网络，不代表认证通过。"
        ),
        parameters=_object({"source_id": _SOURCE_ID}, ["source_id"]),
    ),
    ToolSpec(
        name="get_storage_config",
        description="读取当前数据保存根目录、剩余磁盘空间与最低空间阈值。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="list_ai_providers",
        description="列出已配置的 AI 服务（不含密钥），并指出默认规划服务。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="list_download_tasks",
        description="列出最近的下载任务及其状态、已下载字节。",
        parameters=_object({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
    ),
    ToolSpec(
        name="get_download_snapshot",
        description="查看下载中心总体状态：各状态任务数、总速度与预计剩余时间。",
        parameters=_object({"plan_id": {"type": "string"}}),
    ),
    ToolSpec(
        name="list_plans",
        description="列出已生成的下载计划及其状态（草稿/已确认/执行中）。",
        parameters=_object({"status": {"type": "string"}}),
    ),
    ToolSpec(
        name="get_environment_status",
        description=(
            "汇总环境状态：数据源配置、AI 服务、存储目录与代理。"
            "用于回答『为什么不能下载』或『还差什么配置』。不发起网络请求。"
        ),
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="validate_storage_path",
        description="检查某个目录能否作为数据保存位置（是否存在、可写、剩余空间）。不创建目录。",
        parameters=_object({"path": {"type": "string"}}, ["path"]),
    ),
    ToolSpec(
        name="probe_network",
        description="用当前生效的代理配置访问一个公开端点，判断网络链路是否可用，并报告代理状态。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="propose_action",
        description=(
            "提议一个需要用户确认的动作（不会立即执行）。可用动作："
            "dispatch_download（确认并开始下载计划）、"
            "set_default_provider（切换默认 AI 服务）、"
            "set_proxy（切换代理模式）、"
            "retry_failed_files（重试某个任务的失败文件）、"
            "pause_source（暂停/恢复某个数据源）、"
            "set_storage_root（修改新下载的默认保存位置）、"
            "cleanup_task_files（删除某个任务的本地文件）、"
            "archive_task_record（从下载中心移除/恢复记录）。返回 approval_id，界面会显示确认卡片。"
        ),
        parameters=_object(
            {
                "action": {
                    "type": "string",
                    "enum": [
                        "dispatch_download",
                        "set_default_provider",
                        "set_proxy",
                        "retry_failed_files",
                        "pause_source",
                        "set_storage_root",
                        "cleanup_task_files",
                        "archive_task_record",
                    ],
                },
                "plan_id": {"type": "string"},
                "provider_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["system", "manual", "none"]},
                "url": {"type": "string"},
                "view_id": {"type": "string"},
                "source_id": {"type": "string"},
                "paused": {"type": "boolean"},
                "path": {"type": "string"},
            },
            ["action"],
        ),
    ),
    # -- 工作区记忆（每次任务都要用） --------------------------------- #
    ToolSpec(
        name="recall_workspace_memory",
        description=(
            "检索本工作区的历史经验：失败原因、规避方式与已完成任务的最优路径。"
            "开始任何多步任务前先调用；query 写任务关键词（如数据源、变量、错误码）。"
            "记忆是历史主张，套用前要用当前工具结果复核。"
        ),
        parameters=_object(
            {
                "query": {"type": "string", "description": "检索关键词；省略则返回最近记忆。"},
                "kind": {
                    "type": "string",
                    "enum": ["failure", "success", "best_path", "warning"],
                    "description": "只看某一类记忆。",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            }
        ),
    ),
    ToolSpec(
        name="remember_workspace_memory",
        description=(
            "记录本次任务的经验，供以后复用。任务结束（成功或失败）后必须调用。"
            "失败写错误现象、原因与规避方式；成功写达成结果的最短路径与验证证据。"
            "禁止写入 API Key、Cookie、令牌或任何凭据。"
        ),
        parameters=_object(
            {
                "kind": {
                    "type": "string",
                    "enum": ["failure", "success", "best_path", "warning"],
                },
                "summary": {"type": "string", "description": "一句话结论（必填）。"},
                "details": {"type": "string", "description": "可复用的细节/证据/规避步骤。"},
                "task": {"type": "string", "description": "任务或计划标识。"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "便于检索的标签，如数据源、变量、错误码。",
                },
                "plan_id": {"type": "string"},
            },
            ["kind", "summary"],
        ),
    ),
    # -- 排障工具（第三轮 §5.3） --------------------------------------- #
    ToolSpec(
        name="list_download_views",
        description="列出用户级下载任务（一份计划一个入口），含状态、进度、验证结论。",
        parameters=_object({"include_archived": {"type": "boolean"}}),
    ),
    ToolSpec(
        name="get_download_view",
        description="展开一个用户级下载任务：文件、验证结论、失败清单、重试记录与事件。",
        parameters=_object({"view_id": {"type": "string"}}, ["view_id"]),
    ),
    ToolSpec(
        name="get_failed_files",
        description="列出某个下载任务中失败/隔离的文件及原因，用于回答『为什么这批文件下载失败』。",
        parameters=_object({"view_id": {"type": "string"}}, ["view_id"]),
    ),
    ToolSpec(
        name="get_task_errors",
        description="读取单个底层任务的最近错误与事件（按 task_id）。",
        parameters=_object({"task_id": {"type": "string"}}, ["task_id"]),
    ),
    ToolSpec(
        name="get_source_metrics",
        description="读取各数据源的独立运行指标：吞吐、失败数、重试数、限流次数、健康状态。",
        parameters=_object({"source_id": _SOURCE_ID}),
    ),
    ToolSpec(
        name="get_source_queue_status",
        description="读取各数据源的独立队列长度与在途任务数（判断是否出现单源积压）。",
        parameters=_object({"source_id": _SOURCE_ID}),
    ),
    ToolSpec(
        name="get_source_worker_status",
        description="读取各数据源的在途 worker 数量与熔断状态（判断是否发生资源竞争）。",
        parameters=_object({"source_id": _SOURCE_ID}),
    ),
    ToolSpec(
        name="test_all_sources",
        description="依次对三个数据源发起真实连通性探测，返回每个源的结论与耗时。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="benchmark_source_download",
        description=(
            "对某个数据源发起一次有字节上限的真实下载测速（DNS/TCP/TLS/TTFB/吞吐）。"
            "会读取有限的真实字节，不会下载科研数据。"
        ),
        parameters=_object(
            {
                "source_id": _SOURCE_ID,
                "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 8388608},
            },
            ["source_id"],
        ),
    ),
    ToolSpec(
        name="get_storage_status",
        description="读取当前数据保存位置、状态根、剩余空间与用户自定义设置是否生效。",
        parameters=_EMPTY_PARAMS,
    ),
    ToolSpec(
        name="inspect_storage_space",
        description="检查某个路径是否存在、可写、剩余空间与挂载情况（外置盘未挂载会被指出）。",
        parameters=_object({"path": {"type": "string"}}, ["path"]),
    ),
    ToolSpec(
        name="diagnose_source_failure",
        description=(
            "诊断某个数据源为什么失败：配置状态、连通性、暂停/熔断、最近错误与失败任务。"
            "会发起一次真实连通性探测。"
        ),
        parameters=_object({"source_id": _SOURCE_ID}, ["source_id"]),
    ),
    ToolSpec(
        name="diagnose_slow_download",
        description="诊断下载变慢的原因：实测速度、速度窗口、各源吞吐、重试与限流计数。",
        parameters=_object({"view_id": {"type": "string"}}),
    ),
    ToolSpec(
        name="diagnose_download_integrity",
        description="诊断某次下载是否完整：文件数、校验通过/失败、失败原因、可执行动作。",
        parameters=_object({"view_id": {"type": "string"}}, ["view_id"]),
    ),
    ToolSpec(
        name="diagnose_storage_failure",
        description="诊断存储问题：路径是否可写、空间是否不足、外置盘是否挂载、失败任务归属。",
        parameters=_object({"view_id": {"type": "string"}}),
    ),
    ToolSpec(
        name="diagnose_task_failure",
        description="诊断单个底层任务：状态、尝试次数、错误码、关联事件与所属下载任务。",
        parameters=_object({"task_id": {"type": "string"}}, ["task_id"]),
    ),
)


class LocalToolbox:
    """把 :data:`TOOL_SPECS` 绑到当前 :class:`AppContext` 上执行。"""

    def __init__(self, context: AppContext) -> None:
        """``context`` 是应用组合根；工具不持有任何凭据明文。"""
        self._ctx = context

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        """暴露给模型的工具定义。"""
        return TOOL_SPECS

    def run(self, name: str, arguments: Mapping[str, object]) -> dict[str, object]:
        """执行工具；未知工具或参数错误返回结构化失败，不抛给模型。"""
        handler = {
            "list_data_sources": self._list_data_sources,
            "get_source_status": self._get_source_status,
            "test_source_connection": self._test_source_connection,
            "get_storage_config": self._get_storage_config,
            "list_ai_providers": self._list_ai_providers,
            "list_download_tasks": self._list_download_tasks,
            "get_download_snapshot": self._get_download_snapshot,
            "list_plans": self._list_plans,
            "get_environment_status": self._get_environment_status,
            "validate_storage_path": self._validate_storage_path,
            "probe_network": self._probe_network,
            "propose_action": self._propose_action,
            "recall_workspace_memory": self._recall_workspace_memory,
            "remember_workspace_memory": self._remember_workspace_memory,
            "list_download_views": self._list_download_views,
            "get_download_view": self._get_download_view,
            "get_failed_files": self._get_failed_files,
            "get_task_errors": self._get_task_errors,
            "get_source_metrics": self._get_source_metrics,
            "get_source_queue_status": self._get_source_queue_status,
            "get_source_worker_status": self._get_source_worker_status,
            "test_all_sources": self._test_all_sources,
            "benchmark_source_download": self._benchmark_source_download,
            "get_storage_status": self._get_storage_status,
            "inspect_storage_space": self._inspect_storage_space,
            "diagnose_source_failure": self._diagnose_source_failure,
            "diagnose_slow_download": self._diagnose_slow_download,
            "diagnose_download_integrity": self._diagnose_download_integrity,
            "diagnose_storage_failure": self._diagnose_storage_failure,
            "diagnose_task_failure": self._diagnose_task_failure,
        }.get(name)
        if handler is None:
            return {"ok": False, "error": f"unknown tool {name!r}"}
        try:
            return {"ok": True, "data": handler(arguments)}
        except RdhError as exc:
            return {"ok": False, "error": exc.message, "detail": exc.detail}

    # -- 数据源 ---------------------------------------------------------- #
    def _configured_ids(self) -> set[str]:
        return set(self._ctx.sources_config.sources) if self._ctx.sources_config else set()

    def _preset_view(self, preset: object) -> dict[str, object]:
        """单个预置源的状态：把该源的加载错误合并成 ``CONFIG_ERROR``。

        配置是按源隔离加载的，因此这里只影响出错的那一个源；模型看到的状态与
        数据源页一致，不会因为一个源缺凭据而认为"所有源都不可用"。
        """
        source_id = str(getattr(preset, "source_id", ""))
        view = dict(
            preset_status(
                preset,  # type: ignore[arg-type]
                configured=self._ctx.sources_config is not None,
                configured_ids=self._configured_ids(),
                error=self._ctx.sources_error,
            )
        )
        reason = self._ctx.sources_errors.get(source_id)
        if reason is not None:
            view.update(status="CONFIG_ERROR", status_label="配置错误", next_action=reason)
        return view

    def _list_data_sources(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        described = describe_sources(self._ctx)
        raw_sources = described.get("sources")
        sources = raw_sources if isinstance(raw_sources, list) else []
        presets = [self._preset_view(preset) for preset in SOURCE_PRESETS]
        return {
            "config_ready": described.get("ready", False),
            "config_error": described.get("error"),
            "config_errors": dict(self._ctx.sources_errors),
            "presets": [
                {
                    "source_id": item["source_id"],
                    "status": item["status"],
                    "status_label": item.get("status_label"),
                    "next_action": item.get("next_action"),
                    "implemented": item["implemented"],
                }
                for item in presets
            ],
            "adapters": [
                {
                    "source_id": source.get("source_id"),
                    "implemented": source.get("implemented"),
                    "enabled": source.get("enabled"),
                    "usable_routes": source.get("usable_routes"),
                }
                for source in sources
            ],
        }

    def _get_source_status(self, arguments: Mapping[str, object]) -> dict[str, object]:
        source_id = str(arguments.get("source_id") or "")
        preset = next((item for item in SOURCE_PRESETS if item.source_id == source_id), None)
        if preset is None:
            raise RdhError("unknown source", detail={"source_id": source_id})
        return self._preset_view(preset)

    def _test_source_connection(self, arguments: Mapping[str, object]) -> dict[str, object]:
        source_id = str(arguments.get("source_id") or "")
        preset = next((item for item in SOURCE_PRESETS if item.source_id == source_id), None)
        if preset is None:
            raise RdhError("unknown source", detail={"source_id": source_id})
        if not preset.implemented:
            return {
                "source_id": source_id,
                "state": "NOT_IMPLEMENTED",
                "probed": False,
                "note": "未实现的数据源不会发起任何请求。",
            }
        result = probe_endpoint(preset.probe_url)
        return {"source_id": source_id, "probed": True, **result}

    # -- 存储 ------------------------------------------------------------ #
    def _get_storage_config(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        usage = shutil.disk_usage(self._ctx.storage_root)
        storage = self._ctx.app_config.defaults.storage
        return {
            "root": str(self._ctx.storage_root),
            "free_gib": round(usage.free / 1024**3, 1),
            "total_gib": round(usage.total / 1024**3, 1),
            "free_space_floor_gb": storage.free_space_floor_gb,
            "raw_dir": storage.raw_dir,
        }

    # -- AI -------------------------------------------------------------- #
    def _list_ai_providers(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        default_id = self._ctx.providers.get_default()
        items = []
        for config in self._ctx.providers.list_all():
            view = dict(
                public_view(
                    config,
                    has_secret=self._ctx.providers.has_secret(config.provider_id),
                )
            )
            items.append(
                {
                    "provider_id": view["provider_id"],
                    "label": view["label"],
                    "has_secret": view["has_secret"],
                    "default_model": view["default_model"],
                    "is_default": view["provider_id"] == default_id,
                }
            )
        return {"providers": items, "default_provider_id": default_id}

    # -- 下载 ------------------------------------------------------------ #
    def _list_download_tasks(self, arguments: Mapping[str, object]) -> dict[str, object]:
        raw_limit = arguments.get("limit", 20)
        limit = int(raw_limit) if isinstance(raw_limit, (int, float, str)) else 20
        limit = max(1, min(limit, 50))
        rows = task_rows(self._ctx, limit=limit)
        return {
            "tasks": [
                {
                    "task_id": row.get("task_id"),
                    "plan_id": row.get("plan_id"),
                    "state": row.get("state"),
                    "file_name": row.get("file_name"),
                    "size_bytes": row.get("size_bytes"),
                    "source_id": row.get("source_id"),
                }
                for row in rows
            ]
        }

    def _get_download_snapshot(self, arguments: Mapping[str, object]) -> dict[str, object]:
        plan_id = arguments.get("plan_id")
        snapshot = download_snapshot(self._ctx, plan_id=str(plan_id) if plan_id else None)
        return {
            "counts": snapshot.get("counts"),
            "total_tasks": snapshot.get("total_tasks"),
            "expected_bytes": snapshot.get("expected_bytes"),
            "completed_bytes": snapshot.get("completed_bytes"),
            "throughput_bps": snapshot.get("throughput_bps"),
            "eta_seconds": snapshot.get("eta_seconds"),
            "active_workers": snapshot.get("active_workers"),
        }

    # -- 环境与动作 ------------------------------------------------------ #
    def _get_environment_status(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        described = describe_sources(self._ctx)
        presets = [self._preset_view(preset) for preset in SOURCE_PRESETS]
        usage = shutil.disk_usage(self._ctx.storage_root)
        proxy = describe_proxy(self._ctx.ai_home)
        proxy_system = proxy.get("system")
        system_configured = (
            proxy_system.get("configured") if isinstance(proxy_system, dict) else None
        )
        providers = self._ctx.providers.list_all()
        return {
            "sources_ready": described.get("ready", False),
            "sources_error": described.get("error"),
            "sources": [
                {
                    "source_id": item["source_id"],
                    "status": item["status"],
                    "implemented": item["implemented"],
                }
                for item in presets
            ],
            "providers": {
                "count": len(providers),
                "default_provider_id": self._ctx.providers.get_default(),
            },
            "storage": {
                "root": str(self._ctx.storage_root),
                "free_gib": round(usage.free / 1024**3, 1),
                "floor_gb": self._ctx.app_config.defaults.storage.free_space_floor_gb,
            },
            "proxy": {
                "mode": proxy["mode"],
                "effective": proxy["effective"],
                "system_configured": system_configured,
            },
        }

    def _validate_storage_path(self, arguments: Mapping[str, object]) -> dict[str, object]:
        raw = str(arguments.get("path") or "").strip()
        if not raw:
            raise RdhError("path is required")
        ok, detail = probe_storage(raw, create=False)
        free_gib = None
        if ok:
            try:
                usage = shutil.disk_usage(Path(raw).expanduser())
                free_gib = round(usage.free / 1024**3, 1)
            except OSError:
                free_gib = None
        return {"path": raw, "usable": ok, "detail": detail, "free_gib": free_gib}

    def _probe_network(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        view = describe_proxy(self._ctx.ai_home)
        view_system = view.get("system")
        system_configured = (
            view_system.get("configured") if isinstance(view_system, dict) else None
        )
        result = probe_proxy(self._ctx.ai_home)
        return {
            "proxy": {
                "mode": view["mode"],
                "effective": view["effective"],
                "system_configured": system_configured,
            },
            "probe": result,
        }

    def _recall_workspace_memory(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.agent.workspace_memory import WorkspaceMemoryStore

        query = arguments.get("query")
        kind = arguments.get("kind")
        raw_limit = arguments.get("limit")
        limit = 8 if not isinstance(raw_limit, int) else max(1, min(raw_limit, 20))
        store = WorkspaceMemoryStore(self._ctx.storage_root)
        entries = store.recall(
            str(query) if isinstance(query, str) and query.strip() else None,
            kind=str(kind) if isinstance(kind, str) and kind.strip() else None,
            limit=limit,
        )
        return {
            "path": str(store.path),
            "count": len(entries),
            "entries": [entry.as_dict() for entry in entries],
            "policy": "记忆是历史主张；套用前用当前工具结果复核。",
        }

    def _remember_workspace_memory(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.agent.workspace_memory import WorkspaceMemoryStore

        kind = str(arguments.get("kind") or "").strip()
        summary = str(arguments.get("summary") or "").strip()
        if not kind or not summary:
            raise RdhError("remember_workspace_memory requires kind and summary")
        raw_tags = arguments.get("tags")
        tags = [str(item) for item in raw_tags] if isinstance(raw_tags, list) else []
        plan_id = arguments.get("plan_id")
        store = WorkspaceMemoryStore(self._ctx.storage_root)
        entry = store.record(
            kind=kind,
            task=str(arguments.get("task") or ""),
            summary=summary,
            details=str(arguments.get("details") or ""),
            tags=tags,
            plan_id=str(plan_id) if isinstance(plan_id, str) and plan_id else None,
        )
        return {"entry": entry.as_dict(), "path": str(store.path)}

    def _propose_action(self, arguments: Mapping[str, object]) -> dict[str, object]:
        action = str(arguments.get("action") or "")
        params: dict[str, object] = {}
        summary = ""
        if action == "dispatch_download":
            plan_id = str(arguments.get("plan_id") or "")
            if not plan_id:
                raise RdhError("plan_id is required for dispatch_download")
            plan = self._ctx.studio.get(plan_id)
            params = {"plan_id": plan_id}
            summary = f"确认并开始下载：{plan.title}（{plan_id}）"
        elif action == "set_default_provider":
            provider_id = str(arguments.get("provider_id") or "")
            if not provider_id:
                raise RdhError("provider_id is required")
            config = self._ctx.providers.get(provider_id)
            params = {"provider_id": provider_id}
            summary = f"把默认 AI 服务切换为 {config.label}"
        elif action == "set_proxy":
            mode = str(arguments.get("mode") or "")
            if mode not in {"system", "manual", "none"}:
                raise RdhError("mode must be system, manual or none")
            url = arguments.get("url")
            if mode == "manual":
                if not isinstance(url, str) or not url.startswith(
                    ("http://", "https://", "socks5://", "socks5h://")
                ):
                    raise RdhError("manual mode requires an http(s)/socks5 url")
                params = {"mode": mode, "url": url}
                summary = "代理模式改为手动"
            else:
                params = {"mode": mode, "url": None}
                summary = "代理模式改为" + ("跟随系统" if mode == "system" else "不使用代理")
        elif action == "retry_failed_files":
            view_id = str(arguments.get("view_id") or "")
            if not view_id:
                raise RdhError("view_id is required for retry_failed_files")
            detail = self._require_view(view_id)
            failed = [
                item
                for item in _as_dicts(detail.get("tasks"))
                if item.get("state") in ("FAILED", "QUARANTINED")
            ]
            if not failed:
                raise RdhError("no failed files to retry", detail={"view_id": view_id})
            params = {"view_id": view_id}
            summary = f"重试 {len(failed)} 个失败文件（{view_id}）"
        elif action == "pause_source":
            source_id = str(arguments.get("source_id") or "")
            if not source_id:
                raise RdhError("source_id is required for pause_source")
            paused = bool(arguments.get("paused", True))
            params = {"source_id": source_id, "paused": paused}
            summary = f"{'暂停' if paused else '恢复'}数据源 {source_id}"
        elif action == "set_storage_root":
            path = arguments.get("path")
            if not isinstance(path, str) or not path.strip():
                raise RdhError("path is required for set_storage_root")
            from researchdatahub.storage.settings import probe_directory

            probe = probe_directory(path)
            if probe["status"] not in ("VALID", "NOT_EXISTS"):
                raise RdhError(
                    "storage path is not usable", detail={"probe": probe}
                )
            params = {"path": path.strip()}
            summary = f"把新下载的默认保存位置改为 {path.strip()}"
        elif action == "cleanup_task_files":
            view_id = str(arguments.get("view_id") or "")
            if not view_id:
                raise RdhError("view_id is required for cleanup_task_files")
            detail = self._require_view(view_id)
            files = detail.get("files") or []
            params = {"view_id": view_id}
            summary = f"删除 {view_id} 的本地文件（记录保留，不可恢复）"
            del files
        elif action == "archive_task_record":
            view_id = str(arguments.get("view_id") or "")
            if not view_id:
                raise RdhError("view_id is required for archive_task_record")
            archived = bool(arguments.get("archived", True))
            params = {"view_id": view_id, "archived": archived}
            summary = ("从下载中心移除记录" if archived else "恢复记录") + f"（{view_id}）"
        else:
            raise RdhError("unsupported action", detail={"action": action})

        approval = self._ctx.approvals.create(action, params, summary)
        return {
            "approval_id": approval.approval_id,
            "action": action,
            "summary": summary,
            "requires_confirmation": True,
            "expires_in_seconds": 900,
        }

    def _list_plans(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.studio.models import PlanStatus

        raw_status = arguments.get("status")
        plan_status: PlanStatus | None = None
        if raw_status:
            try:
                plan_status = PlanStatus(str(raw_status))
            except ValueError as exc:
                raise RdhError(
                    "unknown plan status", detail={"status": str(raw_status)}
                ) from exc
        plans = self._ctx.store.list_plans(limit=20, status=plan_status)
        return {
            "plans": [
                {
                    "plan_id": plan.plan_id,
                    "title": plan.title,
                    "status": plan.status.value,
                    "version": plan.current_version,
                }
                for plan in plans
            ]
        }

    # -- 用户级下载视图 -------------------------------------------------- #
    def _list_download_views(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.api.task_view import collect_views

        include_archived = bool(arguments.get("include_archived") or False)
        views = collect_views(self._ctx, include_archived=include_archived)
        return {
            "views": [
                {
                    "view_id": item.view_id,
                    "title": item.title,
                    "status": item.status,
                    "status_label": item.status_label,
                    "total_files": item.total_files,
                    "completed_files": item.completed_files,
                    "failed_files": item.failed_files,
                    "integrity": item.integrity,
                    "source_ids": list(item.source_ids),
                }
                for item in views[:30]
            ]
        }

    def _require_view(self, view_id: str) -> dict[str, object]:
        from researchdatahub.api.task_view import view_detail

        detail = view_detail(self._ctx, view_id)
        if detail is None:
            raise RdhError("download view not found", detail={"view_id": view_id})
        return detail

    def _get_download_view(self, arguments: Mapping[str, object]) -> dict[str, object]:
        view_id = str(arguments.get("view_id") or "")
        if not view_id:
            raise RdhError("view_id is required")
        detail = self._require_view(view_id)
        view = _as_dict(detail.get("view"))
        tasks = _as_dicts(detail.get("tasks"))
        files = _as_dicts(detail.get("files"))
        return {
            "view": view,
            "task_count": len(tasks),
            "file_count": len(files),
            "files_with_issues": [
                item
                for item in files
                if _as_dict(item.get("integrity")).get("status") not in (None, "", "passed")
            ][:10],
            "retries": _as_dicts(detail.get("retries"))[:10],
            "storage_root": _as_dict(detail.get("storage")).get("root"),
            "user_request": detail.get("user_request"),
        }

    def _get_failed_files(self, arguments: Mapping[str, object]) -> dict[str, object]:
        detail = self._require_view(str(arguments.get("view_id") or ""))
        failed = [
            {
                "task_id": item.get("task_id"),
                "file_name": item.get("file_name"),
                "state": item.get("state"),
                "attempt": item.get("attempt"),
                "max_attempts": item.get("max_attempts"),
                "error": item.get("last_error"),
                "source_id": item.get("source_id"),
                "integrity": item.get("integrity"),
            }
            for item in _as_dicts(detail.get("tasks"))
            if item.get("state") in ("FAILED", "QUARANTINED")
        ]
        return {
            "view_id": arguments.get("view_id"),
            "failed_count": len(failed),
            "files": failed[:30],
            "next_actions": ["propose_action:retry_failed_files", "diagnose_download_integrity"],
        }

    def _get_task_errors(self, arguments: Mapping[str, object]) -> dict[str, object]:
        task_id = str(arguments.get("task_id") or "")
        if not task_id:
            raise RdhError("task_id is required")
        repository = self._ctx.repository()
        try:
            task = repository.load_task(task_id)
            events = repository.list_events(task_id, limit=40)
            return {
                "task_id": task_id,
                "state": task.state.value,
                "attempt": task.attempt,
                "max_attempts": task.max_attempts,
                "last_error": task.last_error,
                "source_id": task.asset.source_id,
                "file_name": task.asset.file_name,
                "events": [
                    {
                        "event_type": event.event_type,
                        "message": event.message,
                        "timestamp": event.timestamp.isoformat(),
                    }
                    for event in events[-20:]
                ],
            }
        finally:
            repository.close()

    # -- 数据源隔离状态 -------------------------------------------------- #
    def _source_status_payload(self) -> list[dict[str, object]]:
        from researchdatahub.api.source_status import describe_source_status

        described = describe_source_status(self._ctx)
        sources = described.get("sources")
        if not isinstance(sources, list):
            return []
        return [item for item in sources if isinstance(item, dict)]

    def _filtered_sources(
        self, arguments: Mapping[str, object]
    ) -> list[dict[str, object]]:
        sources = self._source_status_payload()
        wanted = arguments.get("source_id")
        if isinstance(wanted, str) and wanted:
            sources = [item for item in sources if item.get("source_id") == wanted]
        return sources

    def _get_source_metrics(self, arguments: Mapping[str, object]) -> dict[str, object]:
        return {
            "sources": [
                {
                    "source_id": item.get("source_id"),
                    "health": item.get("health"),
                    "metrics": item.get("metrics"),
                    "paused": item.get("paused"),
                }
                for item in self._filtered_sources(arguments)
            ]
        }

    def _get_source_queue_status(self, arguments: Mapping[str, object]) -> dict[str, object]:
        return {
            "sources": [
                {
                    "source_id": item.get("source_id"),
                    "queue_length": item.get("queue_length"),
                    "paused": item.get("paused"),
                    "circuit_open": item.get("circuit_open"),
                }
                for item in self._filtered_sources(arguments)
            ]
        }

    def _get_source_worker_status(self, arguments: Mapping[str, object]) -> dict[str, object]:
        return {
            "sources": [
                {
                    "source_id": item.get("source_id"),
                    "in_flight": item.get("in_flight"),
                    "failed_tasks": item.get("failed_tasks"),
                    "circuit_open": item.get("circuit_open"),
                    "consecutive_failures": item.get("consecutive_failures"),
                }
                for item in self._filtered_sources(arguments)
            ]
        }

    def _test_all_sources(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        results = []
        for preset in SOURCE_PRESETS:
            if not preset.implemented or not preset.probe_url:
                results.append(
                    {
                        "source_id": preset.source_id,
                        "state": "NOT_IMPLEMENTED",
                        "probed": False,
                    }
                )
                continue
            outcome = probe_endpoint(preset.probe_url)
            results.append({"source_id": preset.source_id, "probed": True, **outcome})
        return {
            "results": results,
            "note": "连通性不代表认证或数据访问权限；认证需真实请求才能确认。",
        }

    def _benchmark_source_download(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.benchmark.probe import BenchmarkMethod
        from researchdatahub.benchmark.service import BenchmarkRequest

        source_id = str(arguments.get("source_id") or "")
        preset = next((item for item in SOURCE_PRESETS if item.source_id == source_id), None)
        if preset is None or not preset.probe_url:
            raise RdhError("unknown or unimplemented source", detail={"source_id": source_id})
        raw_bytes = arguments.get("max_bytes", 1024 * 1024)
        max_bytes = _as_int(raw_bytes, 1024 * 1024)
        summary = self._ctx.benchmark.run(
            BenchmarkRequest(
                target=preset.probe_url,
                method=BenchmarkMethod.THROUGHPUT,
                max_bytes=max(1024, min(max_bytes, 8 * 1024 * 1024)),
                timeout=15.0,
                samples=2,
                concurrency=1,
                source_id=source_id,
            )
        )
        return summary.as_dict()

    # -- 存储诊断 -------------------------------------------------------- #
    def _get_storage_status(self, _arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.storage.settings import probe_directory

        data_root = self._ctx.default_data_root()
        return {
            "default_data_root": data_root,
            "state_root": str(self._ctx.storage_root),
            "custom_root": self._ctx.storage_settings().default_root,
            "probe": probe_directory(data_root),
        }

    def _inspect_storage_space(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.storage.settings import probe_directory

        raw = str(arguments.get("path") or "").strip()
        if not raw:
            raise RdhError("path is required")
        return probe_directory(raw)

    # -- 诊断（结论 + 原因 + 影响范围 + 建议动作） ------------------------ #
    def _diagnose_source_failure(self, arguments: Mapping[str, object]) -> dict[str, object]:
        source_id = str(arguments.get("source_id") or "")
        preset = next((item for item in SOURCE_PRESETS if item.source_id == source_id), None)
        if preset is None:
            raise RdhError("unknown source", detail={"source_id": source_id})
        status = next(
            (item for item in self._source_status_payload() if item.get("source_id") == source_id),
            {},
        )
        probe = (
            probe_endpoint(preset.probe_url)
            if preset.implemented and preset.probe_url
            else {"state": "NOT_IMPLEMENTED"}
        )
        paused = bool(status.get("paused"))
        circuit = bool(status.get("circuit_open"))
        reachable = probe.get("state") in ("OK", "UNVERIFIED")
        if paused:
            conclusion = "该数据源被暂停，因此不领取新任务（其他数据源不受影响）。"
            actions = ["在数据源页恢复该源"]
        elif circuit:
            conclusion = "该数据源连续失败触发熔断，暂时停止领取任务。"
            actions = ["稍等冷却后重试", "检查认证与代理配置"]
        elif not reachable:
            conclusion = f"本机无法连通该数据源（{probe.get('state')}）。"
            actions = ["检查网络/代理", "确认该源地址可达"]
        elif status.get("failed_tasks"):
            conclusion = "连通正常，但仍有失败任务；更可能是认证、配额或数据集许可问题。"
            actions = ["查看失败任务错误", "确认账号已接受数据许可条款"]
        else:
            conclusion = "未发现该数据源的失败证据。"
            actions = ["如仍有问题，提供具体任务 ID"]
        return {
            "source_id": source_id,
            "conclusion": conclusion,
            "reason": {
                "paused": paused,
                "circuit_open": circuit,
                "probe": probe,
                "health": status.get("health"),
                "last_error": _as_dict(status.get("metrics")).get("last_error"),
            },
            "impact": {
                "queue_length": status.get("queue_length"),
                "failed_tasks": status.get("failed_tasks"),
            },
            "actions": actions,
        }

    def _diagnose_slow_download(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.api.task_view import collect_views

        snapshot = download_snapshot(self._ctx)
        views = collect_views(self._ctx)
        wanted = arguments.get("view_id")
        target = next(
            (item for item in views if isinstance(wanted, str) and item.view_id == wanted), None
        )
        source_metrics = self._source_status_payload()
        slowest = sorted(
            source_metrics,
            key=lambda item: _as_int(item.get("failed_tasks")),
            reverse=True,
        )
        return {
            "global_throughput_bps": snapshot.get("throughput_bps"),
            "active_workers": snapshot.get("active_workers"),
            "view": None
            if target is None
            else {
                "view_id": target.view_id,
                "throughput_bps": target.throughput_bps,
                "status": target.status,
                "retried_tasks": target.retried_tasks,
            },
            "sources": [
                {
                    "source_id": item.get("source_id"),
                    "health": item.get("health"),
                    "in_flight": item.get("in_flight"),
                    "failed_tasks": item.get("failed_tasks"),
                    "rate_limit_deferrals": _as_dict(item.get("metrics")).get(
                        "rate_limit_deferrals"
                    ),
                }
                for item in slowest
            ],
            "hint": (
                "速度慢有三种常见原因：远端限流（看 rate_limit_deferrals）、"
                "本机网络/代理（看 probe_network）、单源卡死（看 in_flight 是否集中在一个源）。"
            ),
        }

    def _diagnose_download_integrity(self, arguments: Mapping[str, object]) -> dict[str, object]:
        detail = self._require_view(str(arguments.get("view_id") or ""))
        view = detail.get("view") or {}
        integrity = view.get("integrity") if isinstance(view, dict) else None
        tasks = detail.get("tasks") or []
        problems = [
            item
            for item in (tasks if isinstance(tasks, list) else [])
            if item.get("state") in ("FAILED", "QUARANTINED")
        ]
        return {
            "view_id": arguments.get("view_id"),
            "status": view.get("status") if isinstance(view, dict) else None,
            "integrity": integrity,
            "failed_files": len(problems),
            "failures": [str(item.get("last_error") or "") for item in problems][:10],
            "actions": ["revalidate（重新验证）", "retry_failed_files（重试失败文件）"],
        }

    def _diagnose_storage_failure(self, arguments: Mapping[str, object]) -> dict[str, object]:
        from researchdatahub.storage.settings import probe_directory

        root = self._ctx.default_data_root()
        probe = probe_directory(root)
        result: dict[str, object] = {
            "default_data_root": root,
            "probe": probe,
            "usable": probe.get("status") in ("VALID", "NOT_EXISTS"),
        }
        wanted = arguments.get("view_id")
        if isinstance(wanted, str) and wanted:
            detail = self._require_view(wanted)
            storage = detail.get("storage") or {}
            result["view_root"] = storage.get("root") if isinstance(storage, dict) else None
            result["view_probe"] = probe_directory(str(result["view_root"] or root))
        return result

    def _diagnose_task_failure(self, arguments: Mapping[str, object]) -> dict[str, object]:
        task_id = str(arguments.get("task_id") or "")
        errors = self._get_task_errors({"task_id": task_id})
        return {
            "task_id": task_id,
            "state": errors.get("state"),
            "conclusion": (
                "任务失败原因见 last_error 与事件；可先尝试重新验证或重试失败文件。"
                if errors.get("last_error")
                else "该任务没有记录错误。"
            ),
            "evidence": errors,
            "actions": ["diagnose_download_integrity", "propose_action:retry_failed_files"],
        }
