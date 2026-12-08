"""网络目标地址校验：SSRF 防护的共享内核。

传输层、远程 Worker 与 Provider 都会把外部主机名交给底层 HTTP 客户端。它们的
策略略有不同（Worker 禁止一切私网目标；本地应用允许回环/内网以便连接本机服务），
但“云元数据端点、链路本地地址、URL 内嵌凭据”在任何场景都不应被访问，因此把
地址解析与判定放在一处，避免各层各写一份而逐渐漂移。

DNS 重绑定
----------
这里对主机名做 ``getaddrinfo`` 并检查**全部** A/AAAA 地址；解析与实际连接之间仍
存在理论上的 TOCTOU 窗口。彻底消除需要把连接固定到已校验的 IP，httpx 不直接支持。
本模块拒绝的是“明显的内部目标”，不是完整的网络沙箱。
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

__all__ = [
    "NetworkTargetDenied",
    "forbidden_address",
    "is_loopback_host",
    "resolve_addresses",
    "validate_network_target",
]

_METADATA_HOSTS = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)
_METADATA_ADDRESSES = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class NetworkTargetDenied(ValueError):
    """目标地址不被出网策略允许。"""


def is_loopback_host(host: str) -> bool:
    """主机名是否明确为本机回环（``localhost`` / 环回 IP）；不做 DNS 解析。"""
    if host.lower() in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def forbidden_address(address: Address, *, allow_private: bool) -> bool:
    """该地址是否属于禁止访问的范围（元数据地址永远禁止）。"""
    if address in _METADATA_ADDRESSES:
        return True
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None and mapped in _METADATA_ADDRESSES:
        return True
    if address.is_link_local or address.is_multicast or address.is_reserved:
        return True
    if address.is_unspecified:
        return True
    if allow_private:
        return False
    return address.is_private or address.is_loopback


def resolve_addresses(host: str, port: int) -> tuple[Address, ...]:
    """解析主机名的全部地址；解析失败抛 :class:`NetworkTargetDenied`。"""
    try:
        return (ipaddress.ip_address(host),)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise NetworkTargetDenied(f"cannot resolve host {host!r}: {exc}") from exc
    addresses: list[Address] = []
    for info in infos:
        raw = info[4][0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:  # pragma: no cover - getaddrinfo 的地址应始终可解析
            raise NetworkTargetDenied(f"host {host!r} resolved to an invalid address") from None
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise NetworkTargetDenied(f"host {host!r} resolved to no addresses")
    return tuple(addresses)


def validate_network_target(
    url: str,
    *,
    allow_private: bool = False,
    require_https: bool = False,
    label: str = "URL",
) -> None:
    """校验 URL 的 scheme、userinfo 与解析后的地址。

    Raises
    ------
    NetworkTargetDenied
        scheme 非 http(s)、缺主机、带 userinfo、要求 https 却给了 http，
        或任一解析地址落在禁止范围。
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise NetworkTargetDenied(f"{label} must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise NetworkTargetDenied(f"{label} must not embed credentials")
    host = parts.hostname.rstrip(".").lower()
    if host in _METADATA_HOSTS:
        raise NetworkTargetDenied(f"{label} must not target a cloud metadata endpoint")
    try:
        port = parts.port
    except ValueError as exc:
        raise NetworkTargetDenied(f"{label} has an invalid port") from exc
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if require_https and parts.scheme != "https":
        # 明文 HTTP 会把响应体暴露给链路上的任何中间人；公网数据源均为 https。
        raise NetworkTargetDenied(f"{label} must use https")
    for address in resolve_addresses(host, port):
        if forbidden_address(address, allow_private=allow_private):
            raise NetworkTargetDenied(
                f"{label} resolves to a forbidden address {address} "
                f"(host={host!r}; private access is {'allowed' if allow_private else 'denied'})"
            )
