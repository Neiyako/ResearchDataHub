"""路由层与 HTTP/Studio 的桥接。

AI 永远拿不到"路线"的生成权：本模块从**本地配置 + 已实现适配器**发现候选路线，
把 routing 的五态结论原样映射成 ``RouteProposal``。未实现的路线保留
``NOT_IMPLEMENTED``，不会被写成"数据不存在"。
"""

from __future__ import annotations

from collections.abc import Sequence

from researchdatahub.api.context import AppContext
from researchdatahub.core.models import DatasetMetadata, DatasetRequest
from researchdatahub.core.ports import DataSourceAdapter
from researchdatahub.routing.engine import RouteIntelligence
from researchdatahub.routing.models import ProbeResult, Route
from researchdatahub.routing.probe import ConnectivityProbe
from researchdatahub.studio.conversation import RouteProvider
from researchdatahub.studio.models import RouteProposal

__all__ = [
    "LocalRouteProvider",
    "describe_sources",
    "discover_routes",
    "probe_plan_routes",
    "qualify_plan_route",
]


def _intelligence(ctx: AppContext) -> RouteIntelligence:
    adapters: dict[str, DataSourceAdapter] = {}
    if ctx.sources_config is not None:
        try:
            registry = ctx.registry()
            adapters = {
                entry.source_id: entry.adapter for entry in registry.entries if entry.enabled
            }
        except Exception:
            adapters = {}
    return RouteIntelligence(
        sources=ctx.sources_config, adapters=adapters, registry=ctx.route_registry
    )


def _to_proposal(route: Route) -> RouteProposal:
    return RouteProposal(
        route_id=route.id,
        source_id=route.source,
        dataset_id=route.dataset,
        transport=route.transport,
        adapter=route.adapter,
        qualification=route.qualification.value,
        capability_status=route.capability_summary.value,
        selected=False,
        reason="discovered locally; not selected",
    )


def discover_routes(ctx: AppContext, request: DatasetRequest) -> list[RouteProposal]:
    """按需求发现候选路线（不访问下载数据、不提交平台作业）。"""
    intelligence = _intelligence(ctx)
    plan = intelligence.plan(request)
    return [_to_proposal(route) for route in plan.candidate_routes]


def _request_for_plan(ctx: AppContext, plan_id: str) -> DatasetRequest:
    from researchdatahub.studio.bridge import to_dataset_request

    return to_dataset_request(ctx.studio.get(plan_id))


def probe_plan_routes(ctx: AppContext, plan_id: str) -> list[dict[str, object]]:
    """对计划执行能力检查与低字节量探活，返回每条路线的可读结论。

    只记录**真实可观察**的结果；默认探针不下载科研数据，因此无法证明科学能力时
    路线会保持 UNKNOWN，而不是被伪造成通过。
    """
    request = _request_for_plan(ctx, plan_id)
    intelligence = _intelligence(ctx)
    route_plan = intelligence.plan(request)
    evaluation = intelligence.evaluate(route_plan, auto_probe=True)
    by_id = {route.id: route for route in evaluation.routes}
    return [
        {
            "route_id": decision.route_id,
            "eligible": decision.eligible,
            "score": decision.score,
            "rank": decision.rank,
            "rationale": decision.rationale,
            "rejection": decision.rejection,
            "expected_seconds": decision.expected_seconds,
            "needs_probe": decision.route_id in evaluation.needs_probe,
            "route": by_id[decision.route_id].model_dump(mode="json")
            if decision.route_id in by_id
            else None,
        }
        for decision in evaluation.decisions
    ]


class _MeasuredProbe:
    """健康检查 + 真实小文件基准；基准失败时不授予资格。"""

    def __init__(
        self, inner: ConnectivityProbe, *, benchmark_url: str, max_bytes: int
    ) -> None:
        self._inner = inner
        self._url = benchmark_url
        self._max_bytes = max_bytes

    def probe(
        self, route: Route, request: DatasetRequest, adapter: DataSourceAdapter | None
    ) -> ProbeResult:
        from datetime import UTC, datetime

        from researchdatahub.benchmark.probe import BenchmarkMethod, measure_http
        from researchdatahub.routing.models import BenchmarkResult, CheckStatus, ProbeResult

        base = self._inner.probe(route, request, adapter)
        measurement = measure_http(
            self._url,
            method=BenchmarkMethod.THROUGHPUT,
            max_bytes=self._max_bytes,
            timeout=20.0,
        )
        benchmark = BenchmarkResult(
            probe_size=max(1, measurement.bytes_read),
            latency_ms=measurement.ttfb_ms or 0.0,
            transfer_time_s=max(1e-6, (measurement.duration_ms or 1.0) / 1000.0),
            throughput_bps=measurement.throughput_bps or 0.0,
            success=measurement.ok,
            timestamp=datetime.now(UTC),
        )
        status = base.status
        if measurement.ok and status is CheckStatus.PASS:
            overall = CheckStatus.PASS
        elif status is CheckStatus.NOT_IMPLEMENTED:
            overall = status
        else:
            overall = CheckStatus.FAIL
        return ProbeResult(
            route_id=base.route_id,
            status=overall,
            dns_ok=measurement.dns_ms is not None,
            endpoint_ok=measurement.ok,
            object_ok=measurement.ok,
            response_valid=measurement.ok,
            bytes_transferred=measurement.bytes_read,
            latency_ms=measurement.ttfb_ms,
            benchmark=benchmark,
            capabilities=base.capabilities,
            detail="健康探活 + 实测基准" if measurement.ok else (measurement.error or "基准失败"),
            checked_at=datetime.now(UTC),
        )


def qualify_plan_route(
    ctx: AppContext,
    plan_id: str,
    route_id: str,
    *,
    benchmark_url: str | None = None,
    max_bytes: int = 4 * 1024 * 1024,
) -> dict[str, object]:
    """对指定路线执行一次资格探活并把结果写入经验注册表。

    没有真实基准（``benchmark_url`` 为空或失败）时不会授予 ``QUALIFIED``——
    这是既有 routing 的语义，本函数如实返回原因，而不是降低门槛。
    """
    from researchdatahub.routing.probe import DefaultConnectivityProbe

    request = _request_for_plan(ctx, plan_id)
    intelligence = _intelligence(ctx)
    route_plan = intelligence.plan(request)
    prober = (
        _MeasuredProbe(DefaultConnectivityProbe(), benchmark_url=benchmark_url, max_bytes=max_bytes)
        if benchmark_url
        else None
    )
    result, route = intelligence.qualify(route_plan, route_id, prober=prober)
    return {
        "route_id": route.id,
        "qualification": route.qualification.value,
        "capability_status": route.capability_summary.value,
        "probe_success": result.is_success,
        "probe_status": result.status.value,
        "error": result.detail,
        "benchmark_present": route.benchmark is not None,
    }


class LocalRouteProvider(RouteProvider):
    """把本地 discovery 接到规划对话上。"""

    def __init__(self, ctx: AppContext) -> None:
        self._ctx = ctx

    def candidates(self, payload: object) -> Sequence[RouteProposal]:
        """根据需求草稿做本地 discovery；没有源配置时返回空。"""
        from researchdatahub.studio.assemble import RequirementPayload

        if not isinstance(payload, RequirementPayload):
            return ()
        request = DatasetRequest(
            request_id="route-discovery",
            dataset_id=payload.dataset_id,
            metadata=DatasetMetadata(
                product=payload.product or payload.dataset_id,
                product_type=payload.product_type,
                variables=list(payload.variables),
                temporal_coverage=payload.temporal,
                spatial_extent=payload.spatial,
                vertical_levels=payload.vertical,
                grid=payload.grid,
                time_definition=payload.time_definition,
                data_version=payload.dataset_version or "unknown",
            ),
        )
        return discover_routes(self._ctx, request)


def describe_sources(ctx: AppContext) -> dict[str, object]:
    """Source & Route 页面数据：每个源的实现状态与可用传输。"""
    entries: list[dict[str, object]] = []
    errors = dict(ctx.sources_errors)
    if ctx.sources_config is None:
        return {
            "ready": False,
            "error": ctx.sources_error,
            "config_errors": errors,
            "sources": entries,
        }
    for source_id, config in sorted(ctx.sources_config.sources.items()):
        entries.append(
            {
                "source_id": source_id,
                "display_name": getattr(config, "display_name", source_id),
                "adapter": getattr(config, "adapter", "unknown"),
                "enabled": bool(getattr(config, "enabled", False)),
                "implemented": bool(getattr(config, "implemented", False)),
                "config_error": errors.get(source_id),
                "transports": [
                    {
                        "route": binding.route.value,
                        "endpoint": getattr(binding, "endpoint", None),
                    }
                    for binding in getattr(config, "transports", ())
                ],
                "usable_routes": sorted(
                    item.value for item in getattr(config, "usable_routes", ())
                ),
            }
        )
    # 加载失败的源没有配置对象，也要出现在列表里，否则界面会"少一行"而不是"报一行错"。
    for source_id, reason in sorted(errors.items()):
        entries.append(
            {
                "source_id": source_id,
                "display_name": source_id,
                "adapter": "unavailable",
                "enabled": False,
                "implemented": False,
                "config_error": reason,
                "transports": [],
                "usable_routes": [],
            }
        )
    return {"ready": True, "error": None, "config_errors": errors, "sources": entries}
