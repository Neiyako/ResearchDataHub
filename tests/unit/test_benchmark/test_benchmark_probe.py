"""真实 HTTP 测速：阶段耗时、字节上限、取消与失败分类。"""

from __future__ import annotations

import threading

from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.benchmark.probe import (
    BenchmarkMethod,
    BenchmarkStatus,
    measure_http,
)


def test_throughput_measurement_reports_phases() -> None:
    server = TransferTestServer()
    body = b"benchmark-body-" * 4096
    server.add("/small.bin", Resource(body=body))
    try:
        result = measure_http(
            server.url("/small.bin"),
            method=BenchmarkMethod.THROUGHPUT,
            max_bytes=len(body),
            timeout=10,
        )
    finally:
        server.close()

    assert result.status is BenchmarkStatus.OK
    assert result.status_code == 200
    assert result.dns_ms is not None
    assert result.dns_ms >= 0
    assert result.tcp_ms is not None
    assert result.tcp_ms >= 0
    assert result.ttfb_ms is not None
    assert result.ttfb_ms >= 0
    assert result.bytes_read == len(body)
    assert result.throughput_bps is not None
    assert result.throughput_bps > 0


def test_connect_method_reads_single_byte() -> None:
    server = TransferTestServer()
    server.add("/small.bin", Resource(body=b"x" * 65536))
    try:
        result = measure_http(
            server.url("/small.bin"), method=BenchmarkMethod.CONNECT, timeout=10
        )
    finally:
        server.close()
    assert result.status is BenchmarkStatus.OK
    assert result.bytes_read <= 1
    assert result.throughput_bps is None


def test_max_bytes_is_hard_limit() -> None:
    server = TransferTestServer()
    server.add("/big.bin", Resource(body=b"y" * 200_000))
    try:
        result = measure_http(
            server.url("/big.bin"),
            method=BenchmarkMethod.THROUGHPUT,
            max_bytes=4096,
            timeout=10,
        )
    finally:
        server.close()
    assert result.status is BenchmarkStatus.OK
    assert result.bytes_read <= 4096


def test_http_error_is_reported_not_raised() -> None:
    server = TransferTestServer()
    try:
        result = measure_http(server.url("/missing.bin"), timeout=5)
    finally:
        server.close()
    assert result.status is BenchmarkStatus.FAILED
    assert result.status_code == 404
    assert result.error is not None


def test_cancelled_before_start() -> None:
    event = threading.Event()
    event.set()
    result = measure_http("http://127.0.0.1:9/never", cancel_event=event, timeout=1)
    assert result.status is BenchmarkStatus.CANCELLED


def test_invalid_port_is_reported_not_raised() -> None:
    result = measure_http("http://example.org:99999/file", timeout=1)
    assert result.status is BenchmarkStatus.FAILED
    assert result.error is not None


def test_invalid_scheme_is_rejected() -> None:
    result = measure_http("ftp://example.org/file", timeout=1)
    assert result.status is BenchmarkStatus.FAILED
    assert "http" in (result.error or "")
