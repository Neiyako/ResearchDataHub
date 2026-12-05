"""Storage Planning：在任务执行前确定目录树、文件命名与每个请求的目标位置。

与既有 ``storage.LocalStorageBackend`` 的关系
--------------------------------------------
``LocalStorageBackend`` 负责**物理写入**（staging → raw 原子提交、隔离、回收）；
本模块负责**逻辑规划**（这条需求会长成什么目录树、每个请求落在哪个文件）。
两者的连接点是 :class:`StorageTarget.relative_dir`：确认后的目标目录会作为
``delivery`` 的目标目录被复用，而不是让下载器在运行时即兴决定路径。

安全约束
--------
* 目录模板只允许白名单占位符；渲染结果必须落在存储根内。
* 目标路径不得重复；不得包含 ``..``、绝对路径或反斜杠。
* 空间不足属于 **ERROR**，在确认前就必须暴露，而不是下载到一半才发现。
"""

from __future__ import annotations

import string
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import (
    Identifier,
    SpatialExtent,
    TemporalExtent,
    VariableSpec,
    VerticalLevelKind,
)
from researchdatahub.studio.models import (
    RequestSplit,
    StoragePlan,
    StorageTarget,
)

__all__ = [
    "DEFAULT_DATASET_DIR_TEMPLATE",
    "DEFAULT_FILE_NAME_TEMPLATE",
    "StoragePlanningError",
    "TargetSpec",
    "build_storage_plan",
    "estimate_bytes",
    "render_template",
]

DEFAULT_DATASET_DIR_TEMPLATE: Final[str] = "{dataset}/{variable}/{year}"
DEFAULT_FILE_NAME_TEMPLATE: Final[str] = "{dataset}_{variable}_{year}{month:02d}.nc"
_GRANULARITY_FILE_TEMPLATES: Final[Mapping[str, str]] = {
    "variable": "{dataset}_{variable}.nc",
    "variable-year": "{dataset}_{variable}_{year}.nc",
    "variable-month": "{dataset}_{variable}_{year}{month:02d}.nc",
}
"""默认文件名随粒度变化，避免"按年切分却出现 201001"这种自相矛盾的名字。"""

_ALLOWED_FIELDS: Final[frozenset[str]] = frozenset(
    {"dataset", "variable", "year", "month", "day", "level_kind"}
)
"""模板允许的占位符；新增字段必须同时添加到 :func:`_context_for` 并补测试。"""

_BYTES_PER_VALUE: Final[int] = 4
"""按 float32 估算单个数据值；这是量级估算，不写进任何科学结论。"""

_STEPS_PER_DAY: Final[Mapping[str, float]] = {
    "hour": 24.0,
    "day": 1.0,
    "month": 1.0 / 30.44,
}


class StoragePlanningError(RdhError):
    """存储规划无法产生合法目标（模板非法、路径冲突、容量不足）。"""


class TargetSpec:
    """一个待规划的请求维度组合（不可变值对象）。"""

    __slots__ = ("expected_bytes", "month", "variable", "year")

    def __init__(self, *, variable: str, year: int, month: int | None, expected_bytes: int) -> None:
        if expected_bytes < 0:
            raise StoragePlanningError("expected_bytes must be >= 0")
        self.variable = variable
        self.year = year
        self.month = month
        self.expected_bytes = expected_bytes

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        """调试表示。"""
        return (
            f"TargetSpec(variable={self.variable!r}, year={self.year}, "
            f"month={self.month!r}, expected_bytes={self.expected_bytes})"
        )


def _template_fields(template: str, *, field: str) -> set[str]:
    """解析模板占位符名，拒绝位置参数与未知字段。"""
    names: set[str] = set()
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise StoragePlanningError(
            f"{field} is not a valid format template: {exc}", detail={"template": template}
        ) from exc
    for _literal, placeholder, format_spec, _conversion in parsed:
        if placeholder is None:
            continue
        if placeholder == "":
            raise StoragePlanningError(
                f"{field} must use named placeholders", detail={"template": template}
            )
        base = placeholder.split(".", 1)[0].split("[", 1)[0]
        if base not in _ALLOWED_FIELDS:
            raise StoragePlanningError(
                f"{field} uses unknown placeholder {base!r}",
                detail={"allowed": sorted(_ALLOWED_FIELDS), "template": template},
            )
        if format_spec and base != "month":
            raise StoragePlanningError(
                f"{field} only supports a format spec on month (got {base!r})",
                detail={"template": template},
            )
        names.add(base)
    if not names:
        raise StoragePlanningError(f"{field} must contain at least one placeholder")
    return names


def _context_for(
    *, dataset_id: str, spec: TargetSpec, level_kind: VerticalLevelKind
) -> dict[str, object]:
    return {
        "dataset": dataset_id,
        "variable": spec.variable,
        "year": spec.year,
        "month": spec.month if spec.month is not None else 1,
        "day": 1,
        "level_kind": level_kind.value,
    }


def render_template(
    template: str,
    *,
    dataset_id: str,
    spec: TargetSpec,
    level_kind: VerticalLevelKind = VerticalLevelKind.NONE,
    field: str = "template",
) -> str:
    """渲染模板并返回相对路径片段（不做路径逃逸检查，交给 :class:`StorageTarget`）。"""
    _template_fields(template, field=field)
    context = _context_for(dataset_id=dataset_id, spec=spec, level_kind=level_kind)
    try:
        return template.format(**context)
    except (KeyError, ValueError, IndexError) as exc:
        raise StoragePlanningError(
            f"{field} failed to render: {exc}", detail={"template": template}
        ) from exc


def _months_in(extent: TemporalExtent) -> list[tuple[int, int]]:
    """把时间区间切成 ``(year, month)`` 序列（闭开区间）。"""
    cursor = extent.start.astimezone(UTC)
    end = extent.end.astimezone(UTC)
    months: list[tuple[int, int]] = []
    while cursor < end:
        months.append((cursor.year, cursor.month))
        if cursor.month == 12:
            cursor = cursor.replace(year=cursor.year + 1, month=1, day=1)
        else:
            cursor = cursor.replace(month=cursor.month + 1, day=1)
    return months


def _years_in(extent: TemporalExtent) -> list[int]:
    """时间区间覆盖的年份（闭开区间）。"""
    first = extent.start.astimezone(UTC).year
    end = extent.end.astimezone(UTC)
    last = end.year
    if (end.month, end.day, end.hour, end.minute, end.second, end.microsecond) == (
        1,
        1,
        0,
        0,
        0,
        0,
    ):
        last -= 1
    if last < first:
        return [first]
    return list(range(first, last + 1))


def estimate_bytes(
    *,
    variables: Sequence[VariableSpec],
    temporal: TemporalExtent,
    spatial: SpatialExtent,
    vertical_levels: int,
    grid_degrees: float | None,
    time_definition: str = "hour",
) -> int:
    """透明的量级估算：时间点数 × 网格点数 × 层数 × 变量数 × 4 bytes。

    Parameters
    ----------
    time_definition:
        ``hour`` / ``day`` / ``month``；未知值按 ``day`` 处理并在调用方记录 WARNING。
    """
    steps_per_day = _STEPS_PER_DAY.get(time_definition.lower(), 1.0)
    days = max(1.0, temporal.duration_days())
    resolution = grid_degrees or spatial.grid_degrees
    if resolution and resolution > 0:
        lon_cells = max(1.0, (spatial.east - spatial.west) / resolution)
        lat_cells = max(1.0, (spatial.north - spatial.south) / resolution)
    else:
        lon_cells, lat_cells = 1.0, 1.0
    levels = max(1, vertical_levels)
    return max(
        1,
        int(
            days
            * steps_per_day
            * lon_cells
            * lat_cells
            * levels
            * max(1, len(variables))
            * _BYTES_PER_VALUE
        ),
    )


def _split_specs(
    *,
    variables: Sequence[VariableSpec],
    temporal: TemporalExtent,
    spatial: SpatialExtent,
    vertical_levels: int,
    grid_degrees: float | None,
    granularity: str,
    time_definition: str,
) -> list[TargetSpec]:
    total = estimate_bytes(
        variables=variables,
        temporal=temporal,
        spatial=spatial,
        vertical_levels=vertical_levels,
        grid_degrees=grid_degrees,
        time_definition=time_definition,
    )
    if not variables:
        raise StoragePlanningError("plan must declare at least one variable")

    if granularity == "variable":
        per = total // len(variables)
        return [
            TargetSpec(
                variable=variable.name,
                year=temporal.start.year,
                month=None,
                expected_bytes=per,
            )
            for variable in variables
        ]

    if granularity == "variable-year":
        years = _years_in(temporal)
        share = max(1, total // max(1, len(years) * len(variables)))
        specs: list[TargetSpec] = []
        for variable in variables:
            for year in years:
                specs.append(
                    TargetSpec(variable=variable.name, year=year, month=None, expected_bytes=share)
                )
        return specs

    if granularity == "variable-month":
        months = _months_in(temporal)
        share = max(1, total // max(1, len(months) * len(variables)))
        specs = []
        for variable in variables:
            for year, month in months:
                specs.append(
                    TargetSpec(
                        variable=variable.name,
                        year=year,
                        month=month,
                        expected_bytes=share,
                    )
                )
        return specs

    raise StoragePlanningError(
        f"unknown split granularity {granularity!r}",
        detail={"allowed": ["variable", "variable-year", "variable-month"]},
    )


def _check_root(root: str) -> Path:
    path = Path(root).expanduser()
    if not path.is_absolute():
        raise StoragePlanningError(
            "storage root must be an absolute path (or start with '~')",
            detail={"root": root},
        )
    return path


def build_storage_plan(
    *,
    dataset_id: Identifier,
    variables: Sequence[VariableSpec],
    temporal: TemporalExtent,
    spatial: SpatialExtent,
    vertical_levels: int,
    grid_degrees: float | None,
    root: str,
    dataset_dir_template: str = DEFAULT_DATASET_DIR_TEMPLATE,
    file_name_template: str | None = None,
    granularity: str = "variable-year",
    time_definition: str = "hour",
    floor_bytes: int = 0,
    level_kind: VerticalLevelKind = VerticalLevelKind.NONE,
) -> StoragePlan:
    """生成计划的存储目标列表与规模估算。

    Raises
    ------
    StoragePlanningError
        模板非法、根目录非绝对路径、目标路径重复。
    """
    resolved_root = _check_root(root)
    if floor_bytes < 0:
        raise StoragePlanningError("floor_bytes must be >= 0")
    if file_name_template is None:
        file_name_template = _GRANULARITY_FILE_TEMPLATES.get(
            granularity, DEFAULT_FILE_NAME_TEMPLATE
        )
    _template_fields(dataset_dir_template, field="dataset_dir_template")
    _template_fields(file_name_template, field="file_name_template")

    specs = _split_specs(
        variables=variables,
        temporal=temporal,
        spatial=spatial,
        vertical_levels=vertical_levels,
        grid_degrees=grid_degrees,
        granularity=granularity,
        time_definition=time_definition,
    )

    targets: list[StorageTarget] = []
    for index, spec in enumerate(specs):
        relative_dir = (
            render_template(
                dataset_dir_template,
                dataset_id=dataset_id,
                spec=spec,
                level_kind=level_kind,
                field="dataset_dir_template",
            )
            .replace("\\", "/")
            .strip("/")
        )
        file_name = render_template(
            file_name_template,
            dataset_id=dataset_id,
            spec=spec,
            level_kind=level_kind,
            field="file_name_template",
        )
        request_key = f"{spec.variable}:{spec.year}:{spec.month or 0}"
        targets.append(
            StorageTarget(
                target_id=f"t{index:05d}",
                request_key=request_key,
                relative_dir=relative_dir,
                file_name=file_name,
                expected_bytes=spec.expected_bytes,
            )
        )

    total = sum(target.expected_bytes for target in targets)
    return StoragePlan(
        root=str(resolved_root),
        dataset_dir_template=dataset_dir_template,
        file_name_template=file_name_template,
        targets=targets,
        estimated_bytes=total,
        free_space_floor_bytes=floor_bytes,
    )


def split_summary(plan: StoragePlan, *, granularity: str) -> RequestSplit:
    """由存储规划反推请求拆分摘要（两者必须一致）。"""
    return RequestSplit(
        granularity=granularity,
        request_count=len(plan.targets),
        file_count=len(plan.targets),
        estimated_bytes=plan.estimated_bytes,
    )


def now_utc() -> datetime:
    """当前 UTC 时间（集中一处便于测试注入）。"""
    return datetime.now(UTC)
