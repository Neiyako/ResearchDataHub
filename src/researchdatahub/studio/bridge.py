"""DownloadPlan → DatasetRequest 的桥接。

职责边界
--------
* 只做**结构转换**与**显式字段映射**；不做能力判断（那是 validator 的事）。
* 转换结果携带 ``rdh.plan_id`` / ``rdh.plan_version`` 等命名空间扩展，使执行记录可以
  回溯到是哪一版计划产生的。
* 不把 AI 的自由文本塞进科学字段：``product`` / ``product_type`` / ``time_definition``
  缺失时用显式默认值并在计划里登记断言，而不是猜。
"""

from __future__ import annotations

from datetime import UTC, datetime

from researchdatahub.core.models import (
    DatasetMetadata,
    DatasetRequest,
    JsonValue,
)
from researchdatahub.studio.models import DownloadPlan

__all__ = ["extension_payload", "to_dataset_request"]


def extension_payload(plan: DownloadPlan) -> dict[str, JsonValue]:
    """转换时附带的命名空间扩展，供执行/审计链路回溯。"""
    targets: list[JsonValue] = [
        {
            "target_id": target.target_id,
            "request_key": target.request_key,
            "relative_dir": target.relative_dir,
            "file_name": target.file_name,
            "expected_bytes": target.expected_bytes,
        }
        for target in plan.storage.targets
    ]
    return {
        "rdh.plan_id": plan.plan_id,
        "rdh.plan_version": plan.version,
        "rdh.route_policy": plan.policy.value,
        "rdh.storage_root": plan.storage.root,
        "rdh.storage_targets": targets,
        "rdh.generated_at": plan.ai_trace.generated_at.isoformat(),
    }


def to_dataset_request(
    plan: DownloadPlan,
    *,
    request_id: str | None = None,
    requested_at: datetime | None = None,
) -> DatasetRequest:
    """把已确认的计划转成既有执行层的 ``DatasetRequest``。

    Parameters
    ----------
    request_id:
        缺省为 ``<plan_id>-v<version>``；调用方可注入以复用同一需求。
    requested_at:
        仅用于审计扩展；不参与科学身份判定。

    Raises
    ------
    ValueError
        计划没有选中路线（未确认的计划不允许进入执行层）。
    """
    selected = plan.selected_route
    if selected is None:
        raise ValueError(
            f"plan {plan.plan_id!r} has no selected route; confirm it before execution"
        )
    metadata = DatasetMetadata(
        product=plan.product or plan.dataset_id,
        product_type=plan.product_type,
        variables=list(plan.variables),
        temporal_coverage=plan.temporal,
        spatial_extent=plan.spatial,
        vertical_levels=plan.vertical,
        grid=plan.grid,
        time_definition=plan.time_definition,
        data_version=plan.dataset_version or "unknown",
        post_processing=[],
        regridded=plan.grid.regridded,
        units_normalized=False,
        extensions={"rdh.plan_id": plan.plan_id, "rdh.plan_version": plan.version},
    )
    extensions = extension_payload(plan)
    if requested_at is not None:
        extensions["rdh.requested_at"] = requested_at.astimezone(UTC).isoformat()
    return DatasetRequest(
        request_id=request_id or f"{plan.plan_id}-v{plan.version}",
        dataset_id=plan.dataset_id,
        metadata=metadata,
        preferred_sources=[selected.source_id],
        max_sources=1,
        checks=list(plan.checks),
        preserve_original=True,
        priority=plan.execution.priority,
        extensions=extensions,
    )
