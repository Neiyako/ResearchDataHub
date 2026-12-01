"""采集计划签名：识别"同一科学请求"的不同计划版本。

签名只包含**要获取什么**（源、数据集、文件名、时间/层切片、变量声明），不包含
URL 查询串、计划 ID、校验规则或生成时间。这样因校验规则修正而重新规划时，旧计划
仍能被识别并标记为 ``SUPERSEDED``（issue #13），而不会在下载中心里与新计划并列。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

from researchdatahub.core.models import AcquisitionTask

__all__ = ["plan_signature"]

_VARIABLE_SUFFIXES = (".variables", ".variable_names", ".variable_coverage")


def plan_signature(tasks: Iterable[AcquisitionTask]) -> str:
    """由任务资产计算稳定的科学请求签名（``sig-`` + sha256 前 16 hex）。"""
    units: list[list[object]] = []
    for task in tasks:
        asset = task.asset
        variables: list[str] = []
        for key, value in asset.metadata.extensions.items():
            if not isinstance(key, str) or not key.endswith(_VARIABLE_SUFFIXES):
                continue
            if isinstance(value, list):
                variables.extend(
                    str(item).casefold() for item in value if isinstance(item, str) and item
                )
        time_slice = (
            None
            if asset.time_slice is None
            else [asset.time_slice.start.isoformat(), asset.time_slice.end.isoformat()]
        )
        units.append(
            [
                asset.source_id,
                asset.dataset_id,
                asset.file_name,
                time_slice,
                None if asset.level_slice is None else list(asset.level_slice),
                sorted(set(variables)),
            ]
        )
    units.sort(key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    payload = json.dumps(units, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "sig-" + hashlib.sha256(payload).hexdigest()[:16]
