"""动态生成端点的传输语义（issue #10）。

NCSS 等端点每次 GET 现场生成内容，HEAD 与 GET 的 Content-Length 可以不同。
显式 ``transfer.dynamic_size`` 后：不比较 HEAD/GET 精确大小，但仍以 GET 声明长度
校验实际落盘字节。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.unit.test_transfer.helpers import (
    fast_retry,
    make_http_adapter,
    make_http_asset,
    make_task_for,
)
from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.core.models import TransferStatus

DYNAMIC = {"transfer.head_probe": "skip", "transfer.dynamic_size": True}


def test_dynamic_endpoint_tolerates_head_get_size_difference(
    server: TransferTestServer, tmp_path: Path
) -> None:
    body = b"ncss-generated" * 100
    server.add("/dyn.nc", Resource(body=body, etag='"dyn"'))
    adapter = make_http_adapter()
    # 声明大小故意与 GET 不同：动态端点不应判成 "remote size changed"。
    asset = make_http_asset(
        server.url("/dyn.nc"),
        size_bytes=len(body) + 7,
        metadata_extensions=DYNAMIC,
    )
    result = adapter.transfer(asset, tmp_path / "dyn.nc", task=make_task_for(asset))
    assert result.status is TransferStatus.SUCCEEDED
    assert (tmp_path / "dyn.nc").read_bytes() == body
    adapter.close()


def test_dynamic_endpoint_allows_unknown_declared_size(
    server: TransferTestServer, tmp_path: Path
) -> None:
    body = b"unknown-size" * 80
    server.add("/unknown.nc", Resource(body=body))
    adapter = make_http_adapter()
    asset = make_http_asset(
        server.url("/unknown.nc"), size_bytes=0, metadata_extensions=DYNAMIC
    )
    metadata = adapter.get_remote_metadata(asset)
    assert metadata.size_bytes is None
    result = adapter.transfer(asset, tmp_path / "unknown.nc", task=make_task_for(asset))
    assert result.status is TransferStatus.SUCCEEDED
    assert (tmp_path / "unknown.nc").read_bytes() == body
    adapter.close()


def test_static_skip_still_rejects_zero_size(server: TransferTestServer) -> None:
    body = b"static"
    server.add("/static.nc", Resource(body=body))
    adapter = make_http_adapter()
    asset = make_http_asset(
        server.url("/static.nc"),
        size_bytes=0,
        metadata_extensions={"transfer.head_probe": "skip"},
    )
    with pytest.raises(Exception, match="positive declared asset size"):
        adapter.get_remote_metadata(asset)
    adapter.close()


def test_dynamic_endpoint_still_fails_on_truncated_body(
    server: TransferTestServer, tmp_path: Path
) -> None:
    body = b"truncate-me" * 500
    server.add("/truncated.nc", Resource(body=body, truncate_after=len(body) // 2))
    adapter = make_http_adapter(retry=fast_retry(max_attempts=1))
    asset = make_http_asset(
        server.url("/truncated.nc"), size_bytes=len(body), metadata_extensions=DYNAMIC
    )
    result = adapter.transfer_outcome(asset, tmp_path / "truncated.nc", task=make_task_for(asset))
    assert result.status is TransferStatus.FAILED
    assert not (tmp_path / "truncated.nc").exists()
    adapter.close()
