"""网络测速：用真实 HTTPS 请求测量链路各阶段耗时与吞吐。

设计原则（对应指令 §5）
-----------------------
* **不用 ICMP 代表下载性能**：只测真实 HTTP 传输路径。
* **不无限下载**：``max_bytes`` 硬上限，默认 4 MiB，读到上限立即停止。
* **区分连接测试与吞吐测试**：``probe`` 模式下只读到首字节；``throughput`` 才继续读。
* **可取消**：传入 ``cancel_event``，在每次读/写前检查。
* **只记录实测**：失败就是 ``FAILED`` 并带原因，不生成"估计速度"。

实现只用标准库（socket/ssl），避免把测量结果绑定在某个 HTTP 客户端的行为上。
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlsplit

__all__ = [
    "BenchmarkCancelled",
    "BenchmarkMethod",
    "BenchmarkStatus",
    "Measurement",
    "measure_http",
]

_USER_AGENT = "ResearchDataHub-benchmark/2.0 (+https://github.com/Neiyako/ResearchDataHub)"


class BenchmarkMethod(StrEnum):
    """测速方法。``CONNECT`` 只读到首字节，``THROUGHPUT`` 读满 ``max_bytes``。"""

    CONNECT = "connect"
    THROUGHPUT = "throughput"


class BenchmarkStatus(StrEnum):
    """测量结果状态。只使用这三态。"""

    OK = "OK"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class BenchmarkCancelled(Exception):
    """用户取消测速。"""


@dataclass(frozen=True)
class Measurement:
    """一次真实测量的原始数据（时间单位毫秒，吞吐单位 bytes/s）。"""

    target: str
    method: BenchmarkMethod
    status: BenchmarkStatus
    dns_ms: float | None = None
    tcp_ms: float | None = None
    tls_ms: float | None = None
    ttfb_ms: float | None = None
    duration_ms: float | None = None
    bytes_read: int = 0
    throughput_bps: float | None = None
    status_code: int | None = None
    error: str | None = None
    measured_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def ok(self) -> bool:
        """是否成功完成测量。"""
        return self.status is BenchmarkStatus.OK


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BenchmarkCancelled


def _deadline_exceeded(started: float, timeout: float) -> bool:
    return (time.monotonic() - started) > timeout


def measure_http(
    url: str,
    *,
    method: BenchmarkMethod = BenchmarkMethod.THROUGHPUT,
    max_bytes: int = 4 * 1024 * 1024,
    timeout: float = 15.0,
    cancel_event: threading.Event | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> Measurement:
    """对 ``url`` 执行一次真实测量。

    Parameters
    ----------
    url:
        必须是 http(s) URL；不支持其它协议。
    max_bytes:
        最多读取的响应体字节数；``THROUGHPUT`` 下这是统计窗口，``CONNECT`` 下只读 1 字节。
    timeout:
        整体超时（秒），包含 DNS/TCP/TLS/首字节/读取。
    """
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return Measurement(
            target=url,
            method=method,
            status=BenchmarkStatus.FAILED,
            error="URL 或端口非法",
        )
    if parsed.scheme not in ("http", "https") or not host:
        return Measurement(
            target=url,
            method=method,
            status=BenchmarkStatus.FAILED,
            error="只支持 http/https URL",
        )
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    started = clock()
    dns_ms = tcp_ms = tls_ms = ttfb_ms = None
    sock: socket.socket | None = None
    try:
        _check_cancel(cancel_event)
        t0 = clock()
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not infos:
            raise OSError("DNS 无解析结果")
        family, socktype, proto, _canon, addr = infos[0]
        dns_ms = (clock() - t0) * 1000.0

        _check_cancel(cancel_event)
        raw = socket.socket(family, socktype, proto)
        raw.settimeout(max(0.1, timeout))
        t1 = clock()
        raw.connect(addr)
        tcp_ms = (clock() - t1) * 1000.0

        if parsed.scheme == "https":
            _check_cancel(cancel_event)
            t2 = clock()
            context = ssl.create_default_context()
            sock = context.wrap_socket(raw, server_hostname=host)
            tls_ms = (clock() - t2) * 1000.0
        else:
            sock = raw

        _check_cancel(cancel_event)
        if _deadline_exceeded(started, timeout):
            raise TimeoutError("连接阶段超时")

        host_header = host if parsed.port is None else f"{host}:{parsed.port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"User-Agent: {_USER_AGENT}\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        t3 = clock()
        sock.sendall(request)

        buffer = b""
        while b"\r\n\r\n" not in buffer:
            _check_cancel(cancel_event)
            if _deadline_exceeded(started, timeout):
                raise TimeoutError("等待响应头超时")
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("连接在响应头之前关闭")
            buffer += chunk
        ttfb_ms = (clock() - t3) * 1000.0

        header_blob, _, body = buffer.partition(b"\r\n\r\n")
        header_text = header_blob.decode("iso-8859-1", errors="replace")
        status_line = header_text.split("\r\n", 1)[0]
        parts = status_line.split()
        status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
        if status_code is not None and not 200 <= status_code < 400:
            return Measurement(
                target=url,
                method=method,
                status=BenchmarkStatus.FAILED,
                dns_ms=dns_ms,
                tcp_ms=tcp_ms,
                tls_ms=tls_ms,
                ttfb_ms=ttfb_ms,
                duration_ms=(clock() - started) * 1000.0,
                status_code=status_code,
                error=f"HTTP {status_code}",
            )

        budget = 1 if method is BenchmarkMethod.CONNECT else max_bytes
        # 读响应头时 recv(4096) 可能把响应体一并带回；统计必须按本次测量的
        # 读取窗口截断，否则 CONNECT 会报出整个首块的大小、THROUGHPUT 会越过 max_bytes。
        read_bytes = min(len(body), budget)
        read_started = clock()
        if read_bytes >= budget:
            read_started = t3
        while read_bytes < budget and not _deadline_exceeded(started, timeout):
            _check_cancel(cancel_event)
            chunk = sock.recv(min(65536, budget - read_bytes))
            if not chunk:
                break
            read_bytes += len(chunk)
        read_elapsed = max(1e-6, clock() - read_started)
        throughput = read_bytes / read_elapsed if method is BenchmarkMethod.THROUGHPUT else None

        return Measurement(
            target=url,
            method=method,
            status=BenchmarkStatus.OK,
            dns_ms=dns_ms,
            tcp_ms=tcp_ms,
            tls_ms=tls_ms,
            ttfb_ms=ttfb_ms,
            duration_ms=(clock() - started) * 1000.0,
            bytes_read=read_bytes,
            throughput_bps=throughput,
            status_code=status_code,
        )
    except BenchmarkCancelled:
        return Measurement(
            target=url, method=method, status=BenchmarkStatus.CANCELLED, error="用户取消"
        )
    except (OSError, ssl.SSLError, TimeoutError, ValueError) as exc:
        return Measurement(
            target=url,
            method=method,
            status=BenchmarkStatus.FAILED,
            dns_ms=dns_ms,
            tcp_ms=tcp_ms,
            tls_ms=tls_ms,
            ttfb_ms=ttfb_ms,
            duration_ms=(clock() - started) * 1000.0,
            error=f"{type(exc).__name__}: {exc}"[:512],
        )
    finally:
        if sock is not None:
            with contextlib.suppress(OSError):  # pragma: no cover - 关闭失败无关紧要
                sock.close()
