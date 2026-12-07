"""detached rdh-api 启动 + 健康检查回归（issue #14）。"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import time
from pathlib import Path

import pytest

from researchdatahub.api.launcher import is_running, open_downloads_ui

REPO = Path(__file__).resolve().parents[2]
DEFAULTS = REPO / "configs" / "defaults.yaml"

pytestmark = pytest.mark.integration


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_open_downloads_ui_starts_detached_api_and_passes_health(tmp_path: Path) -> None:
    root = tmp_path / "root"
    config = tmp_path / "defaults.yaml"
    config.write_text(
        DEFAULTS.read_text(encoding="utf-8").replace(
            'root: "~/.rdh"', f'root: "{root.as_posix()}"'
        ),
        encoding="utf-8",
    )
    port = _free_port()
    result = open_downloads_ui(
        host="127.0.0.1",
        port=port,
        open_browser=False,
        config=config,
        root=str(root),
        wait_seconds=30.0,
    )
    try:
        assert result.error is None, result.error
        assert result.started is True
        assert result.pid is not None
        assert is_running("127.0.0.1", port)
        assert (root / "logs" / "rdh-api.log").is_file()
    finally:
        if result.pid is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(result.pid, signal.SIGTERM)
            deadline = time.time() + 10
            while time.time() < deadline and is_running("127.0.0.1", port, timeout=0.2):
                time.sleep(0.1)
