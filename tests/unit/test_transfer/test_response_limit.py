"""响应体大小上限：已知声明大小优先，未知大小仍受配置上限保护。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.unit.test_transfer.helpers import (
    fast_transfer_config,
    make_http_adapter,
    make_http_asset,
    make_task_for,
)
from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.core.models import TransferStatus
from researchdatahub.transfer import TransferErrorCode
from researchdatahub.transfer.base import RemoteStream, _Abort, _AttemptState

BODY = bytes(range(256)) * 800  # 204800


def test_declared_large_size_ignores_unknown_size_default_cap(
    server: TransferTestServer, tmp_path: Path
) -> None:
    path = "/large.bin"
    server.add(path, Resource(body=BODY, etag='"v1"'))
    asset = make_http_asset(server.url(path), size_bytes=len(BODY), etag='"v1"')
    destination = tmp_path / "payload.bin"
    adapter = make_http_adapter(config=fast_transfer_config(max_response_bytes=1024))
    try:
        result = adapter.transfer(asset, destination, task=make_task_for(asset))
    finally:
        adapter.close()
    assert result.status is TransferStatus.SUCCEEDED
    assert destination.read_bytes() == BODY


def test_unknown_size_response_is_capped(tmp_path: Path) -> None:
    part = tmp_path / "payload.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    adapter = make_http_adapter(config=fast_transfer_config(max_response_bytes=1024))
    state = _AttemptState(
        attempt=1,
        started_at=datetime(2026, 12, 8, tzinfo=UTC),
        started_monotonic=0.0,
    )
    stream = RemoteStream(
        chunks=iter([b"x" * 2048]),
        start_offset=0,
        expected_total_size=None,
        resumed=False,
    )
    try:
        with pytest.raises(_Abort) as info:
            adapter._stream_to_part(
                stream,
                part,
                make_task_for(make_http_asset("http://127.0.0.1:9/x", size_bytes=1)),
                None,
                state,
                0,
            )
    finally:
        adapter.close()
    assert info.value.failure.error_code == str(TransferErrorCode.RESPONSE_TOO_LARGE)
    assert info.value.failure.detail["max_response_bytes"] == 1024
