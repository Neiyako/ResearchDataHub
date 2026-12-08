"""CLI/MCP 的「派发即停」交接契约（issue #14）。"""

from __future__ import annotations

from pathlib import Path

from researchdatahub.api import launcher
from researchdatahub.api.launcher import LaunchResult, dispatch_plan


class _Response:
    def __init__(self, status_code: int, payload: dict[str, object]) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict[str, object]:
        return self._payload


def test_dispatch_plan_returns_only_after_health_and_job_acceptance(
    tmp_path: Path, monkeypatch
) -> None:
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        launcher,
        "open_downloads_ui",
        lambda **kwargs: LaunchResult(
            app_url="http://127.0.0.1:8765/downloads",
            opened=False,
            already_running=False,
            started=True,
        ),
    )
    monkeypatch.setattr(
        launcher.httpx,
        "get",
        lambda url, timeout, **kwargs: _Response(
            200,
            {
                "status": "ok",
                "runtime": {
                    "storage_root": str(tmp_path),
                    "db_path": str(tmp_path / "manifest.db"),
                },
            },
        ),
    )

    def fake_post(url, json, headers, timeout, **kwargs):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        return _Response(
            201,
            {
                "job_id": "job-abc",
                "plan_id": "plan-1",
                "worker_id": "rdh-api-123",
                "pid": 123,
                "running": True,
                "health": "ok",
            },
        )

    monkeypatch.setattr(launcher.httpx, "post", fake_post)

    result = dispatch_plan(
        "plan-1",
        root=str(tmp_path),
        api_key="rdh_test",
        expected_db_path=str(tmp_path / "manifest.db"),
        max_workers=2,
    )

    assert result["ok"] is True
    assert result["job_id"] == "job-abc"
    assert result["health"] == "ok"
    assert captured["url"] == "http://127.0.0.1:8765/api/runs"
    assert captured["json"] == {"plan_id": "plan-1", "max_workers": 2}
    assert captured["headers"] == {"X-RDH-Key": "rdh_test"}


def test_dispatch_plan_does_not_disguise_failed_job_start(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        launcher,
        "open_downloads_ui",
        lambda **kwargs: LaunchResult(
            app_url="http://127.0.0.1:8765/downloads",
            opened=False,
            already_running=True,
            started=False,
        ),
    )
    monkeypatch.setattr(
        launcher.httpx,
        "get",
        lambda url, timeout, **kwargs: _Response(
            200,
            {
                "status": "ok",
                "runtime": {
                    "storage_root": str(tmp_path),
                    "db_path": str(tmp_path / "manifest.db"),
                },
            },
        ),
    )
    monkeypatch.setattr(
        launcher.httpx,
        "post",
        lambda *args, **kwargs: _Response(500, {"detail": "no executable tasks"}),
    )

    result = dispatch_plan(
        "plan-1",
        root=str(tmp_path),
        api_key="rdh_test",
        expected_db_path=str(tmp_path / "manifest.db"),
    )

    assert result["ok"] is False
    assert result["stage"] == "dispatch"
    assert "500" in str(result["error"])


def test_dispatch_plan_rejects_mismatched_manifest(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        launcher,
        "open_downloads_ui",
        lambda **kwargs: LaunchResult(
            app_url="http://127.0.0.1:8765/downloads",
            opened=False,
            already_running=True,
            started=False,
        ),
    )
    monkeypatch.setattr(
        launcher.httpx,
        "get",
        lambda url, timeout, **kwargs: _Response(
            200,
            {
                "status": "ok",
                "runtime": {
                    "storage_root": str(tmp_path),
                    "db_path": str(tmp_path / "other" / "manifest.db"),
                },
            },
        ),
    )

    result = dispatch_plan(
        "plan-1",
        root=str(tmp_path),
        api_key="rdh_test",
        expected_db_path=str(tmp_path / "manifest.db"),
    )

    assert result["ok"] is False
    assert result["stage"] == "health"
    assert result["health"] == "mismatch"
