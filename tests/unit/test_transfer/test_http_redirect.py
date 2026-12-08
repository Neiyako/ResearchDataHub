"""HTTP 重定向安全：逐跳校验目标地址、阻止 https 降级、跨源剥离凭证。"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_transfer.helpers import (
    fast_retry,
    fast_transfer_config,
    make_http_adapter,
    make_http_asset,
    make_task_for,
)
from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.core.errors import PermanentTransportError as CorePermanentTransportError
from researchdatahub.core.models import TransferStatus
from researchdatahub.transfer import PermanentTransferError, TransferErrorCode

BODY = bytes(range(256)) * 400  # 102400


def test_redirect_to_metadata_endpoint_is_rejected(
    server: TransferTestServer, tmp_path: Path
) -> None:
    path = "/to-metadata"
    server.add(
        path,
        Resource(body=BODY, redirect_to="http://169.254.169.254/latest/meta-data/"),
    )
    asset = make_http_asset(server.url(path), size_bytes=len(BODY))
    adapter = make_http_adapter(retry=fast_retry(max_attempts=1))
    try:
        with pytest.raises(PermanentTransferError) as info:
            adapter.transfer(asset, tmp_path / "payload.bin", task=make_task_for(asset))
    finally:
        adapter.close()
    assert info.value.detail["error_code"] == str(TransferErrorCode.INVALID_URL)
    assert "169.254.169.254" in info.value.message


def test_redirect_to_non_http_scheme_is_rejected(
    server: TransferTestServer, tmp_path: Path
) -> None:
    path = "/to-file"
    server.add(path, Resource(body=BODY, redirect_to="file:///etc/passwd"))
    asset = make_http_asset(server.url(path), size_bytes=len(BODY))
    adapter = make_http_adapter(retry=fast_retry(max_attempts=1))
    try:
        with pytest.raises(PermanentTransferError) as info:
            adapter.transfer(asset, tmp_path / "payload.bin", task=make_task_for(asset))
    finally:
        adapter.close()
    assert info.value.detail["error_code"] == str(TransferErrorCode.INVALID_URL)


def test_too_many_redirects_is_permanent(server: TransferTestServer, tmp_path: Path) -> None:
    path = "/loop"
    server.add(path, Resource(body=BODY, redirect_to=server.url(path)))
    asset = make_http_asset(server.url(path), size_bytes=len(BODY))
    adapter = make_http_adapter(
        config=fast_transfer_config(max_redirects=1), retry=fast_retry(max_attempts=1)
    )
    try:
        with pytest.raises(PermanentTransferError) as info:
            adapter.transfer(asset, tmp_path / "payload.bin", task=make_task_for(asset))
    finally:
        adapter.close()
    assert info.value.detail["error_code"] == str(TransferErrorCode.HTTP_REDIRECT)
    assert "too many redirects" in info.value.message


def test_redirect_chain_is_followed_for_head_and_get(
    server: TransferTestServer, tmp_path: Path
) -> None:
    final = server.url("/final.bin")
    server.add("/start", Resource(body=BODY, redirect_to=final))
    server.add("/final.bin", Resource(body=BODY, etag='"v1"'))
    asset = make_http_asset(server.url("/start"), size_bytes=len(BODY))
    destination = tmp_path / "payload.bin"

    adapter = make_http_adapter()
    try:
        result = adapter.transfer(asset, destination, task=make_task_for(asset))
    finally:
        adapter.close()

    assert result.status is TransferStatus.SUCCEEDED
    assert destination.read_bytes() == BODY
    methods = [r.method for r in server.requests_for("/start")]
    assert methods.count("HEAD") == 1
    assert "GET" in methods


def test_cross_origin_redirect_drops_authorization_header(tmp_path: Path) -> None:
    destination = tmp_path / "payload.bin"
    with TransferTestServer() as origin, TransferTestServer() as target:
        target.add("/final.bin", Resource(body=BODY, etag='"v1"'))
        origin.add("/start", Resource(body=BODY, redirect_to=target.url("/final.bin")))
        asset = make_http_asset(origin.url("/start"), size_bytes=len(BODY))
        adapter = make_http_adapter(
            extra_headers={"Authorization": "Bearer unit-test-redirect-token"}
        )
        try:
            result = adapter.transfer(asset, destination, task=make_task_for(asset))
        finally:
            adapter.close()

        assert result.status is TransferStatus.SUCCEEDED
        assert destination.read_bytes() == BODY
        assert origin.requests_for("/start")
        assert all(
            r.authorization_header == "Bearer unit-test-redirect-token"
            for r in origin.requests_for("/start")
        )
        assert target.requests_for("/final.bin")
        assert all(r.authorization_header is None for r in target.requests_for("/final.bin"))


def test_same_origin_redirect_keeps_authorization_header(
    server: TransferTestServer, tmp_path: Path
) -> None:
    destination = tmp_path / "payload.bin"
    server.add("/start", Resource(body=BODY, redirect_to=server.url("/final.bin")))
    server.add("/final.bin", Resource(body=BODY, etag='"v1"'))
    asset = make_http_asset(server.url("/start"), size_bytes=len(BODY))
    adapter = make_http_adapter(extra_headers={"Authorization": "Bearer same-origin-token"})
    try:
        result = adapter.transfer(asset, destination, task=make_task_for(asset))
    finally:
        adapter.close()
    assert result.status is TransferStatus.SUCCEEDED
    assert all(
        r.authorization_header == "Bearer same-origin-token"
        for r in server.requests_for("/final.bin")
    )


def test_https_downgrade_is_rejected() -> None:
    adapter = make_http_adapter()
    try:
        # 直接调用内部守卫：公开 transfer() 会把它包装成 transfer 层的异常。
        with pytest.raises(CorePermanentTransportError) as info:
            adapter._guard_target(
                "http://127.0.0.1:9/plain", original_scheme="https", redirect=True
            )
    finally:
        adapter.close()
    assert info.value.detail["error_code"] == str(TransferErrorCode.INVALID_URL)
    assert "https" in info.value.message


def test_private_target_blocked_when_configured(server: TransferTestServer, tmp_path: Path) -> None:
    asset = make_http_asset(server.url("/anything"), size_bytes=len(BODY))
    adapter = make_http_adapter(
        config=fast_transfer_config(block_private_networks=True),
        retry=fast_retry(max_attempts=1),
    )
    try:
        with pytest.raises(PermanentTransferError) as info:
            adapter.transfer(asset, tmp_path / "payload.bin", task=make_task_for(asset))
    finally:
        adapter.close()
    assert info.value.detail["error_code"] == str(TransferErrorCode.INVALID_URL)
    assert server.requests_for("/anything") == []
