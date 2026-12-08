"""重试退避等待可被取消：不必等满 Retry-After。"""

from __future__ import annotations

import threading
from pathlib import Path

from tests.unit.test_network.conftest import wait_until
from tests.unit.test_transfer.helpers import (
    fast_retry,
    make_http_adapter,
    make_http_asset,
    make_task_for,
)
from tests.unit.test_transfer.http_server import Resource, TransferTestServer

from researchdatahub.core.models import TransferResult, TransferStatus

BODY = bytes(range(256)) * 400


def test_cancel_interrupts_retry_backoff(server: TransferTestServer, tmp_path: Path) -> None:
    path = "/busy-once.bin"
    server.add(path, Resource(body=BODY, etag='"v1"', status_plan=[503]))
    asset = make_http_asset(server.url(path), size_bytes=len(BODY))
    adapter = make_http_adapter(
        retry=fast_retry(max_attempts=3, backoff_seconds=5.0, backoff_max_seconds=5.0)
    )
    cancel = threading.Event()
    outcomes: list[TransferResult] = []

    def run() -> None:
        outcomes.append(
            adapter.transfer_outcome(
                asset,
                tmp_path / "payload.bin",
                task=make_task_for(asset),
                cancel_event=cancel,
            )
        )

    thread = threading.Thread(target=run, daemon=True)
    try:
        thread.start()
        assert wait_until(
            lambda: any(r.method == "GET" for r in server.requests_for(path)), timeout=5.0
        )
        cancel.set()
        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert outcomes
        assert outcomes[0].status is TransferStatus.FAILED
        assert outcomes[0].error_code == "cancelled"
    finally:
        adapter.close()
