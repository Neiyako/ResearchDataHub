"""把本地路由经验注册表适配成校验器所需的证据查询函数。

类型上只依赖鸭子协议（``get(route_id) -> object``），避免 studio 反向依赖 routing；
真实实现由 ``api/routing_service.py`` 注入 ``RouteExperienceRegistry``。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from researchdatahub.studio.validator import CapabilityLookup

__all__ = ["EvidenceRegistry", "registry_capability_lookup"]


class EvidenceRegistry(Protocol):
    """只读经验注册表：按 route id 取记录。"""

    def get(self, route_id: str) -> Any:
        """返回一条路线经验（含 ``route``），不存在时返回 ``None``。"""
        ...


def registry_capability_lookup(
    registry: EvidenceRegistry,
) -> CapabilityLookup:
    """构造 ``route_id -> 证据`` 查询函数。

    返回的映射字段与 :mod:`researchdatahub.studio.validator` 约定一致：
    ``qualification`` / ``capability_status`` / ``source_id``。没有记录时返回空映射，
    校验器会把它判为"没有本地证据"（确认阶段 = ERROR）。
    """

    def lookup(route_id: str) -> Mapping[str, object]:
        experience = registry.get(route_id)
        if experience is None:
            return {}
        route = getattr(experience, "route", None)
        if route is None:
            return {}
        qualification = getattr(route, "qualification", None)
        capability = getattr(route, "capability_summary", None)
        return {
            "qualification": getattr(qualification, "value", qualification),
            "capability_status": getattr(capability, "value", capability),
            "source_id": getattr(route, "source", None),
            "dataset_id": getattr(route, "dataset", None),
            "transport": getattr(route, "transport", None),
            "adapter": getattr(route, "adapter", None),
        }

    return lookup
