"""预置数据源向导：GEE / NCAR / CDS 的配置状态与轻量连通性探测。

诚实的边界
----------
* **连通性 ≠ 认证 ≠ 数据访问权限**。这里只回答"本机能不能到达该服务端点"；
  是否能下载某个数据集，仍由 ``routing`` 的能力探测与资格验证决定。
* GEE 适配器已实现（Export 任务生命周期），但本机没有凭据时状态显示为
  「未配置（缺少凭据）」，**不会**被标成"已连接"。
* 探测只发一个 GET，不带任何用户凭据，不改系统网络配置。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Final

import httpx

from researchdatahub.config.models import GeeSourceConfig, SourceConfig

__all__ = [
    "SOURCE_PRESETS",
    "SourcePreset",
    "preset_status",
    "probe_endpoint",
    "source_credentials_ready",
]


@dataclass(frozen=True)
class SourcePreset:
    """一个预置入口的静态说明（不含任何凭据）。"""

    source_id: str
    label: str
    provider: str
    auth_kind: str
    docs_url: str
    setup_steps: tuple[str, ...]
    probe_url: str | None
    implemented: bool
    note: str | None = None


SOURCE_PRESETS: Final[tuple[SourcePreset, ...]] = (
    SourcePreset(
        source_id="ncar",
        label="NCAR RDA",
        provider="NSF NCAR Research Data Archive",
        auth_kind="public-data / personal API key（受限数据集）",
        docs_url="https://rda.ucar.edu/",
        setup_steps=(
            "公开数据集无需账号，可直接访问。",
            "受限数据集需要免费注册 rda.ucar.edu 并生成个人 API key。",
            "把 key 配到 configs/sources.yaml 的 env: 引用里，重启服务。",
            "点击「测试连通性」确认本机可以到达 gdex.ucar.edu。",
        ),
        probe_url="https://gdex.ucar.edu/",
        implemented=True,
        note=(
            "实际数据与 API 走 gdex.ucar.edu；旧门户 rda.ucar.edu 仅用于账号与受限数据集授权，"
            "可能返回 503。S3 / Globus / Zarr 路线未验证，当前只启用 HTTPS。"
        ),
    ),
    SourcePreset(
        source_id="cds",
        label="Copernicus CDS",
        provider="Copernicus Climate Data Store",
        auth_kind="CDS API credentials（URL + key）",
        docs_url="https://cds.climate.copernicus.eu/",
        setup_steps=(
            "注册 CDS 账号并接受数据集许可条款。",
            "在个人页面生成 API key（形如 <uid>:<key>）。",
            "把凭据写入本机环境变量，并在 configs/sources.yaml 里以 env: 引用。",
            "重启服务后点击「测试连通性」；认证是否通过需要真实请求才能确认。",
        ),
        probe_url="https://cds.climate.copernicus.eu/api",
        implemented=True,
        note="默认不是首选路线；只在资格验证通过后作为候选。",
    ),
    SourcePreset(
        source_id="gee",
        label="Google Earth Engine",
        provider="Google Earth Engine",
        auth_kind="Service Account JSON（推荐）/ OAuth 用户授权 + GCP Project",
        docs_url="https://developers.google.com/earth-engine/guides/access",
        setup_steps=(
            "在 Google Cloud 创建项目并启用 Earth Engine API，再把该项目注册到 Earth Engine。",
            "创建 Service Account 并生成 JSON key；文件留在本机，配置里只写 env: 引用。",
            "在 sources.yaml 的 sources.gee.gee 段填写 project、asset_ids 与导出目的地。",
            "GEE 的产物是 Export 任务：提交→轮询→Drive/GCS 产物，不是直接 HTTP 文件。",
            "测试连通性只代表网络可达；认证与数据集权限需要真实请求才能确认。",
        ),
        probe_url="https://earthengine.googleapis.com/",
        implemented=True,
        note=(
            "适配器已实现 Export 生命周期；未配置 project/Service Account 时显示"
            "「未配置（缺少凭据）」。真实调用需要在报告中标 NOT_RUN。"
        ),
    ),
)

_STATUS_LABELS: Final[dict[str, str]] = {
    "NOT_CONFIGURED": "未配置",
    "NOT_IMPLEMENTED": "未实现",
    "MISSING_CREDENTIALS": "未配置（缺少凭据）",
    "CONFIGURED": "已配置（未测试）",
    "PARTIAL": "部分可用",
    "CONNECTED": "连接正常",
    "SLOW": "连接缓慢",
    "UNREACHABLE": "无法连接",
}


def source_credentials_ready(
    preset: SourcePreset, config: SourceConfig | None
) -> bool | None:
    """该预置源是否具备认证配置；``None`` 表示该源没有独立凭据概念。

    只检查**引用是否存在**（project + 认证文件/变量名），不读取凭据内容。
    """
    if preset.source_id != "gee":
        return None
    if config is None or not isinstance(config.gee, GeeSourceConfig):
        return False
    return bool(config.gee.project and config.gee.credential_reference_configured)


def preset_status(
    preset: SourcePreset,
    *,
    configured: bool,
    configured_ids: set[str],
    error: str | None,
    credentials_ready: bool | None = None,
) -> dict[str, object]:
    """把"配置存在性 + 凭据引用"翻译成用户能采取行动的状态；**不做网络调用**。"""
    if not preset.implemented:
        state = "NOT_IMPLEMENTED"
        next_action = "本轮暂不可用。可以先用 NCAR 或 CDS；GEE 接入完成后再出现配置入口。"
    elif not configured:
        state = "NOT_CONFIGURED"
        next_action = f"数据源配置未加载：{error or '缺少 configs/sources.yaml'}。补齐后重启服务。"
    elif preset.source_id not in configured_ids:
        state = "NOT_CONFIGURED"
        next_action = "该数据源不在 configs/sources.yaml 中。按文档加入后再测试。"
    elif credentials_ready is False:
        state = "MISSING_CREDENTIALS"
        next_action = (
            "已声明该数据源，但 project / Service Account 引用不完整。"
            "按文档补齐 sources.<id>.gee 后重启服务；凭据只走 env: 引用。"
        )
    else:
        state = "CONFIGURED"
        next_action = "点击「测试连通性」确认本机可达；认证与数据权限由真实请求单独验证。"

    return {
        "source_id": preset.source_id,
        "label": preset.label,
        "provider": preset.provider,
        "auth_kind": preset.auth_kind,
        "docs_url": preset.docs_url,
        "setup_steps": list(preset.setup_steps),
        "implemented": preset.implemented,
        "note": preset.note,
        "status": state,
        "status_label": _STATUS_LABELS[state],
        "next_action": next_action,
        "connectivity": None,
    }


def probe_endpoint(url: str | None, *, timeout: float = 8.0) -> dict[str, object]:
    """对端点发一次 GET；只判断可达性，不判断认证或数据权限。

    返回 ``state`` 属于 ``CONNECTED`` / ``SLOW`` / ``UNREACHABLE``；
    ``http_status`` 为 ``None`` 表示连接层就失败了（DNS/TCP/TLS）。
    """
    if not url:
        return {
            "state": "UNREACHABLE",
            "reason": "no probe endpoint",
            "latency_ms": None,
            "http_status": None,
        }
    started = time.monotonic()
    try:
        response = httpx.get(
            url,
            timeout=timeout,
            follow_redirects=True,
            headers={"user-agent": "ResearchDataHub-probe/2.0"},
        )
    except httpx.TimeoutException:
        return {
            "state": "UNREACHABLE",
            "reason": "timeout",
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "http_status": None,
        }
    except httpx.HTTPError as exc:
        return {
            "state": "UNREACHABLE",
            "reason": type(exc).__name__,
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "http_status": None,
        }
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    if response.status_code >= 500:
        # 端点活着但服务端报错（例如 NCAR 的 503）：不能显示成"已连接"。
        return {
            "state": "SERVICE_ERROR",
            "reason": f"http_{response.status_code}",
            "latency_ms": latency_ms,
            "http_status": response.status_code,
            "reachable": True,
        }
    # 401/403 说明 TCP/TLS/HTTP 都通了，只是没有凭据——对"连通性"而言是可达。
    state = "SLOW" if latency_ms > 3000 else "CONNECTED"
    return {
        "state": state,
        "reason": None,
        "latency_ms": latency_ms,
        "http_status": response.status_code,
        "reachable": True,
    }
