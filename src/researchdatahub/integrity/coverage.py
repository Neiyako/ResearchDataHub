"""请求级变量覆盖：资产级校验通过后，确认整个请求的变量都已交付。

资产级校验只看"当前文件承诺交付什么"（例如 NCAR NCSS 单变量文件）；请求级覆盖
回答另一个问题："用户请求的每个变量，是否至少有一个已完成任务交付了它？"
两个层级不能混用（issue #11）。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from researchdatahub.core.errors import ManifestError, RdhError
from researchdatahub.core.models import AcquisitionTask, DatasetRequest
from researchdatahub.core.ports import ManifestRepository
from researchdatahub.core.state import TaskState

__all__ = ["request_variable_coverage"]

_VARIABLE_DECLARATION_SUFFIXES = (".variables", ".variable_names", ".variable_coverage")
_NATIVE_MAPPING_KEYS = ("rdh.provider_native",)
_ASSET_NATIVE_KEYS = ("rda.variable", "rda.variable_native", "variable.native")


def request_variable_coverage(
    repo: ManifestRepository, request_id: str
) -> dict[str, object]:
    """汇总一个请求的变量交付覆盖（只读，不修改任务状态）。

    Returns
    -------
    dict
        ``state`` 为 ``COMPLETE`` / ``INCOMPLETE`` / ``UNVERIFIED``：
        * ``COMPLETE``：请求变量都已由已完成任务显式声明交付；
        * ``INCOMPLETE``：至少一个请求变量没有任何已完成任务声明交付；
        * ``UNVERIFIED``：有完成任务没有声明变量，无法判断，不冒充通过。
    """
    try:
        request = repo.get_request(request_id)
    except (ManifestError, RdhError):
        return {
            "request_id": request_id,
            "state": "UNVERIFIED",
            "expected": [],
            "delivered": [],
            "missing": [],
            "reason": "request contract is not registered",
        }
    expected = [spec.name for spec in request.metadata.variables if spec.name]
    expected_folded = {name.casefold(): name for name in expected}
    aliases = _request_native_aliases(request)
    delivered: set[str] = set()
    unverified = False
    completed = 0
    for task in repo.list_tasks(request_id=request_id):
        if task.state is not TaskState.COMPLETED:
            continue
        completed += 1
        declared = _declared_variables(task)
        if not declared:
            unverified = True
            continue
        for name in declared:
            delivered.update(_match_expected(name, expected_folded, aliases))
    missing = [
        original
        for folded, original in expected_folded.items()
        if folded not in delivered
        and not any(
            alias.casefold() in delivered for alias in aliases.get(original, ())
        )
    ]
    if unverified and missing:
        state = "UNVERIFIED"
    elif missing:
        state = "INCOMPLETE"
    elif unverified:
        state = "UNVERIFIED"
    else:
        state = "COMPLETE"
    return {
        "request_id": request_id,
        "state": state,
        "expected": expected,
        "delivered": sorted(
            {expected_folded[name] for name in delivered if name in expected_folded}
        ),
        "missing": missing,
        "completed_tasks": completed,
        "unverified_tasks": unverified,
    }


def _declared_variables(task: AcquisitionTask) -> Sequence[str]:
    extensions = task.asset.metadata.extensions
    declared: list[str] = []
    for key, value in extensions.items():
        if not isinstance(key, str) or not key.endswith(_VARIABLE_DECLARATION_SUFFIXES):
            continue
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, str) and item.strip() and item.strip() not in declared:
                declared.append(item.strip())
    return declared


def _request_native_aliases(request: DatasetRequest) -> dict[str, tuple[str, ...]]:
    aliases: dict[str, list[str]] = {}
    for key in _NATIVE_MAPPING_KEYS:
        mapping = request.metadata.extensions.get(key)
        if not isinstance(mapping, Mapping):
            continue
        for semantic, platform in mapping.items():
            if not isinstance(platform, Mapping):
                continue
            values = [str(value) for value in platform.values() if str(value)]
            if values:
                aliases.setdefault(str(semantic), []).extend(values)
    return {name: tuple(values) for name, values in aliases.items()}


def _match_expected(
    declared: str,
    expected_folded: Mapping[str, str],
    aliases: Mapping[str, Sequence[str]],
) -> set[str]:
    """把一个资产声明的变量映射回请求里的语义变量名（大小写不敏感）。"""
    folded = declared.casefold()
    matched: set[str] = set()
    if folded in expected_folded:
        matched.add(folded)
    for semantic, native_names in aliases.items():
        semantic_folded = semantic.casefold()
        if semantic_folded in expected_folded and (
            folded == semantic_folded
            or any(folded == str(native).casefold() for native in native_names)
        ):
            matched.add(semantic_folded)
    return matched
