"""真实网络测速：DNS / TCP / TLS / TTFB / 吞吐 / 稳定性 / 并发吞吐。

与 ``routing.probe`` 的区别：后者服务"路线资格判断"（低字节量探活），
本包服务"用户主动测速"（可多次采样、可并发、结果持久化、可在 UI 查看）。
两者都禁止用 ICMP 或推测数字冒充传输性能。
"""

from __future__ import annotations

from researchdatahub.benchmark.probe import (
    BenchmarkCancelled,
    BenchmarkMethod,
    BenchmarkStatus,
    Measurement,
    measure_http,
)
from researchdatahub.benchmark.service import (
    BenchmarkRequest,
    BenchmarkService,
    BenchmarkSummary,
)

__all__ = [
    "BenchmarkCancelled",
    "BenchmarkMethod",
    "BenchmarkRequest",
    "BenchmarkService",
    "BenchmarkStatus",
    "BenchmarkSummary",
    "Measurement",
    "measure_http",
]
