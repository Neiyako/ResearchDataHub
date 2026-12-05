"""HTTP 请求/响应模型。

只放**传输层模型**；领域模型直接复用 ``studio.models`` / ``core.models``，
避免同一概念出现两份定义。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from researchdatahub.benchmark.probe import BenchmarkMethod
from researchdatahub.studio.models import ProviderProtocol, RoutePolicyKind

__all__ = [
    "BenchmarkRunRequest",
    "ChatSendRequest",
    "ChatStartRequest",
    "CleanupRequest",
    "DefaultProviderRequest",
    "JobCreateRequest",
    "PlanConfirmRequest",
    "PlanDraftRequest",
    "PlanValidateRequest",
    "ProviderCreateRequest",
    "ProviderDiscoverRequest",
    "ProviderFromPresetRequest",
    "ProviderUpdateRequest",
    "RouteQualifyRequest",
    "RunStartRequest",
    "SourcePauseRequest",
    "StorageBrowseRequest",
    "StorageCreateRequest",
    "StorageMigrateRequest",
    "StorageSettingsRequest",
    "StorageValidateRequest",
    "TaskAction",
]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProviderCreateRequest(_Body):
    """新增 AI Provider。``api_key`` 只用于本次保存，不落配置文件。"""

    provider_id: str = Field(min_length=2, max_length=63, pattern=r"^[a-z0-9][a-z0-9._-]+$")
    label: str = Field(min_length=1, max_length=128)
    protocol: ProviderProtocol
    base_url: str = Field(min_length=8, max_length=512)
    default_model: str = Field(min_length=1, max_length=128)
    models: list[str] = Field(default_factory=list, max_length=64)
    api_key: str | None = Field(default=None, max_length=4096)
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    max_output_tokens: int | None = Field(default=None, ge=1, le=200_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    supports_temperature: bool = True


class ProviderDiscoverRequest(_Body):
    """用「尚未保存」的 Key 探测连通性并拉取模型列表；Key 只在内存里。"""

    api_key: str = Field(min_length=1, max_length=4096)
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    protocol: ProviderProtocol | None = None


class ProviderFromPresetRequest(_Body):
    """按预置创建 Provider：默认只需 preset_id + api_key + model。"""

    preset_id: str = Field(min_length=2, max_length=63)
    api_key: str = Field(min_length=1, max_length=4096)
    model: str = Field(min_length=1, max_length=128)
    label: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    max_output_tokens: int | None = Field(default=None, ge=1, le=200_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    supports_temperature: bool = True


class DefaultProviderRequest(_Body):
    """设置默认 Planner Provider；``provider_id=None`` 表示清除。"""

    provider_id: str | None = Field(default=None, max_length=64)


class ProxySettingsRequest(_Body):
    """代理模式：跟随系统 / 手动填写 / 显式直连。"""

    mode: Literal["system", "manual", "none"]
    url: str | None = Field(default=None, max_length=512)


class ProviderUpdateRequest(_Body):
    """修改 Provider；``api_key`` 为空字符串表示清除。"""

    label: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=8, max_length=512)
    default_model: str | None = Field(default=None, min_length=1, max_length=128)
    models: list[str] | None = Field(default=None, max_length=64)
    api_key: str | None = Field(default=None, max_length=4096)
    clear_api_key: bool = False
    timeout_seconds: float | None = Field(default=None, gt=0, le=600)
    max_output_tokens: int | None = Field(default=None, ge=1, le=200_000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    supports_temperature: bool | None = None


class ChatStartRequest(_Body):
    """创建规划对话。"""

    title: str = Field(min_length=1, max_length=200)
    provider_id: str | None = Field(default=None, max_length=64)


class ChatSendRequest(_Body):
    """发送一轮对话。"""

    provider_id: str = Field(min_length=2, max_length=64)
    message: str = Field(min_length=1, max_length=8000)
    model: str | None = Field(default=None, max_length=128)
    policy: RoutePolicyKind = RoutePolicyKind.BULK_FIRST
    storage_root: str | None = Field(default=None, max_length=1024)


class PlanDraftRequest(_Body):
    """保存一份结构化草稿（由对话生成或用户手工编辑）。"""

    plan: dict[str, object]


class PlanValidateRequest(_Body):
    """校验计划；``stage=confirm`` 会要求路线已资格验证。"""

    stage: Literal["draft", "confirm"] = "draft"


class PlanConfirmRequest(_Body):
    """人工确认计划（不可逆的状态推进）。"""

    confirmed_by: str = Field(min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=1024)


class JobCreateRequest(_Body):
    """为已确认计划创建执行作业。"""

    plan_id: str = Field(min_length=2, max_length=64)
    run_now: bool = True
    max_workers: int | None = Field(default=None, ge=1, le=64)


class RunStartRequest(_Body):
    """在 API 进程内后台执行一个 Manifest 采集计划（CLI/MCP 派发交接）。"""

    plan_id: str = Field(min_length=2, max_length=128)
    max_workers: int | None = Field(default=None, ge=1, le=64)


class TaskAction(_Body):
    """任务控制动作。"""

    reason: str | None = Field(default=None, max_length=512)
    priority: str | None = Field(default=None, pattern=r"^(low|normal|high)$")


class QuickDownloadRequest(_Body):
    """快速下载：把一个显式 URL 作为完整采集任务派发。"""

    url: str = Field(min_length=8, max_length=4096)
    size_bytes: int = Field(gt=0, le=8 * 1024 * 1024 * 1024)
    name: str = Field(default="download.bin", min_length=1, max_length=255)
    title: str | None = Field(default=None, max_length=200)
    source_id: str = Field(default="rdh-quick", min_length=1, max_length=64)


class BenchmarkRunRequest(_Body):
    """测速请求。``target`` 必须是 http/https URL。"""

    target: str = Field(min_length=8, max_length=2048)
    method: BenchmarkMethod = BenchmarkMethod.THROUGHPUT
    max_bytes: int = Field(default=4 * 1024 * 1024, ge=1, le=64 * 1024 * 1024)
    timeout: float = Field(default=15.0, gt=0, le=300)
    samples: int = Field(default=3, ge=1, le=10)
    concurrency: int = Field(default=1, ge=1, le=8)
    route_id: str | None = Field(default=None, max_length=128)
    source_id: str | None = Field(default=None, max_length=128)


class RouteQualifyRequest(_Body):
    """对计划中的一条路线执行资格探活。

    ``benchmark_url`` 指向该路线上的**小型公开测试文件**；提供时执行真实传输基准，
    这是授予 ``QUALIFIED`` 的必要证据。留空只做健康探活，不会授予资格。
    """

    route_id: str = Field(min_length=2, max_length=180)
    benchmark_url: str | None = Field(default=None, max_length=2048)
    max_bytes: int = Field(default=4 * 1024 * 1024, ge=1, le=64 * 1024 * 1024)


class StorageValidateRequest(_Body):
    """校验一个存储路径是否可写、空间是否足够。"""

    path: str = Field(min_length=1, max_length=1024)
    required_bytes: int = Field(default=0, ge=0)
    create: bool = False


class StorageMigrateRequest(_Body):
    """把某个请求已完成的文件迁移到新的存储根。"""

    request_id: str = Field(min_length=2, max_length=128)
    target_root: str = Field(min_length=1, max_length=1024)
    dry_run: bool = True


class CleanupRequest(_Body):
    """清理任务文件。``confirm=False`` 只预演，不删任何字节。"""

    confirm: bool = False


class SourcePauseRequest(_Body):
    """按数据源暂停/恢复（只影响该源）。"""

    paused: bool = True
    reason: str | None = Field(default=None, max_length=512)


class StorageSettingsRequest(_Body):
    """保存用户选择的数据默认根。``default_root=None`` 表示回到配置文件默认值。"""

    default_root: str | None = Field(default=None, max_length=1024)


class StorageBrowseRequest(_Body):
    """目录浏览请求。``path`` 为空时从用户主目录开始。"""

    path: str | None = Field(default=None, max_length=1024)


class StorageCreateRequest(_Body):
    """创建目录（用户显式点击"创建"才执行）。"""

    path: str = Field(min_length=1, max_length=1024)


class DiskBrowseRequest(_Body):
    """浏览某个磁盘内的目录（路径必须在该挂载点内）。"""

    disk_id: str = Field(min_length=1, max_length=256)
    path: str | None = Field(default=None, max_length=1024)


class DiskProbeRequest(_Body):
    """探测磁盘当前可写性与剩余空间。"""

    disk_id: str = Field(min_length=1, max_length=256)
    required_bytes: int = Field(default=0, ge=0)


class DiskCreateDirRequest(_Body):
    """在磁盘内创建目录。"""

    disk_id: str = Field(min_length=1, max_length=256)
    parent: str = Field(min_length=1, max_length=1024)
    name: str = Field(min_length=1, max_length=255)
