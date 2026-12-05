"""系统状态、数据源/路线、测速与存储管理的路由。"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends

from researchdatahub.api.context import AppContext
from researchdatahub.api.deps import get_context, get_runner
from researchdatahub.api.routing_service import describe_sources
from researchdatahub.api.runner import ExecutionManager
from researchdatahub.api.schemas import (
    BenchmarkRunRequest,
    DiskBrowseRequest,
    DiskCreateDirRequest,
    DiskProbeRequest,
    ProxySettingsRequest,
    RunStartRequest,
    StorageBrowseRequest,
    StorageCreateRequest,
    StorageMigrateRequest,
    StorageSettingsRequest,
    StorageValidateRequest,
)
from researchdatahub.api.source_setup import (
    SOURCE_PRESETS,
    preset_status,
    probe_endpoint,
    source_credentials_ready,
)
from researchdatahub.api.views import dashboard_snapshot
from researchdatahub.benchmark.service import BenchmarkRequest
from researchdatahub.core.errors import RdhError
from researchdatahub.network.proxy import describe_proxy, probe_proxy, save_proxy_settings
from researchdatahub.studio.assemble import describe_policy_defaults
from researchdatahub.studio.validator import probe_storage

__all__ = ["router"]

router = APIRouter(prefix="/api", tags=["core"])

Context = Annotated[AppContext, Depends(get_context)]
Runner = Annotated[ExecutionManager, Depends(get_runner)]


# --------------------------------------------------------------------------- #
# System
# --------------------------------------------------------------------------- #
@router.get("/health")
def health(ctx: Context) -> dict[str, object]:
    """健康检查：DB、schema、存储、数据源、AI Provider 数量。"""
    from researchdatahub import __version__

    return {
        "status": "ok",
        "version": __version__,
        "runtime": ctx.describe(),
        "providers": len(ctx.providers.list_all()),
    }


@router.get("/system/dashboard")
def dashboard(ctx: Context) -> dict[str, object]:
    """Dashboard 聚合。"""
    return dashboard_snapshot(ctx)


@router.post("/runs", status_code=201)
def start_run(body: RunStartRequest, runner: Runner) -> dict[str, object]:
    """在 API 进程内后台执行一个 Manifest 采集计划。

    调用方（CLI/MCP）在拿到响应后即可结束本轮；执行线程属于独立的 ``rdh-api``
    进程，关闭调用终端不会中断下载（issue #14）。
    """
    handle = runner.start_acquisition_plan(body.plan_id, max_workers=body.max_workers)
    payload = handle.as_dict()
    payload.update({"accepted": True, "health": "ok"})
    return payload


@router.get("/runs")
def list_runs(runner: Runner) -> dict[str, object]:
    """列出当前 API 进程内的后台执行作业。"""
    return {"runs": runner.list_runs()}


@router.get("/system/workers")
def workers(ctx: Context, runner: Runner) -> dict[str, object]:
    """执行器与活跃 worker。"""
    with contextlib.closing(ctx.factory.connect()) as connection:
        row = connection.execute(
            "SELECT COUNT(DISTINCT worker_id) FROM tasks WHERE state = 'RUNNING'"
        ).fetchone()
        running_tasks = int(row[0]) if row else 0
        rows = connection.execute(
            "SELECT worker_id, COUNT(*) FROM tasks WHERE state = 'RUNNING' "
            "AND worker_id IS NOT NULL GROUP BY worker_id"
        ).fetchall()
    return {
        "active_workers": running_tasks,
        "worker_breakdown": {str(item[0]): int(item[1]) for item in rows},
        "running_jobs": runner.running_jobs(),
        "configured_workers": ctx.app_config.defaults.concurrency.workers,
        "per_source_limit": ctx.app_config.defaults.concurrency.per_source_limit,
    }


@router.get("/system/resources")
def resources(ctx: Context) -> dict[str, object]:
    """磁盘与进程资源（只读）。"""
    usage = shutil.disk_usage(ctx.storage_root)
    return {
        "storage_root": str(ctx.storage_root),
        "free_bytes": usage.free,
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "database_bytes": ctx.db_target.db_path.stat().st_size
        if ctx.db_target.db_path.exists()
        else 0,
        "process_id": os.getpid(),
    }


@router.get("/system/power")
def power_status() -> dict[str, object]:
    """下载期间的防休眠/防挂起状态（macOS / Windows / Linux）。"""
    from researchdatahub.platform.power import describe_keep_awake

    return describe_keep_awake()


@router.get("/system/logs")
def logs(ctx: Context, lines: int = 200) -> dict[str, object]:
    """读取应用日志尾部（若配置了文件日志）。"""
    log_dir = Path(ctx.storage_root) / "logs"
    candidates = sorted(log_dir.glob("*.log")) if log_dir.is_dir() else []
    if not candidates:
        return {"available": False, "message": "未配置文件日志；日志输出到启动终端", "lines": []}
    tail = candidates[-1]
    with tail.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - 256 * 1024))
        content = handle.read().decode("utf-8", errors="replace")
    return {
        "available": True,
        "path": str(tail),
        "lines": content.splitlines()[-max(1, min(lines, 2000)) :],
    }


# --------------------------------------------------------------------------- #
# Sources & Route policy
# --------------------------------------------------------------------------- #
@router.get("/sources")
def sources(ctx: Context) -> dict[str, object]:
    """数据源列表与实现状态（未实现的如实标注）。"""
    return describe_sources(ctx)


@router.get("/sources/policy")
def route_policy() -> dict[str, object]:
    """路线策略默认值与语义（CDS 不是默认路线）。"""
    return describe_policy_defaults()


@router.get("/network/proxy")
def get_proxy(ctx: Context) -> dict[str, object]:
    """系统代理事实、用户选择与 RDH 实际生效值（三层分开呈现）。"""
    return describe_proxy(ctx.ai_home)


@router.put("/network/proxy")
def set_proxy(body: ProxySettingsRequest, ctx: Context) -> dict[str, object]:
    """保存代理选择；不会修改系统网络配置。"""
    save_proxy_settings(ctx.ai_home, mode=body.mode, url=body.url)
    return describe_proxy(ctx.ai_home)


@router.post("/network/proxy/test")
def test_proxy(ctx: Context) -> dict[str, object]:
    """用当前生效配置请求一个公开端点，验证代理链路是否真的可用。"""
    return probe_proxy(ctx.ai_home)


@router.get("/sources/setup")
def sources_setup(ctx: Context) -> dict[str, object]:
    """三个预置入口（NCAR / CDS / GEE）的配置状态与下一步指引。"""
    configured_ids = set(ctx.sources_config.sources) if ctx.sources_config else set()
    items = []
    for preset in SOURCE_PRESETS:
        config = (
            ctx.sources_config.sources.get(preset.source_id)
            if ctx.sources_config is not None
            else None
        )
        item = dict(
            preset_status(
                preset,
                configured=ctx.sources_config is not None,
                configured_ids=configured_ids,
                error=ctx.sources_error,
                credentials_ready=source_credentials_ready(preset, config),
            )
        )
        # 单源加载失败（例如 CDS 缺 CDSAPI_KEY）只标这一行，不影响其它源。
        reason = ctx.sources_errors.get(preset.source_id)
        if reason is not None:
            item.update(status="CONFIG_ERROR", status_label="配置错误", next_action=reason)
        items.append(item)
    return {"sources": items, "config_errors": dict(ctx.sources_errors)}


@router.post("/sources/setup/{source_id}/test")
def test_source_setup(source_id: str, ctx: Context) -> dict[str, object]:
    """对预置端点发一次 GET，只判断连通性（不代表认证或数据权限）。"""
    preset = next((item for item in SOURCE_PRESETS if item.source_id == source_id), None)
    if preset is None:
        raise RdhError("unknown source", detail={"source_id": source_id})
    config = (
        ctx.sources_config.sources.get(preset.source_id)
        if ctx.sources_config is not None
        else None
    )
    credentials_ready = source_credentials_ready(preset, config)
    if not preset.implemented:
        return {
            "source_id": source_id,
            "state": "NOT_IMPLEMENTED",
            "latency_ms": None,
            "http_status": None,
            "probed": False,
            "credentials_ready": credentials_ready,
        }
    result = probe_endpoint(preset.probe_url)
    return {
        "source_id": source_id,
        "probed": True,
        "credentials_ready": credentials_ready,
        **result,
        "hint": "连通性不代表认证或数据访问权限；认证需用真实请求验证。",
    }


@router.get("/sources/{source_id}/capability")
def source_capability(source_id: str, ctx: Context) -> dict[str, object]:
    """单个数据源的静态能力声明（来自配置，不代表已验证）。"""
    if ctx.sources_config is None:
        return {"source_id": source_id, "available": False, "error": ctx.sources_error}
    config = ctx.sources_config.sources.get(source_id)
    if config is None:
        return {"source_id": source_id, "available": False, "error": "unknown source"}
    return {
        "source_id": source_id,
        "available": True,
        "adapter": getattr(config, "adapter", None),
        "implemented": getattr(config, "implemented", False),
        "enabled": getattr(config, "enabled", False),
        "transports": [
            {"route": binding.route.value, "endpoint": getattr(binding, "endpoint", None)}
            for binding in getattr(config, "transports", ())
        ],
        "usable_routes": sorted(item.value for item in getattr(config, "usable_routes", ())),
        "verification": "UNVERIFIED（配置声明，未在本机探测）",
    }


# --------------------------------------------------------------------------- #
# Benchmark
# --------------------------------------------------------------------------- #
@router.post("/benchmarks", status_code=201)
def run_benchmark(body: BenchmarkRunRequest, ctx: Context) -> dict[str, object]:
    """执行真实测速（有字节上限与超时）。"""
    request = BenchmarkRequest(
        target=body.target,
        method=body.method,
        max_bytes=body.max_bytes,
        timeout=body.timeout,
        samples=body.samples,
        concurrency=body.concurrency,
        route_id=body.route_id,
        source_id=body.source_id,
    )
    summary = ctx.benchmark.run(request)
    return summary.as_dict()


@router.get("/benchmarks")
def list_benchmarks(ctx: Context, limit: int = 100) -> dict[str, object]:
    """历史测速记录。"""
    return {
        "records": [
            {
                "record_id": record.record_id,
                "target": record.target,
                "method": record.method,
                "status": record.status,
                "route_id": record.route_id,
                "source_id": record.source_id,
                "dns_ms": record.dns_ms,
                "tcp_ms": record.tcp_ms,
                "tls_ms": record.tls_ms,
                "ttfb_ms": record.ttfb_ms,
                "duration_ms": record.duration_ms,
                "bytes_read": record.bytes_read,
                "throughput_bps": record.throughput_bps,
                "error": record.error,
                "created_at": record.created_at.isoformat(),
            }
            for record in ctx.benchmark.history(limit=limit)
        ]
    }


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
@router.get("/storage/config")
def storage_config(ctx: Context) -> dict[str, object]:
    """当前存储配置：状态根、用户选择的数据默认根、剩余空间。"""
    storage = ctx.app_config.defaults.storage
    settings = ctx.storage_settings()
    data_root = ctx.default_data_root()
    try:
        usage = shutil.disk_usage(data_root)
        usable = True
    except OSError:
        usage = None
        usable = False
    return {
        "root": str(storage.root),
        "resolved_root": str(ctx.storage_root),
        "state_root": str(ctx.storage_root),
        "default_data_root": data_root,
        "custom_data_root": settings.default_root,
        "usable": usable,
        "raw_dir": storage.raw_dir,
        "staging_dir": storage.staging_dir,
        "quarantine_dir": storage.quarantine_dir,
        "temp_dir": storage.temp_dir,
        "archive_dir": storage.archive_dir,
        "free_space_floor_gb": storage.free_space_floor_gb,
        "free_bytes": None if usage is None else usage.free,
        "total_bytes": None if usage is None else usage.total,
        "note": (
            "数据默认根决定新下载计划落在哪；已确认计划使用确认时冻结的路径快照。"
            "应用状态（数据库、日志、AI 配置）始终在状态根下，不随数据根变化。"
        ),
    }


@router.put("/storage/settings")
def save_storage_settings(body: StorageSettingsRequest, ctx: Context) -> dict[str, object]:
    """保存用户选择的数据默认根。**不会移动任何已有文件**。"""
    from researchdatahub.storage.settings import STATUS_VALID, probe_directory

    if body.default_root is not None:
        probe = probe_directory(body.default_root)
        if probe["status"] not in (STATUS_VALID, "NOT_EXISTS"):
            raise RdhError(
                "storage root is not usable",
                detail={"probe": probe, "hint": "先修复路径或换一个目录"},
            )
    saved = ctx.save_storage_settings(default_root=body.default_root)
    return {
        "saved": saved.as_dict(),
        "default_data_root": ctx.default_data_root(),
        "note": "仅对之后确认的新计划生效；正在执行和历史任务的路径不变。",
    }


@router.post("/storage/probe")
def probe_storage_directory(
    body: StorageValidateRequest,
) -> dict[str, object]:
    """结构化路径体检：不存在 / 只读 / 无权限 / 空间不足 / 卷不可用分别报出。"""
    from researchdatahub.storage.settings import probe_directory

    return probe_directory(body.path, required_bytes=body.required_bytes)


@router.post("/storage/browse")
def browse_storage(body: StorageBrowseRequest) -> dict[str, object]:
    """浏览文件系统目录（真实读取，不是模拟选择器）。"""
    from researchdatahub.storage.settings import browse_directory

    return browse_directory(body.path)


@router.post("/storage/create-dir")
def create_storage_directory(body: StorageCreateRequest) -> dict[str, object]:
    """创建目录并复检（用户显式点击才执行）。"""
    from researchdatahub.storage.settings import create_directory

    return create_directory(body.path)


# --------------------------------------------------------------------------- #
# 磁盘选择器（安装程序式两阶段：先选磁盘，再选目录）
# --------------------------------------------------------------------------- #
@router.get("/storage/disks")
def list_storage_disks(include_network: bool = False) -> dict[str, object]:
    """列出真实挂载卷及其容量；容量未知时返回 ``null`` 而不是 0。"""
    import sys

    from researchdatahub.storage.disks import list_disks

    disks = list_disks(include_network=include_network)
    return {
        "platform": sys.platform,
        "disks": [disk.as_dict() for disk in disks],
    }


@router.post("/storage/disks/browse")
def browse_storage_disk(body: DiskBrowseRequest) -> dict[str, object]:
    """浏览磁盘内目录；越界路径直接拒绝。"""
    from researchdatahub.storage.disks import browse_disk

    return browse_disk(body.disk_id, body.path)


@router.post("/storage/disks/probe")
def probe_storage_disk(body: DiskProbeRequest) -> dict[str, object]:
    """探测磁盘可写性与剩余空间（磁盘断开时返回 UNAVAILABLE）。"""
    from researchdatahub.storage.disks import probe_disk

    return probe_disk(body.disk_id, required_bytes=body.required_bytes)


@router.post("/storage/disks/create-dir")
def create_storage_disk_directory(body: DiskCreateDirRequest) -> dict[str, object]:
    """在所选磁盘内创建目录。"""
    from researchdatahub.storage.disks import create_disk_directory

    return create_disk_directory(body.disk_id, body.parent, body.name)


@router.get("/storage/preview")
def preview_storage(ctx: Context, root: str | None = None) -> dict[str, object]:
    """预览最终文件目录结构（不创建目录）。"""
    from researchdatahub.storage.settings import preview_structure

    return preview_structure(root or ctx.default_data_root())


@router.post("/storage/validate")
def validate_storage(body: StorageValidateRequest) -> dict[str, object]:
    """校验路径可写性与剩余空间（不会创建业务目录）。"""
    ok, detail = probe_storage(body.path, body.required_bytes, create=body.create)
    return {
        "path": body.path,
        "ok": ok,
        "detail": detail,
        "required_bytes": body.required_bytes,
    }


@router.get("/storage/usage")
def storage_usage(ctx: Context) -> dict[str, object]:
    """各子目录占用（相对**用户选择的数据根**，有遍历上限，避免大目录拖死接口）。"""
    storage = ctx.app_config.defaults.storage
    root = Path(ctx.default_data_root())
    result: dict[str, object] = {"root": str(root)}
    for name in ("raw_dir", "staging_dir", "quarantine_dir", "temp_dir", "archive_dir"):
        sub = getattr(storage, name)
        path = root / sub
        result[name] = {
            "path": str(path),
            "exists": path.is_dir(),
            "bytes": _directory_size(path),
        }
    try:
        usage = shutil.disk_usage(root)
        result["root_free_bytes"] = usage.free
        result["root_total_bytes"] = usage.total
    except OSError:
        result["root_free_bytes"] = None
        result["root_total_bytes"] = None
    return result


@router.post("/storage/migrate")
def migrate_storage(body: StorageMigrateRequest, ctx: Context) -> dict[str, object]:
    """迁移某个请求已完成的文件到新根（默认 dry-run）。"""
    from researchdatahub.storage.migration import migrate_request

    report = migrate_request(
        ctx,
        request_id=body.request_id,
        target_root=body.target_root,
        dry_run=body.dry_run,
    )
    return report.as_dict()


def _directory_size(path: Path, *, max_entries: int = 20_000) -> int:
    """尽力统计目录字节数；超过条目上限就返回已统计值。"""
    if not path.is_dir():
        return 0
    total = 0
    seen = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            seen += 1
            if seen > max_entries:
                return total
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total
