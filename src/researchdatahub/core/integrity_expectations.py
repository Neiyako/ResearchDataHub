"""完整性检查的期望值构造：请求契约 + 资产级声明。

首次下载校验、崩溃恢复对账、事后重新验证必须使用**同一套**期望值，否则同一个文件
在不同入口会得到不同结论：恢复路径若把请求级变量集合套到单变量 NCSS 文件上，会误判
失败；若拿“文件和自己比”的 checksum 做校验，又会误报通过。

本模块放在 ``core``：它只依赖 :mod:`researchdatahub.core.models` 与
:mod:`researchdatahub.core.ports`，调度器与完整性层都可以复用而不产生反向依赖。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from researchdatahub.core.errors import RdhError
from researchdatahub.core.models import AcquisitionTask, IntegrityCheckKind, SourceAsset
from researchdatahub.core.ports import ManifestRepository

__all__ = [
    "DYNAMIC_SIZE_EXTENSION",
    "asset_native_names",
    "checks_for",
    "declared_asset_variables",
    "expected_metadata_for",
    "is_dynamic_size",
]

DYNAMIC_SIZE_EXTENSION = "transfer.dynamic_size"
"""生成型端点（NCAR NCSS 等）的扩展标记：同 URL 每次生成的大小/内容可不同。"""

_VARIABLE_DECLARATION_SUFFIXES = (".variables", ".variable_names", ".variable_coverage")
_NATIVE_NAME_KEYS = ("rda.variable", "rda.variable_native", "variable.native")


def declared_asset_variables(extensions: Mapping[str, Any]) -> tuple[str, ...]:
    """资产扩展里“本文件包含哪些变量”的显式声明（没有则返回空）。"""
    declared: list[str] = []
    for key, value in extensions.items():
        if not isinstance(key, str) or not key.endswith(_VARIABLE_DECLARATION_SUFFIXES):
            continue
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, str) and item.strip() and item.strip() not in declared:
                declared.append(item.strip())
    return tuple(declared)


def asset_native_names(extensions: Mapping[str, Any]) -> set[str]:
    """资产自带的平台原生变量名（例如 NCAR NCSS 的 ``rda.variable``）。"""
    names: set[str] = set()
    for key in _NATIVE_NAME_KEYS:
        value = extensions.get(key)
        if isinstance(value, str) and value.strip():
            names.add(value.strip())
    return names


def is_dynamic_size(asset: SourceAsset) -> bool:
    """资产是否声明为动态生成端点（大小在 HEAD/GET 之间不保证一致）。"""
    value = asset.metadata.extensions.get(DYNAMIC_SIZE_EXTENSION)
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def expected_metadata_for(
    repo: ManifestRepository, task: AcquisitionTask
) -> Mapping[str, object] | None:
    """从已登记的需求契约里取出**当前资产**的科学期望值。

    科学检查（``variable_present`` / ``time_coverage``）需要"用户请求了什么"作为对照。
    但请求级变量集合不能直接套到每个资产上：NCAR NCSS 每个任务只生成一个原生变量，
    用整个请求的变量集合去要求单变量文件必然误判（issue #11）。

    因此优先级是：

    1. 资产扩展显式声明的变量（``rda.variable_names`` / ``*.variables`` 等）→ 只校验
       当前资产承诺交付的变量；
    2. 资产没有声明时才退回请求级变量集合（行为与旧版一致）。
    """
    try:
        request = repo.get_request(task.request_id)
    except RdhError:
        return None
    metadata = request.metadata
    declared = declared_asset_variables(task.asset.metadata.extensions)
    variables = [spec.name for spec in metadata.variables]
    expected_variables = list(declared) if declared else variables
    expected: dict[str, object] = {
        "variables": expected_variables,
        "temporal_coverage": {
            "start": metadata.temporal_coverage.start.isoformat(),
            "end": metadata.temporal_coverage.end.isoformat(),
        },
    }
    aliases: dict[str, set[str]] = {}
    # 语义变量名 → 平台原生变量名（请求契约的 ``rdh.provider_native`` 槽位）。
    native = metadata.extensions.get("rdh.provider_native")
    if isinstance(native, Mapping):
        for semantic, mapping in native.items():
            if isinstance(mapping, Mapping):
                values = {str(value) for value in mapping.values() if str(value)}
                if values:
                    aliases.setdefault(str(semantic), set()).update(values)
    # 资产生成器自己知道的原生名（NCAR NCSS：``rda.variable`` 是平台参数名）。
    asset_native = asset_native_names(task.asset.metadata.extensions)
    if asset_native:
        for name in expected_variables:
            aliases.setdefault(str(name), set()).update(asset_native)
    if aliases:
        expected["native_names"] = {
            name: sorted(values) for name, values in aliases.items() if values
        }
    return expected


def checks_for(
    default_checks: Sequence[IntegrityCheckKind | str],
    repo: ManifestRepository,
    task: AcquisitionTask,
) -> tuple[str, ...]:
    """请求声明的校验链；请求未登记时退回配置默认值。

    没有期望值的检查不应被请求：首轮没有远端 checksum/大小却执行对应检查，
    只会得到“文件和自己比”的假 PASSED（见 issue #22）。动态生成端点不比较
    声明大小：同 URL 每次生成的大小可以不同（``transfer.dynamic_size``）。
    """
    try:
        request = repo.get_request(task.request_id)
    except RdhError:
        kinds = [_kind_value(kind) for kind in default_checks]
    else:
        kinds = (
            [_kind_value(kind) for kind in request.checks]
            if request.checks
            else [_kind_value(kind) for kind in default_checks]
        )
    asset = task.asset
    if asset.checksum is None:
        kinds = [kind for kind in kinds if kind != IntegrityCheckKind.CHECKSUM_MATCH.value]
    if asset.size_bytes <= 0 or is_dynamic_size(asset):
        kinds = [kind for kind in kinds if kind != IntegrityCheckKind.SIZE_MATCH.value]
    return tuple(kinds)


def _kind_value(kind: IntegrityCheckKind | str) -> str:
    return kind.value if isinstance(kind, IntegrityCheckKind) else str(kind)
