"""快速下载：把一个显式 URL 变成完整 RDH 采集任务。

为什么需要它
------------
科研计划的资产来自数据源发现；但"验证整条下载链路"（进度、暂停、恢复、
终止、文件管理）需要一个大小已知、可重复的远端对象。本模块把这样的对象
包成一个 ``DatasetRequest``，仍走同一条链路：

计划器 → Manifest 落库 → SourceIsolatedRunner（源隔离）→ HTTPS 流式传输
→ 完整性校验 → staging→raw 提交。

它不绕过任何环节，也不把"文件存在"当成"校验通过"。
"""

from __future__ import annotations

import ipaddress
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

from researchdatahub.config.models import DefaultsConfig
from researchdatahub.core.errors import StorageError
from researchdatahub.core.models import (
    AccessRoute,
    DatasetMetadata,
    DatasetRequest,
    GridSpec,
    IntegrityCheckKind,
    SourceAsset,
    SourceMetadata,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevelKind,
    VerticalLevels,
)
from researchdatahub.integrity.checker import IntegrityChecker
from researchdatahub.planner.planner import DefaultTaskPlanner
from researchdatahub.scheduler.source_isolation import SourceIsolatedRunner
from researchdatahub.sources.base import SourceAdapter
from researchdatahub.storage.local import LocalStorageBackend
from researchdatahub.storage.naming import sanitize_file_name
from researchdatahub.transfer.http import HttpTransportAdapter
from researchdatahub.transfer.retry import RetryPolicy

__all__ = ["QuickDownload", "StaticUrlAdapter", "start_quick_download"]

SOURCE_ID = "rdh-quick"
DATASET_ID = "quick-download"

_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "100.100.100.200",  # Alibaba Cloud metadata
        "fd00:ec2::254",  # AWS IMDSv6
    }
)
"""云元数据端点：不是科研数据源，用户 URL 不得指向它们。"""


class StaticUrlAdapter(SourceAdapter):
    """把单个已知 URL 作为唯一资产的只读适配器（不做远端发现）。"""

    adapter_id = "static_url"

    def __init__(self, asset: SourceAsset, metadata: SourceMetadata) -> None:
        super().__init__(source_id=asset.source_id)
        self._asset = asset
        self._metadata = metadata

    def _describe(self) -> SourceMetadata:
        return self._metadata

    def _discover_assets(self, request: DatasetRequest) -> tuple[SourceAsset, ...]:
        _ = request
        return (self._asset,)

    def _health_check(self) -> bool:
        return True


class QuickDownload:
    """一次快速下载的句柄（线程、停止事件、计划 id）。"""

    def __init__(
        self,
        *,
        request_id: str,
        plan_id: str,
        task_ids: list[str],
        thread: threading.Thread,
        stop_event: threading.Event,
    ) -> None:
        self.request_id = request_id
        self.plan_id = plan_id
        self.task_ids = task_ids
        self.thread = thread
        self.stop_event = stop_event

    def as_dict(self) -> dict[str, object]:
        """返回可 JSON 序列化的状态视图。"""
        return {
            "request_id": self.request_id,
            "plan_id": self.plan_id,
            "task_ids": self.task_ids,
            "running": self.thread.is_alive(),
        }


def _build_request(
    url: str,
    size_bytes: int,
    name: str,
    title: str | None = None,
    source_id: str = SOURCE_ID,
) -> tuple[DatasetRequest, SourceAsset]:
    now = datetime.now(UTC)
    metadata = SourceMetadata(
        source_id=source_id,
        display_name="快速下载（显式 URL）",
        provider="User-specified URL",
        access_route=AccessRoute.HTTPS,
        dataset_id=DATASET_ID,
        origin_uri=url,
        retrieved_at=now,
    )
    asset = SourceAsset(
        asset_id=f"asset-quick-{int(now.timestamp() * 1000)}"[:63],
        source_id=source_id,
        dataset_id=DATASET_ID,
        access_route=AccessRoute.HTTPS,
        origin_uri=url,
        file_name=name,
        size_bytes=size_bytes,
        metadata=metadata,
        discovered_at=now,
    )
    request = DatasetRequest(
        request_id=f"quick-{int(now.timestamp() * 1000)}",
        dataset_id=DATASET_ID,
        metadata=DatasetMetadata(
            product="Quick download",
            product_type="replay",
            variables=[VariableSpec(name="payload", units="byte")],
            temporal_coverage=TemporalExtent(start=now - timedelta(hours=1), end=now),
            spatial_extent=SpatialExtent(west=-180.0, south=-90.0, east=180.0, north=90.0),
            vertical_levels=VerticalLevels(kind=VerticalLevelKind.NONE),
            grid=GridSpec(),
            extensions=({"rdh.title": title} if title else {}),
        ),
        checks=[IntegrityCheckKind.SIZE_MATCH],
    )
    return request, asset


def _validate_user_url(url: str) -> None:
    """校验用户显式给出的下载 URL（防 URL 内嵌凭据与云元数据 SSRF）。

    允许回环/私网地址：这是本地应用，用户可能正在下载本机或内网服务上的文件。
    只拦截**链路本地/云元数据**地址——它们不是科研数据源，被诱导访问时危害最大。

    Raises
    ------
    ValueError
        scheme 非 http(s)、缺主机、带 userinfo，或指向云元数据端点。
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("url must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("url must not embed credentials (user:password@host)")
    host = parts.hostname.rstrip(".").lower()
    if host in _METADATA_HOSTS:
        raise ValueError("url must not target a cloud metadata endpoint")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return
    if address.is_link_local:
        raise ValueError("url must not target a link-local address")


def start_quick_download(
    context: Any,
    *,
    url: str,
    size_bytes: int,
    name: str,
    title: str | None = None,
    source_id: str = SOURCE_ID,
) -> dict[str, object]:
    """构造请求与计划、落库并在后台线程执行；返回句柄摘要。"""
    _validate_user_url(url)
    if size_bytes <= 0:
        raise ValueError("size_bytes must be positive")
    raw_name = name.strip()
    if not raw_name:
        raw_name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    if not raw_name:
        raw_name = "download.bin"
    try:
        safe_name = sanitize_file_name(raw_name)
    except StorageError as exc:
        raise ValueError(f"invalid file name: {exc.message}") from exc

    request, asset = _build_request(url, size_bytes, safe_name, title, source_id)
    adapter = StaticUrlAdapter(asset, asset.metadata)

    defaults: DefaultsConfig = context.app_config.defaults
    planner = DefaultTaskPlanner(defaults.planner, retry=defaults.retry)
    plan = planner.plan(request, [adapter])

    repository = context.repository()
    try:
        repository.save_request(request)
        repository.save_plan(plan)
    finally:
        repository.close()

    stop_event = threading.Event()
    task_ids = [task.task_id for task in plan.tasks]
    recorder = context.new_progress_recorder(job_id=plan.plan_id)
    terminal = {"COMPLETED", "FAILED", "CANCELLED", "SKIPPED", "QUARANTINED"}
    active = {"QUEUED", "RUNNING", "VERIFYING", "RETRY_WAIT"}

    def _states() -> list[str]:
        repository = context.repository()
        try:
            return [task.state.value for task in repository.list_tasks(plan_id=plan.plan_id)]
        finally:
            repository.close()

    def _run() -> None:
        proxy_getter = getattr(context, "proxy_url", None)
        proxy = proxy_getter() if callable(proxy_getter) else None
        transport = HttpTransportAdapter(
            config=defaults.transfer,
            retry=RetryPolicy.from_config(defaults.retry),
            on_progress=recorder.on_transfer,
            proxy=proxy,
            trust_env=False,
        )
        try:
            runner = SourceIsolatedRunner(
                repo_factory=lambda: context.repository(),
                storage=LocalStorageBackend(defaults.storage, create_dirs=True),
                integrity=IntegrityChecker(defaults.integrity),
                transports={source_id: [transport]},
                config=defaults,
                registry=context.execution_registry(),
                progress=recorder,
                # 5 秒心跳足以让"暂停"在数据块边界生效，120 秒租约覆盖校验阶段。
                heartbeat_interval_seconds=5.0,
                lease_seconds=120,
            )
            runner.submit(plan)
            from researchdatahub.platform.power import keep_awake

            while not stop_event.is_set():
                # 只在真正执行任务时持有系统级电源断言；暂停等待期间释放。
                with keep_awake(f"quick download {plan.plan_id}"):
                    runner.run(plan_id=plan.plan_id, stop_event=stop_event)
                states = _states()
                if not states or all(state in terminal for state in states):
                    return
                if any(state in active for state in states):
                    continue
                # 只剩 PAUSED：保持线程存活，等待用户点"继续"。
                while not stop_event.is_set():
                    time.sleep(0.5)
                    states = _states()
                    if any(state in active for state in states):
                        break
                    if states and all(state in terminal for state in states):
                        return
                if states and all(state in terminal for state in states):
                    return
        finally:
            transport.close()

    thread = threading.Thread(target=_run, name=f"rdh-quick-{plan.plan_id}", daemon=True)
    thread.start()
    handle = QuickDownload(
        request_id=request.request_id,
        plan_id=plan.plan_id,
        task_ids=task_ids,
        thread=thread,
        stop_event=stop_event,
    )
    return handle.as_dict()
