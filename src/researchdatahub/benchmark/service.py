"""测速编排：多次采样、并发吞吐、稳定性与错误率，并写入历史记录。"""

from __future__ import annotations

import statistics
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from researchdatahub.benchmark.probe import (
    BenchmarkMethod,
    BenchmarkStatus,
    Measurement,
    measure_http,
)
from researchdatahub.studio.store import BenchmarkRecord, StudioStore

__all__ = ["BenchmarkRequest", "BenchmarkService", "BenchmarkSummary"]


@dataclass(frozen=True)
class BenchmarkRequest:
    """一次测速任务的参数。``samples`` 是串行采样次数，``concurrency`` 是并发吞吐测试数。"""

    target: str
    method: BenchmarkMethod = BenchmarkMethod.THROUGHPUT
    max_bytes: int = 4 * 1024 * 1024
    timeout: float = 15.0
    samples: int = 3
    concurrency: int = 1
    route_id: str | None = None
    source_id: str | None = None

    def validate(self) -> None:
        """参数边界检查；非法直接抛 ``ValueError``（API 层转 422）。"""
        if self.samples < 1 or self.samples > 10:
            raise ValueError("samples must be within 1..10")
        if self.concurrency < 1 or self.concurrency > 8:
            raise ValueError("concurrency must be within 1..8")
        if self.max_bytes < 1 or self.max_bytes > 64 * 1024 * 1024:
            raise ValueError("max_bytes must be within 1..67108864")
        if self.timeout <= 0 or self.timeout > 300:
            raise ValueError("timeout must be within (0, 300]")


@dataclass(frozen=True)
class BenchmarkSummary:
    """一次测速任务的聚合结果。所有字段都来自真实测量。"""

    target: str
    method: BenchmarkMethod
    measurements: tuple[Measurement, ...] = field(default_factory=tuple)
    ok_count: int = 0
    failed_count: int = 0
    cancelled: bool = False
    avg_throughput_bps: float | None = None
    peak_throughput_bps: float | None = None
    avg_ttfb_ms: float | None = None
    avg_dns_ms: float | None = None
    avg_tcp_ms: float | None = None
    avg_tls_ms: float | None = None
    error_rate: float | None = None
    stability: float | None = None
    concurrent_throughput_bps: float | None = None

    @property
    def status(self) -> BenchmarkStatus:
        """整体状态：全部取消→CANCELLED，有成功→OK，否则 FAILED。"""
        if self.cancelled:
            return BenchmarkStatus.CANCELLED
        return BenchmarkStatus.OK if self.ok_count > 0 else BenchmarkStatus.FAILED

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图（前端直接渲染）。"""
        return {
            "target": self.target,
            "method": self.method.value,
            "status": self.status.value,
            "ok_count": self.ok_count,
            "failed_count": self.failed_count,
            "error_rate": self.error_rate,
            "avg_throughput_bps": self.avg_throughput_bps,
            "peak_throughput_bps": self.peak_throughput_bps,
            "avg_ttfb_ms": self.avg_ttfb_ms,
            "avg_dns_ms": self.avg_dns_ms,
            "avg_tcp_ms": self.avg_tcp_ms,
            "avg_tls_ms": self.avg_tls_ms,
            "stability": self.stability,
            "concurrent_throughput_bps": self.concurrent_throughput_bps,
            "samples": [measurement_to_dict(item) for item in self.measurements],
        }


def measurement_to_dict(measurement: Measurement) -> dict[str, object]:
    """单次测量的 JSON 视图。"""
    return {
        "target": measurement.target,
        "method": measurement.method.value,
        "status": measurement.status.value,
        "dns_ms": _round(measurement.dns_ms),
        "tcp_ms": _round(measurement.tcp_ms),
        "tls_ms": _round(measurement.tls_ms),
        "ttfb_ms": _round(measurement.ttfb_ms),
        "duration_ms": _round(measurement.duration_ms),
        "bytes_read": measurement.bytes_read,
        "throughput_bps": _round(measurement.throughput_bps),
        "status_code": measurement.status_code,
        "error": measurement.error,
        "measured_at": measurement.measured_at.isoformat(),
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def _mean(values: Sequence[float]) -> float | None:
    return float(statistics.fmean(values)) if values else None


class BenchmarkService:
    """执行测速并持久化。

    Parameters
    ----------
    store:
        历史记录存储。
    measurer:
        单次测量实现；测试注入假函数（不联网）。
    """

    def __init__(
        self,
        store: StudioStore,
        *,
        measurer: Callable[..., Measurement] = measure_http,
    ) -> None:
        self._store = store
        self._measurer = measurer

    def run(
        self, request: BenchmarkRequest, *, cancel_event: threading.Event | None = None
    ) -> BenchmarkSummary:
        """串行采样 + 可选并发吞吐测试，逐条写入历史。"""
        request.validate()
        measurements: list[Measurement] = []
        for _ in range(request.samples):
            if cancel_event is not None and cancel_event.is_set():
                break
            measurement = self._measurer(
                request.target,
                method=request.method,
                max_bytes=request.max_bytes,
                timeout=request.timeout,
                cancel_event=cancel_event,
            )
            measurements.append(measurement)
            self._persist(measurement, request)

        concurrent: list[Measurement] = []
        if request.concurrency > 1 and request.method is BenchmarkMethod.THROUGHPUT:
            with ThreadPoolExecutor(max_workers=request.concurrency) as pool:
                futures = [
                    pool.submit(
                        self._measurer,
                        request.target,
                        method=request.method,
                        max_bytes=request.max_bytes,
                        timeout=request.timeout,
                        cancel_event=cancel_event,
                    )
                    for _ in range(request.concurrency)
                ]
                for future in futures:
                    measurement = future.result()
                    concurrent.append(measurement)
                    self._persist(measurement, request)

        ok = [item for item in measurements if item.ok]
        failed = [item for item in measurements if item.status is BenchmarkStatus.FAILED]
        cancelled = any(item.status is BenchmarkStatus.CANCELLED for item in measurements)
        throughputs = [
            item.throughput_bps for item in ok if item.throughput_bps is not None
        ]
        concurrent_total = sum(
            item.throughput_bps or 0.0 for item in concurrent if item.ok
        ) or None
        stability: float | None = None
        if len(throughputs) >= 2:
            mean = statistics.fmean(throughputs)
            if mean > 0:
                stability = max(0.0, 1.0 - statistics.pstdev(throughputs) / mean)
        total = len(measurements)
        return BenchmarkSummary(
            target=request.target,
            method=request.method,
            measurements=tuple(measurements),
            ok_count=len(ok),
            failed_count=len(failed),
            cancelled=cancelled,
            avg_throughput_bps=_mean(throughputs),
            peak_throughput_bps=max(throughputs) if throughputs else None,
            avg_ttfb_ms=_mean([item.ttfb_ms for item in ok if item.ttfb_ms is not None]),
            avg_dns_ms=_mean([item.dns_ms for item in ok if item.dns_ms is not None]),
            avg_tcp_ms=_mean([item.tcp_ms for item in ok if item.tcp_ms is not None]),
            avg_tls_ms=_mean([item.tls_ms for item in ok if item.tls_ms is not None]),
            error_rate=(len(failed) / total) if total else None,
            stability=stability,
            concurrent_throughput_bps=concurrent_total,
        )

    def _persist(self, measurement: Measurement, request: BenchmarkRequest) -> None:
        self._store.save_benchmark(
            BenchmarkRecord(
                record_id=0,
                target=measurement.target,
                method=measurement.method.value,
                status=measurement.status.value,
                route_id=request.route_id,
                source_id=request.source_id,
                dns_ms=measurement.dns_ms,
                tcp_ms=measurement.tcp_ms,
                tls_ms=measurement.tls_ms,
                ttfb_ms=measurement.ttfb_ms,
                duration_ms=measurement.duration_ms,
                bytes_read=measurement.bytes_read,
                throughput_bps=measurement.throughput_bps,
                error=measurement.error,
                created_at=measurement.measured_at,
            )
        )

    def history(self, *, limit: int = 100) -> list[BenchmarkRecord]:
        """历史测速记录（最新在前）。"""
        return self._store.list_benchmarks(limit=limit)
