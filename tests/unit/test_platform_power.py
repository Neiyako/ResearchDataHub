"""跨平台防休眠抑制器：引用计数、失败降级与平台命令构造。"""

from __future__ import annotations

import pytest

from researchdatahub.platform import power


class _FakeBackend:
    name = "fake"

    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    def start(self) -> None:
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class _BrokenBackend:
    name = "broken"

    def start(self) -> None:
        raise power.KeepAwakeUnavailable("no session bus")

    def stop(self) -> None:
        return


def test_multiple_leases_share_one_backend() -> None:
    backend = _FakeBackend()
    manager = power.KeepAwakeManager(backend_factory=lambda: backend, disabled=False)

    first = manager.acquire("job-1")
    second = manager.acquire("job-2")

    assert backend.started == 1
    assert manager.status()["active"] is True
    assert manager.status()["leases"] == 2

    first.release()
    assert backend.stopped == 0
    assert manager.status()["active"] is True

    second.release()
    assert backend.stopped == 1
    assert manager.status()["active"] is False
    assert manager.status()["leases"] == 0


def test_release_is_idempotent() -> None:
    backend = _FakeBackend()
    manager = power.KeepAwakeManager(backend_factory=lambda: backend, disabled=False)

    lease = manager.acquire()
    lease.release()
    lease.release()

    assert backend.stopped == 1
    assert manager.status()["leases"] == 0


def test_unavailable_backend_is_reported_without_faking_success() -> None:
    manager = power.KeepAwakeManager(
        backend_factory=lambda: _BrokenBackend(), disabled=False
    )

    lease = manager.acquire()
    status = manager.status()

    assert status["status"] == "unavailable"
    assert status["active"] is False
    assert status["supported"] is False
    assert "no session bus" in str(status["detail"])

    lease.release()
    assert manager.status()["status"] == "idle"


def test_env_can_disable_inhibition(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RDH_KEEP_AWAKE", "0")
    backend = _FakeBackend()
    manager = power.KeepAwakeManager(backend_factory=lambda: backend)

    lease = manager.acquire()
    status = manager.status()

    assert status["disabled"] is True
    assert status["status"] == "disabled"
    assert backend.started == 0

    lease.release()
    assert manager.status()["status"] == "disabled"


def test_context_manager_releases_on_exit() -> None:
    backend = _FakeBackend()
    manager = power.KeepAwakeManager(backend_factory=lambda: backend, disabled=False)

    with manager.acquire("cli"):
        assert manager.status()["active"] is True

    assert backend.stopped == 1
    assert manager.status()["active"] is False


def test_macos_backend_uses_caffeinate_waiting_on_current_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(power.sys, "platform", "darwin")
    monkeypatch.setattr(power.shutil, "which", lambda name: "/usr/bin/caffeinate")
    monkeypatch.setattr(power.os.path, "exists", lambda path: True)

    backend = power._create_backend()

    assert isinstance(backend, power._CommandBackend)
    assert backend.name == "caffeinate"
    assert backend._argv[:2] == ["/usr/bin/caffeinate", "-i"]
    assert "-w" in backend._argv
    assert backend._argv[-1] == str(power.os.getpid())


def test_linux_backend_prefers_systemd_inhibit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(power.sys, "platform", "linux")
    monkeypatch.setattr(
        power.shutil,
        "which",
        lambda name: "/usr/bin/systemd-inhibit" if name == "systemd-inhibit" else None,
    )

    backend = power._create_backend()

    assert isinstance(backend, power._CommandBackend)
    assert backend.name == "systemd-inhibit"
    assert "--what=idle:sleep" in backend._argv
    assert "--mode=block" in backend._argv


def test_linux_without_inhibitor_is_explicitly_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(power.sys, "platform", "linux")
    monkeypatch.setattr(power.shutil, "which", lambda name: None)

    backend = power._create_backend()

    assert isinstance(backend, power._UnavailableBackend)
    with pytest.raises(power.KeepAwakeUnavailable):
        backend.start()


def test_describe_keep_awake_exposes_ui_fields() -> None:
    status = power.describe_keep_awake()

    for key in ("active", "status", "backend", "supported", "leases", "detail"):
        assert key in status


def test_lease_does_not_leak_when_backend_stop_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _StopBroken(_FakeBackend):
        def stop(self) -> None:
            raise OSError("cannot terminate")

    manager = power.KeepAwakeManager(backend_factory=lambda: _StopBroken(), disabled=False)
    lease = manager.acquire()
    lease.release()

    assert manager.status()["active"] is False
