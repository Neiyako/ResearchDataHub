"""共享网络目标校验：元数据/链路本地永远拒绝，私网按策略放行。"""

from __future__ import annotations

import socket

import pytest

from researchdatahub.core.net import NetworkTargetDenied, validate_network_target
from researchdatahub.network.workers.egress import EgressDenied, validate_egress_url


def _resolver(address: str):
    def fake(host: str, port: int, *args: object, **kwargs: object):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    return fake


def test_hostname_resolving_to_metadata_address_is_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("researchdatahub.core.net.socket.getaddrinfo", _resolver("169.254.169.254"))
    with pytest.raises(NetworkTargetDenied, match="forbidden address"):
        validate_network_target("https://looks-public.example/data.nc", allow_private=True)


def test_hostname_resolving_to_loopback_is_denied_when_private_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("researchdatahub.core.net.socket.getaddrinfo", _resolver("127.0.0.1"))
    with pytest.raises(NetworkTargetDenied, match="forbidden address"):
        validate_network_target("https://looks-public.example/data.nc", allow_private=False)
    # 同一目标在允许私网的策略下通过（本地应用连接本机服务是合法场景）。
    validate_network_target("https://looks-public.example/data.nc", allow_private=True)


@pytest.mark.parametrize(
    "url",
    [
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://100.100.100.200/latest/meta-data/",
        "http://[fe80::1]/",
        "http://0.0.0.0/",
        "https://user:pass@example.com/x",  # pragma: allowlist secret
        "file:///etc/passwd",
        "http:///no-host",
    ],
)
def test_always_forbidden_targets(url: str) -> None:
    with pytest.raises(NetworkTargetDenied):
        validate_network_target(url, allow_private=True)


def test_worker_egress_requires_https_unless_private_allowed() -> None:
    with pytest.raises(EgressDenied, match="must use https"):
        validate_egress_url("http://127.0.0.1:9/data.nc")
    validate_egress_url("http://127.0.0.1:9/data.nc", allow_private=True)


def test_worker_egress_blocks_metadata_even_when_private_allowed() -> None:
    with pytest.raises(EgressDenied):
        validate_egress_url("http://169.254.169.254/latest/meta-data/", allow_private=True)
