"""Google Earth Engine 数据源适配器。

远端形态
--------
GEE 不像 NCAR 那样暴露静态文件目录，而是"提交 Export 任务 → 服务端排队生成 →
轮询状态 → 产物落到 Drive 或 Cloud Storage"。本模块把它建模为与 CDS 相同的
两阶段流程（ADR-0002 第 5 节）：

1. **发现阶段（本模块）**：把科学需求翻译成 :class:`GeeExportSpec`，提交 Export
   任务，轮询到终态，取得产物 URI 与大小，产出 ``access_route=gee_export`` 的
   :class:`~researchdatahub.core.models.SourceAsset`。
2. **传输阶段**：只从 ``SourceAsset.origin_uri`` 取字节；Drive/GCS 的授权访问由
   传输层负责，本模块不搬运字节。

证据分级
--------
* **连通性**：对 ``earthengine.googleapis.com`` 发一次 GET 只说明网络可达；
* **认证**：需要 Service Account / OAuth 凭据 + ``ee.Initialize``；
* **数据集权限**：需要真实 ``ee.data.getAsset`` / Export 才能确认。

三者互不等价。缺少凭据、缺少 ``earthengine-api`` 或缺少 project 时，本适配器返回
结构化错误（``detail["gee.classification"]``），**不会伪造成功**。

未验证项（不得当成事实）
------------------------
* Export 状态与 ``destination_uris`` 的实际字段形状来自 Google 文档；本工作区没有
  凭据，未做真实调用（``NOT_RUN``）。
* Drive 文件 / GCS 对象的字节大小查询、Service Account 的 Drive 目录共享与 GCS
  桶权限，均未验证。
* ``ee.Geometry.Rectangle`` 使用 ``[west, south, east, north]``（GeoJSON bbox 顺序）；
  该顺序属于显式建模，未由真实导出反证。
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar, Final, Protocol, cast
from urllib.parse import quote, urlsplit

import httpx

from researchdatahub.config.models import GeeSourceConfig, SourceConfig
from researchdatahub.core.errors import (
    MetadataError,
    SourceError,
    SourceNotFoundError,
    SourceUnavailableError,
)
from researchdatahub.core.models import (
    AccessRoute,
    DatasetRequest,
    JsonValue,
    SourceAsset,
    SourceMetadata,
    VerticalLevelKind,
)
from researchdatahub.sources.base import (
    DEFAULT_TIMEOUT_SECONDS,
    AdapterCapabilities,
    SourceAdapter,
    as_utc,
    asset_id_for,
    build_asset,
    build_source_metadata,
    json_safe,
    parse_checksum_or_none,
    require_text,
    utcnow,
)

__all__ = [
    "GEE_API_ROOT",
    "EePythonBridge",
    "GEEAdapter",
    "GeeClientBridge",
    "GeeCredentialSource",
    "GeeDependencies",
    "GeeExportLifecycle",
    "GeeExportResult",
    "GeeExportSpec",
    "GeeFailureKind",
    "GeeSubmission",
    "GeeTaskRef",
    "GeeTaskSnapshot",
    "GeeTaskState",
    "gee_adapter_from_config",
    "probe_gee_dependencies",
]

logger = logging.getLogger(__name__)

GEE_API_ROOT: Final[str] = "https://earthengine.googleapis.com"
"""Earth Engine REST 根；只用于元数据展示与 ``origin_uri``，不代替真实 Export 调用。"""

GEE_SCOPES: Final[tuple[str, ...]] = (
    "https://www.googleapis.com/auth/earthengine",
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/drive",
)
"""Service Account / OAuth 所需作用域；Drive 导出需要 Drive 权限。"""

_POLL_INTERVAL_SECONDS: Final[float] = 5.0
_UNPROBED: Final[object] = object()
"""依赖探测尚未执行的哨兵（``None`` 表示已探测且缺失）。"""

_SAFE_FILE_NAME: Final = re.compile(r"[^A-Za-z0-9._-]+")
_FORMAT_EXTENSION: Final[dict[str, str]] = {
    "GeoTIFF": ".tif",
    "CSV": ".csv",
    "TFRecord": ".tfrecord",
}
_CONTENT_TYPE: Final[dict[str, str]] = {
    "GeoTIFF": "image/tiff",
    "CSV": "text/csv",
    "TFRecord": "application/octet-stream",
}
_TASK_PAYLOAD_KEYS: Final[tuple[str, ...]] = (
    "state",
    "description",
    "error_message",
    "destination_uris",
    "attempt",
    "creation_timestamp_ms",
    "update_timestamp_ms",
    "batch_eecu_usage_seconds",
)


class GeeFailureKind(StrEnum):
    """GEE 失败分类（写入 ``detail["gee.classification"]``，供调度与前端分流）。"""

    MISSING_DEPENDENCY = "missing_dependency"
    MISSING_CREDENTIALS = "missing_credentials"
    MISSING_PROJECT = "missing_project"
    INVALID_CONFIGURATION = "invalid_configuration"
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    DATASET_NOT_FOUND = "dataset_not_found"
    EXPORT_FAILED = "export_failed"
    TIMEOUT = "timeout"
    ARTIFACT_SIZE_UNKNOWN = "artifact_size_unknown"
    UNSUPPORTED_ASSET_KIND = "unsupported_asset_kind"
    INVALID_RESPONSE = "invalid_response"


def _failure_detail(kind: GeeFailureKind, **extra: object) -> dict[str, JsonValue]:
    """构造结构化错误 detail；不包含任何凭据内容。"""
    detail: dict[str, JsonValue] = {"gee.classification": kind.value}
    for key, value in extra.items():
        if value is not None:
            detail[key] = json_safe(value)
    return detail


class GeeTaskState(StrEnum):
    """Earth Engine Export 任务状态（取值来自官方 API 文档）。"""

    READY = "READY"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    UNKNOWN = "UNKNOWN"

    @property
    def terminal(self) -> bool:
        """是否为终态（成功或失败）。"""
        return self in {
            GeeTaskState.COMPLETED,
            GeeTaskState.FAILED,
            GeeTaskState.CANCELLED,
        }

    @property
    def failed(self) -> bool:
        """是否为失败终态。"""
        return self.terminal and self is not GeeTaskState.COMPLETED


def _parse_task_state(raw: str) -> GeeTaskState:
    try:
        return GeeTaskState(raw.strip().upper())
    except ValueError:
        return GeeTaskState.UNKNOWN


@dataclass(frozen=True)
class GeeExportSpec:
    """一次 Export 请求的完整声明（纯数据，不含网络对象）。"""

    dataset_id: str
    ee_asset_id: str
    asset_kind: str
    bands: tuple[str, ...]
    start_date: str
    end_date: str
    region: tuple[float, float, float, float]
    scale_meters: int
    destination: str
    file_name: str
    file_format: str
    drive_folder: str | None = None
    gcs_bucket: str | None = None
    reducer: str | None = None
    max_pixels: int = 10**13

    def as_extension(self) -> dict[str, JsonValue]:
        """稳定的 JSON 表示，写入 ``SourceMetadata.extensions`` 供审计。"""
        return {
            "dataset_id": self.dataset_id,
            "asset_id": self.ee_asset_id,
            "asset_kind": self.asset_kind,
            "bands": list(self.bands),
            "start_date": self.start_date,
            "end_date": self.end_date,
            "region": list(self.region),
            "region_order": ["west", "south", "east", "north"],
            "scale_meters": self.scale_meters,
            "destination": self.destination,
            "drive_folder": self.drive_folder,
            "gcs_bucket": self.gcs_bucket,
            "file_name": self.file_name,
            "file_format": self.file_format,
            "reducer": self.reducer,
            "max_pixels": self.max_pixels,
        }


@dataclass(frozen=True)
class GeeTaskRef:
    """已启动 Export 任务的句柄。"""

    task_id: str
    spec: GeeExportSpec


@dataclass(frozen=True)
class GeeTaskSnapshot:
    """某一时刻的 Export 状态快照。"""

    task_id: str
    state: GeeTaskState
    raw_state: str
    observed_at: datetime
    error_message: str | None = None
    destination_uris: tuple[str, ...] = ()
    raw: Mapping[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class GeeExportResult:
    """Export 完成后的产物信息；``size_bytes=None`` 表示无法确认大小。"""

    task_id: str
    destination_uris: tuple[str, ...]
    size_bytes: int | None
    content_type: str | None
    checksum_raw: JsonValue = None
    raw: Mapping[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True)
class GeeSubmission:
    """一次已提交的 Export（生命周期起点）。"""

    spec: GeeExportSpec
    remote: GeeTaskRef
    submitted_at: datetime


class GeeClientBridge(Protocol):
    """GEE 客户端桥接协议：把官方 SDK 收敛成 submit/poll/result/probe 四步。"""

    def submit(self, spec: GeeExportSpec) -> GeeTaskRef:
        """提交 Export 任务并返回远端句柄。"""
        ...

    def poll(self, remote: GeeTaskRef) -> GeeTaskSnapshot:
        """查询任务状态（不下载产物）。"""
        ...

    def result(self, remote: GeeTaskRef) -> GeeExportResult:
        """取得产物 URI 与已知大小；大小无法确认时 ``size_bytes=None``。"""
        ...

    def probe(self, asset_id: str) -> bool:
        """轻量探测：当前凭据能否读取指定 asset（不代表导出成功）。"""
        ...


@dataclass(frozen=True)
class GeeDependencies:
    """已安装的 Earth Engine 客户端（只在探测成功后存在）。"""

    ee: Any
    """官方 ``ee`` 模块；用 ``Any`` 是因为它没有发布类型标注。"""


def probe_gee_dependencies() -> GeeDependencies | None:
    """尝试导入 ``earthengine-api``；缺失返回 ``None``（懒加载，不在 import 期失败）。"""
    try:
        ee_module = importlib.import_module("ee")
    except ImportError:
        return None
    return GeeDependencies(ee=ee_module)


def _parse_json_object(raw: str, *, origin: str) -> Mapping[str, Any]:
    """解析 JSON 对象；错误信息只说明来源与失败类型，绝不回显内容。"""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SourceUnavailableError(
            "GEE credential JSON is malformed",
            detail=_failure_detail(GeeFailureKind.AUTHENTICATION, origin=origin),
        ) from exc
    if not isinstance(payload, Mapping):
        raise SourceUnavailableError(
            "GEE credential JSON must be an object",
            detail=_failure_detail(GeeFailureKind.AUTHENTICATION, origin=origin),
        )
    return {str(key): value for key, value in payload.items()}


@dataclass(frozen=True)
class GeeCredentialSource:
    """认证引用：只保存路径/环境变量名，不保存密钥内容。

    ``load_service_account_info`` 在真正需要时才读取文件或环境变量；读取失败会抛
    结构化 :class:`SourceUnavailableError`，错误里只出现变量名/字段名。
    """

    project: str | None
    service_account_file: str | None = None
    service_account_env: str | None = None
    oauth_credentials_file: str | None = None

    @property
    def configured(self) -> bool:
        """是否声明了任意一种认证引用。"""
        return bool(
            (self.service_account_file or "").strip()
            or (self.service_account_env or "").strip()
            or (self.oauth_credentials_file or "").strip()
        )

    @property
    def missing(self) -> tuple[str, ...]:
        """缺失的认证项（键名，不含值）。"""
        missing: list[str] = []
        if not (self.project or "").strip():
            missing.append("gee.project")
        if not self.configured:
            missing.append(
                "gee.service_account_file / gee.service_account_env / gee.oauth_credentials_file"
            )
        return tuple(missing)

    def load_service_account_info(self) -> Mapping[str, Any]:
        """读取 Service Account JSON（文件或环境变量内容）。

        Raises
        ------
        SourceUnavailableError
            未配置、变量缺失、文件不可读、JSON 非法或缺少必需字段。
        """
        if self.service_account_env:
            raw = os.environ.get(self.service_account_env)
            if not raw:
                raise SourceUnavailableError(
                    "GEE service account environment variable is empty or unset",
                    detail=_failure_detail(
                        GeeFailureKind.MISSING_CREDENTIALS,
                        environment_variable=self.service_account_env,
                    ),
                )
            info = _parse_json_object(
                raw, origin=f"environment variable {self.service_account_env}"
            )
        elif self.service_account_file:
            path = Path(self.service_account_file).expanduser()
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise SourceUnavailableError(
                    "GEE service account file could not be read",
                    detail=_failure_detail(
                        GeeFailureKind.AUTHENTICATION, error_type=type(exc).__name__
                    ),
                ) from exc
            info = _parse_json_object(raw, origin="service account file")
        else:
            raise SourceUnavailableError(
                "GEE service account credentials are not configured",
                detail=_failure_detail(GeeFailureKind.MISSING_CREDENTIALS),
            )
        missing_fields = [
            key
            for key in ("client_email", "private_key", "token_uri")
            if not str(info.get(key) or "").strip()
        ]
        if missing_fields:
            raise SourceUnavailableError(
                "GEE service account JSON is missing required fields",
                detail=_failure_detail(
                    GeeFailureKind.AUTHENTICATION, missing_fields=missing_fields
                ),
            )
        return info

    def load_oauth_credentials(self) -> Mapping[str, Any]:
        """读取 OAuth 用户授权 JSON。

        Raises
        ------
        SourceUnavailableError
            未配置、文件不可读、JSON 非法或缺少必需字段。
        """
        if not self.oauth_credentials_file:
            raise SourceUnavailableError(
                "GEE OAuth credentials are not configured",
                detail=_failure_detail(GeeFailureKind.MISSING_CREDENTIALS),
            )
        path = Path(self.oauth_credentials_file).expanduser()
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SourceUnavailableError(
                "GEE OAuth credentials file could not be read",
                detail=_failure_detail(
                    GeeFailureKind.AUTHENTICATION, error_type=type(exc).__name__
                ),
            ) from exc
        info = _parse_json_object(raw, origin="OAuth credentials file")
        missing_fields = [
            key
            for key in ("client_id", "client_secret", "refresh_token")
            if not str(info.get(key) or "").strip()
        ]
        if missing_fields:
            raise SourceUnavailableError(
                "GEE OAuth credentials JSON is missing required fields",
                detail=_failure_detail(
                    GeeFailureKind.AUTHENTICATION, missing_fields=missing_fields
                ),
            )
        return info


def _truncate_task_payload(payload: Mapping[str, Any]) -> dict[str, JsonValue]:
    """只保留诊断需要的字段，避免把整份远端响应写进资产扩展。"""
    selected: dict[str, JsonValue] = {}
    for key in _TASK_PAYLOAD_KEYS:
        if key in payload:
            selected[key] = json_safe(payload[key])
    return selected


def _build_export_image(ee: Any, spec: GeeExportSpec) -> Any:
    """用 ``ee`` 构造待导出的 Image；集合归约方式必须由配置显式给出。"""
    region = ee.Geometry.Rectangle(list(spec.region))
    if spec.asset_kind == "image":
        image = ee.Image(spec.ee_asset_id)
        if spec.bands:
            image = image.select(list(spec.bands))
        return image.clip(region)
    if spec.asset_kind == "image_collection":
        if spec.reducer is None:
            raise SourceUnavailableError(
                "GEE image_collection exports require an explicit gee.collection_reducer",
                detail=_failure_detail(
                    GeeFailureKind.UNSUPPORTED_ASSET_KIND,
                    asset_id=spec.ee_asset_id,
                    allowed=["to_bands", "median", "mean", "mosaic"],
                ),
            )
        collection = (
            ee.ImageCollection(spec.ee_asset_id)
            .filterDate(spec.start_date, spec.end_date)
            .filterBounds(region)
        )
        if spec.bands:
            collection = collection.select(list(spec.bands))
        reducers = {
            "to_bands": collection.toBands,
            "median": collection.median,
            "mean": collection.mean,
            "mosaic": collection.mosaic,
        }
        return reducers[spec.reducer]().clip(region)
    raise SourceUnavailableError(
        "unsupported GEE asset kind",
        detail=_failure_detail(
            GeeFailureKind.UNSUPPORTED_ASSET_KIND, asset_kind=spec.asset_kind
        ),
    )


class EePythonBridge:
    """用官方 ``earthengine-api`` 实现 :class:`GeeClientBridge`。

    依赖缺失时抛 :class:`SourceUnavailableError`（懒加载，不在 import 期失败）。
    任何异常消息都不包含凭据内容。
    """

    def __init__(
        self,
        *,
        credentials: GeeCredentialSource,
        dependencies: GeeDependencies | None = None,
        artifact_size_probe: Callable[[str, Any], int | None] | None = None,
    ) -> None:
        self._credentials = credentials
        self._dependencies = dependencies
        self._artifact_size_probe = artifact_size_probe
        self._ee: Any = None
        self._google_credentials: Any = None
        self._lock = threading.Lock()

    # -- 初始化 ------------------------------------------------------------ #
    def _build_google_credentials(self) -> Any:
        if self._credentials.service_account_env or self._credentials.service_account_file:
            info = self._credentials.load_service_account_info()
            module = importlib.import_module("google.oauth2.service_account")
            return module.Credentials.from_service_account_info(dict(info), scopes=list(GEE_SCOPES))
        if self._credentials.oauth_credentials_file:
            info = self._credentials.load_oauth_credentials()
            module = importlib.import_module("google.oauth2.credentials")
            return module.Credentials.from_authorized_user_info(
                dict(info), scopes=list(GEE_SCOPES)
            )
        raise SourceUnavailableError(
            "GEE credentials are not configured",
            detail=_failure_detail(GeeFailureKind.MISSING_CREDENTIALS),
        )

    def _ensure_ee(self) -> Any:
        ee_module = self._ee
        if ee_module is not None:
            return ee_module
        with self._lock:
            ee_module = self._ee
            if ee_module is not None:
                return ee_module
            dependencies = self._dependencies or probe_gee_dependencies()
            if dependencies is None:
                raise SourceUnavailableError(
                    "Google Earth Engine client dependencies are not installed "
                    "(need earthengine-api and google-auth)",
                    detail=_failure_detail(
                        GeeFailureKind.MISSING_DEPENDENCY,
                        missing=["earthengine-api"],
                    ),
                )
            if not (self._credentials.project or "").strip():
                raise SourceUnavailableError(
                    "GEE project is not configured (sources.<id>.gee.project)",
                    detail=_failure_detail(GeeFailureKind.MISSING_PROJECT),
                )
            google_credentials = self._build_google_credentials()
            try:
                dependencies.ee.Initialize(
                    credentials=google_credentials, project=self._credentials.project
                )
            except Exception as exc:
                raise SourceUnavailableError(
                    "Earth Engine initialization failed",
                    detail=_failure_detail(
                        GeeFailureKind.AUTHENTICATION, error_type=type(exc).__name__
                    ),
                ) from exc
            self._google_credentials = google_credentials
            self._ee = dependencies.ee
            return dependencies.ee

    # -- GeeClientBridge --------------------------------------------------- #
    def submit(self, spec: GeeExportSpec) -> GeeTaskRef:
        """启动 Export 任务；失败折算为结构化 :class:`SourceUnavailableError`。"""
        ee = self._ensure_ee()
        try:
            image = _build_export_image(ee, spec)
            common: dict[str, Any] = {
                "image": image,
                "description": spec.file_name,
                "fileNamePrefix": spec.file_name,
                "region": list(spec.region),
                "scale": spec.scale_meters,
                "fileFormat": spec.file_format,
                "maxPixels": spec.max_pixels,
            }
            if spec.destination == "gcs":
                if not spec.gcs_bucket:
                    raise SourceUnavailableError(
                        "GEE GCS export requires a bucket",
                        detail=_failure_detail(GeeFailureKind.INVALID_CONFIGURATION),
                    )
                task = ee.batch.Export.image.toCloudStorage(bucket=spec.gcs_bucket, **common)
            elif spec.destination == "drive":
                if spec.drive_folder:
                    common["folder"] = spec.drive_folder
                task = ee.batch.Export.image.toDrive(**common)
            else:
                raise SourceUnavailableError(
                    "unsupported GEE export destination",
                    detail=_failure_detail(
                        GeeFailureKind.INVALID_CONFIGURATION, destination=spec.destination
                    ),
                )
            task.start()
            task_id = str(getattr(task, "id", "") or "").strip()
        except SourceError:
            raise
        except Exception as exc:
            raise SourceUnavailableError(
                "GEE export submission failed",
                detail=_failure_detail(
                    GeeFailureKind.EXPORT_FAILED, error_type=type(exc).__name__
                ),
            ) from exc
        if not task_id:
            raise SourceUnavailableError(
                "GEE export task did not return a task id",
                detail=_failure_detail(GeeFailureKind.INVALID_RESPONSE),
            )
        return GeeTaskRef(task_id=task_id, spec=spec)

    def poll(self, remote: GeeTaskRef) -> GeeTaskSnapshot:
        """查询任务状态。"""
        ee = self._ensure_ee()
        try:
            statuses = ee.data.getTaskStatus(remote.task_id)
        except SourceError:
            raise
        except Exception as exc:
            raise SourceUnavailableError(
                "GEE task status query failed",
                detail=_failure_detail(
                    GeeFailureKind.EXPORT_FAILED, error_type=type(exc).__name__
                ),
            ) from exc
        if not isinstance(statuses, Sequence) or isinstance(statuses, (str, bytes)) or not statuses:
            raise SourceUnavailableError(
                "GEE task status response is empty or not a list",
                detail=_failure_detail(GeeFailureKind.INVALID_RESPONSE),
            )
        payload = statuses[0]
        if not isinstance(payload, Mapping):
            raise SourceUnavailableError(
                "GEE task status entry is not an object",
                detail=_failure_detail(GeeFailureKind.INVALID_RESPONSE),
            )
        raw_state = str(payload.get("state") or "UNKNOWN")
        raw_uris = payload.get("destination_uris") or []
        uris: tuple[str, ...] = ()
        if isinstance(raw_uris, Sequence) and not isinstance(raw_uris, (str, bytes)):
            uris = tuple(str(item) for item in raw_uris if isinstance(item, str) and item.strip())
        error_message = payload.get("error_message")
        return GeeTaskSnapshot(
            task_id=remote.task_id,
            state=_parse_task_state(raw_state),
            raw_state=raw_state,
            observed_at=utcnow(),
            error_message=str(error_message) if error_message else None,
            destination_uris=uris,
            raw=_truncate_task_payload(payload),
        )

    def result(self, remote: GeeTaskRef) -> GeeExportResult:
        """取得产物 URI；大小无法确认时 ``size_bytes=None``。"""
        snapshot = self.poll(remote)
        if snapshot.state is not GeeTaskState.COMPLETED:
            raise SourceUnavailableError(
                "GEE export is not complete",
                detail=_failure_detail(
                    GeeFailureKind.EXPORT_FAILED, remote_state=snapshot.raw_state
                ),
            )
        if not snapshot.destination_uris:
            raise SourceUnavailableError(
                "GEE export completed without a destination URI",
                detail=_failure_detail(GeeFailureKind.INVALID_RESPONSE),
            )
        size = self._artifact_size(snapshot.destination_uris[0])
        return GeeExportResult(
            task_id=remote.task_id,
            destination_uris=snapshot.destination_uris,
            size_bytes=size,
            content_type=_CONTENT_TYPE.get(remote.spec.file_format),
            checksum_raw=None,
            raw=snapshot.raw,
        )

    def probe(self, asset_id: str) -> bool:
        """检查当前凭据能否读取 asset；任何失败都返回 ``False``。"""
        ee = self._ensure_ee()
        try:
            ee.data.getAsset(asset_id)
        except Exception:
            return False
        return True

    # -- 产物大小 ---------------------------------------------------------- #
    def _artifact_size(self, uri: str) -> int | None:
        """查询 GCS 对象或 Drive 文件的字节数；无法确认时返回 ``None``。"""
        if self._artifact_size_probe is not None:
            try:
                return self._artifact_size_probe(uri, self._google_credentials)
            except Exception:
                return None
        if uri.startswith("gs://"):
            return self._gcs_object_size(uri)
        if "drive.google.com" in uri:
            return self._drive_file_size(uri)
        return None

    def _gcs_object_size(self, uri: str) -> int | None:
        bucket_name, _, key = uri[len("gs://") :].partition("/")
        if not bucket_name or not key:
            return None
        try:
            storage = importlib.import_module("google.cloud.storage")
            client = storage.Client(
                credentials=self._google_credentials,
                project=self._credentials.project,
            )
            blob = client.bucket(bucket_name).get_blob(key)
        except Exception:
            return None
        return int(blob.size) if blob is not None and blob.size is not None else None

    def _drive_file_size(self, uri: str) -> int | None:
        file_id = _drive_file_id(uri)
        if file_id is None:
            return None
        try:
            discovery = importlib.import_module("googleapiclient.discovery")
            service = discovery.build(
                "drive", "v3", credentials=self._google_credentials, cache_discovery=False
            )
            metadata = service.files().get(fileId=file_id, fields="size,mimeType").execute()
        except Exception:
            return None
        size = metadata.get("size") if isinstance(metadata, Mapping) else None
        return int(size) if isinstance(size, (int, str)) and str(size).isdigit() else None


def _drive_file_id(uri: str) -> str | None:
    """从常见 Drive URL 中提取文件 ID；无法识别时返回 ``None``。"""
    parts = urlsplit(uri)
    segments = [item for item in parts.path.split("/") if item]
    for index, segment in enumerate(segments):
        if segment == "d" and index + 1 < len(segments):
            return segments[index + 1]
    query_marker = "id="
    if query_marker in parts.query:
        candidate = parts.query.split(query_marker, 1)[1].split("&", 1)[0]
        return candidate or None
    return None


class GeeExportLifecycle:
    """Export 任务生命周期：submit → poll → result。

    该类只做请求编排，不碰传输：产物落到 Drive/GCS 后，由传输层按 ``origin_uri`` 取字节。
    """

    default_timeout_seconds: float = 3600.0

    def __init__(
        self,
        bridge: GeeClientBridge,
        *,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._bridge = bridge
        self._clock = clock
        self._sleep = sleep

    def submit(self, spec: GeeExportSpec) -> GeeSubmission:
        """提交 Export 并记录提交时间。"""
        remote = self._bridge.submit(spec)
        return GeeSubmission(
            spec=spec,
            remote=remote,
            submitted_at=as_utc(self._clock(), field="submitted_at"),
        )

    def poll(self, submission: GeeSubmission) -> GeeTaskSnapshot:
        """查询一次状态（不等待）。"""
        return self._bridge.poll(submission.remote)

    def wait(
        self,
        submission: GeeSubmission,
        *,
        timeout_seconds: float | None = None,
        initial_interval: float = _POLL_INTERVAL_SECONDS,
        max_interval: float = 60.0,
        max_polls: int = 1000,
    ) -> GeeTaskSnapshot:
        """轮询到成功/失败终态或超时。

        Raises
        ------
        SourceUnavailableError
            失败终态、未知状态或超时；错误 detail 带 ``gee.classification``。
        """
        budget = self.default_timeout_seconds if timeout_seconds is None else timeout_seconds
        started = self._clock()
        interval = initial_interval
        polls = 0
        while True:
            snapshot = self.poll(submission)
            if snapshot.state is GeeTaskState.COMPLETED:
                return snapshot
            if snapshot.state.failed:
                detail: dict[str, Any] = _failure_detail(
                    GeeFailureKind.EXPORT_FAILED,
                    task_id=submission.remote.task_id,
                    remote_state=snapshot.raw_state,
                )
                if snapshot.error_message:
                    detail["gee.remote_error"] = snapshot.error_message
                if snapshot.raw:
                    detail["gee.remote"] = dict(snapshot.raw)
                raise SourceUnavailableError(
                    f"GEE export ended in state {snapshot.raw_state!r}",
                    detail=detail,
                )
            if snapshot.state is GeeTaskState.UNKNOWN:
                raise SourceUnavailableError(
                    "GEE export returned an unrecognized state",
                    detail=_failure_detail(
                        GeeFailureKind.INVALID_RESPONSE,
                        task_id=submission.remote.task_id,
                        remote_state=snapshot.raw_state,
                    ),
                )
            polls += 1
            elapsed = (as_utc(self._clock(), field="clock") - started).total_seconds()
            if polls >= max_polls or elapsed + interval > budget:
                raise SourceUnavailableError(
                    "GEE export did not finish before the polling deadline",
                    detail=_failure_detail(
                        GeeFailureKind.TIMEOUT,
                        task_id=submission.remote.task_id,
                        polls=polls,
                        elapsed_seconds=round(elapsed, 3),
                        timeout_seconds=budget,
                    ),
                )
            self._sleep(interval)
            interval = min(interval * 1.5, max_interval)

    def results(self, submission: GeeSubmission) -> GeeExportResult:
        """取得产物信息。

        Raises
        ------
        SourceUnavailableError
            任务未成功或远端查询失败。
        """
        result = self._bridge.result(submission.remote)
        return result

    def resolve(
        self,
        submission: GeeSubmission,
        *,
        timeout_seconds: float | None = None,
        initial_interval: float = _POLL_INTERVAL_SECONDS,
        max_interval: float = 60.0,
        max_polls: int = 1000,
    ) -> GeeExportResult:
        """``wait`` + ``results`` 的组合快捷方式。"""
        self.wait(
            submission,
            timeout_seconds=timeout_seconds,
            initial_interval=initial_interval,
            max_interval=max_interval,
            max_polls=max_polls,
        )
        return self.results(submission)


def _export_file_name(
    dataset_id: str,
    start: datetime,
    end: datetime,
    bands: Sequence[str],
) -> str:
    """生成稳定、GEE 可接受的导出文件名（不含扩展名）。"""
    band_part = "-".join(bands[:8]) or "all"
    raw = f"{dataset_id}_{start:%Y%m%d}_{end:%Y%m%d}_{band_part}"
    sanitized = _SAFE_FILE_NAME.sub("_", raw).strip("_")
    return (sanitized or "gee_export")[:100]


def _download_uri(destination_uri: str) -> str:
    """把 ``gs://`` 目标转成可获取的 HTTPS 地址；其它 URI 原样保留。"""
    if not destination_uri.startswith("gs://"):
        return destination_uri
    bucket, _, key = destination_uri[len("gs://") :].partition("/")
    if not bucket or not key:
        return destination_uri
    return f"https://storage.googleapis.com/{quote(bucket, safe='')}/{quote(key, safe='/')}"


def _artifact_file_name(destination_uri: str, spec: GeeExportSpec) -> str:
    """优先使用产物 URI 里的文件名；否则按配置的文件格式补扩展名。"""
    candidate = urlsplit(destination_uri).path.rstrip("/").rsplit("/", 1)[-1]
    if "." in candidate and candidate not in {".", ".."}:
        return candidate[:512]
    extension = _FORMAT_EXTENSION.get(spec.file_format, "")
    return f"{spec.file_name}{extension}"[:512]


def _credential_source_from_config(gee: GeeSourceConfig) -> GeeCredentialSource:
    """把配置引用转换为运行时认证源（只含路径/变量名）。"""
    return GeeCredentialSource(
        project=gee.project,
        service_account_file=gee.service_account_file,
        service_account_env=gee.service_account_env,
        oauth_credentials_file=gee.oauth_credentials_file,
    )


class GEEAdapter(SourceAdapter):
    """Google Earth Engine 数据源适配器（发现阶段提交 Export，不下载字节）。"""

    adapter_id: ClassVar[str] = "gee"

    def __init__(
        self,
        *,
        source_id: str = "gee",
        config: SourceConfig | None = None,
        gee_config: GeeSourceConfig | None = None,
        credential_source: GeeCredentialSource | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        request_timeout_seconds: float = GeeExportLifecycle.default_timeout_seconds,
        dependency_probe: Callable[[], GeeDependencies | None] = probe_gee_dependencies,
        bridge: GeeClientBridge | None = None,
        http_client: httpx.Client | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(
            source_id=source_id,
            config=config,
            timeout=timeout,
            http_client=http_client,
            clock=clock,
        )
        resolved_gee = gee_config if gee_config is not None else (config.gee if config else None)
        self._gee_config = resolved_gee
        self._credential_source = (
            credential_source
            if credential_source is not None
            else _credential_source_from_config(resolved_gee or GeeSourceConfig())
        )
        self._request_timeout_seconds = request_timeout_seconds
        self._dependency_probe = dependency_probe
        self._dependencies: GeeDependencies | object | None = _UNPROBED
        self._bridge = bridge
        self._bridge_instance: GeeClientBridge | None = None
        self._sleep = sleep
        self._lock = threading.Lock()

    @property
    def supported_routes(self) -> frozenset[str]:
        """GEE 适配器只产出 ``gee_export`` 路径的资产。"""
        return frozenset({AccessRoute.GEE_EXPORT.value})

    # -- 配置解析 ---------------------------------------------------------- #
    @property
    def gee_config(self) -> GeeSourceConfig:
        """GEE 专用配置；未提供时返回默认值（项目/凭据为空，能力如实报不可用）。"""
        return self._gee_config or GeeSourceConfig()

    @property
    def credential_source(self) -> GeeCredentialSource:
        """运行时认证引用（路径/变量名，不含内容）。"""
        return self._credential_source

    @property
    def credentials_configured(self) -> bool:
        """是否同时具备 project 与任一认证引用（不读取凭据内容）。"""
        return bool(self._credential_source.project) and self._credential_source.configured

    @property
    def asset_ids(self) -> Mapping[str, str]:
        """逻辑数据集 → EE asset ID；优先使用类型化配置，其次兼容 extensions。"""
        declared = dict(self.gee_config.asset_ids)
        if declared:
            return declared
        if self._config is not None:
            extension = self._config.extensions.get("gee.asset_ids")
            if isinstance(extension, Mapping):
                return {str(key): str(value) for key, value in extension.items() if value}
        return {}

    @property
    def band_names(self) -> Mapping[str, str]:
        """请求变量名 → EE 波段名；缺省原样使用变量名。"""
        declared = dict(self.gee_config.band_names)
        if declared:
            return declared
        if self._config is not None:
            extension = self._config.extensions.get("gee.band_names")
            if isinstance(extension, Mapping):
                return {str(key): str(value) for key, value in extension.items() if value}
        return {}

    def resolve_asset_id(self, dataset_id: str) -> str:
        """把逻辑数据集 ID 映射为 EE asset ID；未配置时如实报错，不猜测。

        Raises
        ------
        SourceNotFoundError
            没有该数据集的 EE asset 映射。
        """
        asset_id = self.asset_ids.get(dataset_id)
        if not asset_id:
            raise SourceNotFoundError(
                f"no Earth Engine asset mapping for dataset {dataset_id!r}; "
                "configure sources.<id>.gee.asset_ids",
                source_id=self.source_id,
                detail={
                    "dataset_id": dataset_id,
                    "configured": sorted(self.asset_ids),
                    "gee.classification": GeeFailureKind.DATASET_NOT_FOUND.value,
                },
            )
        return asset_id

    def asset_kind(self, dataset_id: str) -> str:
        """该数据集的 EE 资产类型（``image`` / ``image_collection``）。"""
        return str(self.gee_config.asset_kinds.get(dataset_id, "image"))

    # -- 配置校验与能力 ---------------------------------------------------- #
    def validate_configuration(self) -> tuple[str, ...]:
        """检查静态配置；返回问题列表，空元组表示具备可执行的最低条件。"""
        issues: list[str] = []
        gee = self.gee_config
        if not (self._credential_source.project or "").strip():
            issues.append("sources.<id>.gee.project is not configured")
        if not self._credential_source.configured:
            issues.append(
                "sources.<id>.gee.service_account_file / service_account_env / "
                "oauth_credentials_file is not configured"
            )
        if not self.asset_ids:
            issues.append("sources.<id>.gee.asset_ids has no dataset mapping")
        for dataset_id, asset_id in self.asset_ids.items():
            if not asset_id.strip():
                issues.append(f"empty Earth Engine asset id for dataset {dataset_id!r}")
        if gee.export_destination == "gcs" and not (gee.gcs_bucket or "").strip():
            issues.append("sources.<id>.gee.gcs_bucket is required for gcs exports")
        for dataset_id, kind in gee.asset_kinds.items():
            if kind == "image_collection" and gee.collection_reducer is None:
                issues.append(
                    f"dataset {dataset_id!r} is an image_collection but "
                    "sources.<id>.gee.collection_reducer is not set"
                )
        return tuple(issues)

    def _probe_dependencies(self) -> GeeDependencies | None:
        if self._dependencies is _UNPROBED:
            with self._lock:
                if self._dependencies is _UNPROBED:
                    self._dependencies = self._dependency_probe()
        return cast("GeeDependencies | None", self._dependencies)

    def _is_available(self) -> bool:
        return self._probe_dependencies() is not None and self.credentials_configured

    def capabilities(self) -> AdapterCapabilities:
        """如实列出已验证/未验证边界；**没有真实调用时 verified 为空**。"""
        dependencies = self._probe_dependencies()
        missing_dependencies: tuple[str, ...] = () if dependencies else ("earthengine-api",)
        missing_credentials = self._credential_source.missing
        if dependencies is None:
            reason = "Google Earth Engine client dependencies are not installed"
        elif missing_credentials:
            reason = "GEE project or credentials are not configured"
        else:
            reason = "GEE is configured; no real Earth Engine call has been made in this workspace"
        unverified = [
            "real Earth Engine authentication has not been exercised (NOT_RUN)",
            "Export task state and destination_uris payloads are implemented from the "
            "documented API, not observed",
            "artifact size lookup for Drive/GCS outputs is not verified",
            "service-account Drive folder sharing and GCS bucket permissions are not verified",
        ]
        if dependencies is None:
            unverified.append(
                "EE expression construction cannot be exercised without earthengine-api"
            )
        return AdapterCapabilities(
            adapter_id=self.adapter_id,
            source_id=self.source_id,
            available=dependencies is not None and self.credentials_configured,
            routes=("gee_export",),
            verified=(),
            unverified=tuple(unverified),
            missing_dependencies=missing_dependencies,
            missing_credentials=missing_credentials,
            reason=reason,
        )

    # -- SourceAdapter 钩子 ------------------------------------------------ #
    def _default_asset_id(self) -> str:
        names = list(self.asset_ids.values())
        if not names:
            raise SourceNotFoundError(
                "GEE adapter has no asset mapping configured",
                source_id=self.source_id,
                detail={"gee.classification": GeeFailureKind.DATASET_NOT_FOUND.value},
            )
        return names[0]

    def _describe(self) -> SourceMetadata:
        asset_id = self._default_asset_id()
        project = self._credential_source.project
        origin_uri = (
            f"{GEE_API_ROOT}/v1/projects/{quote(project, safe='')}"
            if project
            else GEE_API_ROOT
        )
        extensions: dict[str, JsonValue] = {
            "gee.project": project,
            "gee.asset_id": asset_id,
            "gee.export_destination": self.gee_config.export_destination,
            "gee.region_order": ["west", "south", "east", "north"],
            "gee.region_order_verified": False,
            "gee.real_call_verified": False,
        }
        return build_source_metadata(
            source_id=self.source_id,
            display_name=(
                self._config.display_name if self._config is not None else "Google Earth Engine"
            ),
            provider=(
                self._config.provider if self._config is not None else "Google Earth Engine"
            ),
            access_route=AccessRoute.GEE_EXPORT,
            dataset_id=asset_id,
            origin_uri=origin_uri,
            retrieved_at=self.clock(),
            protocol_version="v1",
            extensions=extensions,
        )

    def _health_check(self) -> bool:
        if not self.credentials_configured or self._probe_dependencies() is None:
            return False
        try:
            asset_id = self._default_asset_id()
            return bool(self._make_bridge().probe(asset_id))
        except Exception:
            logger.warning(
                "GEE health check failed: source_id=%s adapter=%s",
                self.source_id,
                self.adapter_id,
            )
            return False

    # -- 请求翻译 ---------------------------------------------------------- #
    def translate_request(self, request: DatasetRequest) -> GeeExportSpec:
        """把科学需求翻译为 Export 声明（纯函数，不提交、不下载）。"""
        asset_id = self.resolve_asset_id(request.dataset_id)
        gee = self.gee_config
        temporal = request.metadata.temporal_coverage
        spatial = request.metadata.spatial_extent
        kind = self.asset_kind(request.dataset_id)
        if kind == "image_collection" and gee.collection_reducer is None:
            raise SourceUnavailableError(
                "GEE image_collection exports require an explicit gee.collection_reducer",
                detail=_failure_detail(
                    GeeFailureKind.UNSUPPORTED_ASSET_KIND,
                    dataset_id=request.dataset_id,
                    allowed=["to_bands", "median", "mean", "mosaic"],
                ),
            )
        if gee.export_destination == "gcs" and not (gee.gcs_bucket or "").strip():
            raise MetadataError(
                "GEE gcs export requires gee.gcs_bucket",
                source_id=self.source_id,
                detail=_failure_detail(GeeFailureKind.INVALID_CONFIGURATION),
            )
        bands = tuple(
            self.band_names.get(spec.name, spec.name) for spec in request.metadata.variables
        )
        start = as_utc(temporal.start, field="temporal_coverage.start")
        end = as_utc(temporal.end, field="temporal_coverage.end")
        return GeeExportSpec(
            dataset_id=request.dataset_id,
            ee_asset_id=asset_id,
            asset_kind=kind,
            bands=bands,
            start_date=start.date().isoformat(),
            end_date=end.date().isoformat(),
            region=(spatial.west, spatial.south, spatial.east, spatial.north),
            scale_meters=gee.scale_meters,
            destination=gee.export_destination,
            file_name=_export_file_name(request.dataset_id, start, end, bands),
            file_format=gee.file_format,
            drive_folder=gee.drive_folder,
            gcs_bucket=gee.gcs_bucket,
            reducer=gee.collection_reducer,
            max_pixels=gee.max_pixels,
        )

    # -- 发现流程 ---------------------------------------------------------- #
    def _ensure_discoverable(self) -> None:
        if self._probe_dependencies() is None:
            raise SourceUnavailableError(
                "Google Earth Engine client dependencies are not installed; "
                "discovery is unavailable",
                source_id=self.source_id,
                detail=_failure_detail(
                    GeeFailureKind.MISSING_DEPENDENCY, missing=["earthengine-api"]
                ),
            )
        if not (self._credential_source.project or "").strip():
            raise SourceUnavailableError(
                "GEE project is not configured; cannot submit an export",
                source_id=self.source_id,
                detail=_failure_detail(GeeFailureKind.MISSING_PROJECT),
            )
        if not self._credential_source.configured:
            raise SourceUnavailableError(
                "GEE credentials are not configured; cannot submit an export",
                source_id=self.source_id,
                detail=_failure_detail(
                    GeeFailureKind.MISSING_CREDENTIALS,
                    missing=list(self._credential_source.missing),
                ),
            )

    def _make_bridge(self) -> GeeClientBridge:
        """惰性构造（并缓存）桥接；线程安全。"""
        if self._bridge is not None:
            return self._bridge
        with self._lock:
            if self._bridge_instance is None:
                self._bridge_instance = EePythonBridge(
                    credentials=self._credential_source,
                    dependencies=self._probe_dependencies(),
                )
            return self._bridge_instance

    def _make_lifecycle(self) -> GeeExportLifecycle:
        return GeeExportLifecycle(
            self._make_bridge(), clock=self.clock, sleep=self._sleep
        )

    def submit_export(self, request: DatasetRequest) -> GeeSubmission:
        """翻译并提交一次 Export；返回生命周期起点。"""
        spec = self.translate_request(request)
        self._ensure_discoverable()
        return self._make_lifecycle().submit(spec)

    def poll_export(self, submission: GeeSubmission) -> GeeTaskSnapshot:
        """查询一次 Export 状态。"""
        return self._make_lifecycle().poll(submission)

    def wait_export(
        self,
        submission: GeeSubmission,
        *,
        timeout_seconds: float | None = None,
        max_polls: int = 1000,
    ) -> GeeTaskSnapshot:
        """轮询到终态或超时。"""
        return self._make_lifecycle().wait(
            submission,
            timeout_seconds=timeout_seconds,
            max_polls=max_polls,
        )

    def export_result(self, submission: GeeSubmission) -> GeeExportResult:
        """取得 Export 产物信息。"""
        return self._make_lifecycle().results(submission)

    def resolve_export(
        self,
        submission: GeeSubmission,
        *,
        timeout_seconds: float | None = None,
        max_polls: int = 1000,
    ) -> GeeExportResult:
        """等待完成并返回产物信息。"""
        return self._make_lifecycle().resolve(
            submission,
            timeout_seconds=timeout_seconds,
            max_polls=max_polls,
        )

    def _discover_assets(self, request: DatasetRequest) -> Sequence[SourceAsset]:
        spec = self.translate_request(request)
        self._ensure_discoverable()
        lifecycle = self._make_lifecycle()
        submission = lifecycle.submit(spec)
        lifecycle.wait(submission, timeout_seconds=self._request_timeout_seconds)
        result = lifecycle.results(submission)
        return (self._asset_from_result(request, spec, submission, result),)

    def _asset_from_result(
        self,
        request: DatasetRequest,
        spec: GeeExportSpec,
        submission: GeeSubmission,
        result: GeeExportResult,
    ) -> SourceAsset:
        destination_uri = require_text(
            result.destination_uris[0] if result.destination_uris else None,
            field="GEE export destination URI",
        )
        if result.size_bytes is None:
            raise SourceUnavailableError(
                "GEE export completed but the artifact size could not be determined; "
                "refusing to record an unknown size as 0",
                source_id=self.source_id,
                detail=_failure_detail(
                    GeeFailureKind.ARTIFACT_SIZE_UNKNOWN,
                    task_id=submission.remote.task_id,
                    destination_uris=list(result.destination_uris),
                ),
            )
        origin_uri = _download_uri(destination_uri)
        checksum, checksum_raw = parse_checksum_or_none(result.checksum_raw)
        metadata_extensions: dict[str, JsonValue] = {
            "gee.project": self._credential_source.project,
            "gee.asset_id": spec.ee_asset_id,
            "gee.asset_kind": spec.asset_kind,
            "gee.task_id": submission.remote.task_id,
            "gee.response_state": GeeTaskState.COMPLETED.value,
            "gee.destination": spec.destination,
            "gee.destination_uris": list(result.destination_uris),
            "gee.export_spec": spec.as_extension(),
            "gee.region_order": ["west", "south", "east", "north"],
            "gee.region_order_verified": False,
            "gee.real_call_verified": False,
        }
        if checksum is None and checksum_raw is not None:
            metadata_extensions["gee.result_checksum_raw"] = checksum_raw
            metadata_extensions["gee.result_checksum_recognized"] = False
        metadata = build_source_metadata(
            source_id=self.source_id,
            display_name=(
                self._config.display_name if self._config is not None else "Google Earth Engine"
            ),
            provider=(
                self._config.provider if self._config is not None else "Google Earth Engine"
            ),
            access_route=AccessRoute.GEE_EXPORT,
            dataset_id=spec.ee_asset_id,
            origin_uri=origin_uri,
            retrieved_at=self.clock(),
            protocol_version="v1",
            extensions=metadata_extensions,
        )
        level_slice = (
            list(request.metadata.vertical_levels.levels)
            if request.metadata.vertical_levels.kind is VerticalLevelKind.PRESSURE
            else None
        )
        return build_asset(
            source_id=self.source_id,
            dataset_id=request.dataset_id,
            access_route=AccessRoute.GEE_EXPORT,
            origin_uri=origin_uri,
            file_name=_artifact_file_name(destination_uri, spec),
            size_bytes=result.size_bytes,
            metadata=metadata,
            discovered_at=self.clock(),
            asset_id=asset_id_for(
                self.source_id, f"{spec.ee_asset_id}:{submission.remote.task_id}"
            ),
            checksum=checksum,
            content_type=result.content_type,
            time_slice=request.metadata.temporal_coverage,
            level_slice=level_slice,
        )

    # -- 测试/诊断辅助 ----------------------------------------------------- #
    @property
    def request_timeout_seconds(self) -> float:
        """Export 轮询等待上限（秒），来自配置 ``gee_export.request_timeout_seconds``。"""
        return self._request_timeout_seconds


def gee_adapter_from_config(source_id: str, config: SourceConfig) -> GEEAdapter:
    """从 :class:`SourceConfig` 构造 :class:`GEEAdapter`（供 SourceRegistry 工厂使用）。"""
    binding = next(
        (item for item in config.transports if item.route is AccessRoute.GEE_EXPORT), None
    )
    raw_timeout = (
        binding.options.get("gee_export.request_timeout_seconds") if binding is not None else None
    )
    request_timeout = (
        float(raw_timeout)
        if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool)
        else GeeExportLifecycle.default_timeout_seconds
    )
    return GEEAdapter(
        source_id=source_id,
        config=config,
        request_timeout_seconds=request_timeout,
    )
