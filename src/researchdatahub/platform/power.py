"""跨平台防挂起/防休眠：下载进行时阻止系统进入睡眠，结束后立即释放。

三套实现，互不依赖第三方包：

* macOS：``caffeinate -i -m -s -w <pid>``，进程退出时自动结束；
* Linux：``systemd-inhibit --what=idle:sleep``，缺失时退回 ``gnome-session-inhibit``；
  子命令循环检查父进程，父进程被强杀也不会留下常驻抑制器；
* Windows：专用线程调用 ``SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)``，
  线程结束后恢复默认电源策略。

抑制器按**引用计数**工作：多个下载作业共享一个系统级断言，最后一个作业结束才释放。
设置 ``RDH_KEEP_AWAKE=0`` 可整体关闭（例如服务器/CI 环境）。
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Final, Protocol

__all__ = [
    "KeepAwakeLease",
    "KeepAwakeManager",
    "describe_keep_awake",
    "get_keep_awake",
    "keep_awake",
]

_LOG = logging.getLogger(__name__)

_ENV_DISABLE: Final[str] = "RDH_KEEP_AWAKE"
_FALSEY: Final[frozenset[str]] = frozenset({"0", "false", "off", "no", "disabled"})
# 非 Literal 的平台快照：mypy 会把 sys.platform 收窄成当前平台的 Literal，
# 导致其它平台分支被误报为 unreachable。
_PLATFORM: str = sys.platform
_PROCESS_POLL_SECONDS: Final[float] = 2.0


class KeepAwakeUnavailable(RuntimeError):
    """当前平台没有可用的休眠抑制手段。"""


class _Backend(Protocol):
    name: str

    def start(self) -> None: ...

    def stop(self) -> None: ...


class _CommandBackend:
    """用子进程持有系统级电源断言；``stop`` 时终止子进程。"""

    def __init__(self, name: str, argv: list[str]) -> None:
        self.name = name
        self._argv = argv
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        self._process = subprocess.Popen(
            self._argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        # systemd-inhibit 在无 session bus 的机器上会立即退出；把这种情况如实报告，
        # 而不是让界面显示"防休眠中"。
        time.sleep(0.05)
        if self._process.poll() is not None:
            code = self._process.returncode
            self._process = None
            raise KeepAwakeUnavailable(f"{self.name} 启动后立即退出（exit {code}）")

    def stop(self) -> None:
        process = self._process
        self._process = None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:  # pragma: no cover - 平台异常
            process.kill()
            process.wait(timeout=3.0)


class _WindowsBackend:
    """Windows 的电源断言是**线程级**的，所以必须由常驻线程持有。"""

    name = "windows-execution-state"

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: str | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="rdh-keep-awake", daemon=True
        )
        self._thread.start()
        self._ready.wait(timeout=2.0)
        if self._error is not None:
            raise KeepAwakeUnavailable(self._error)

    def _run(self) -> None:
        es_continuous = 0x80000000
        es_system_required = 0x00000001
        flags = es_continuous | es_system_required
        kernel32: Any | None = None
        try:
            # WinDLL/WinError 只存在于 Windows 的 ctypes 类型存根；getattr 保持跨平台可导入。
            windll = getattr(ctypes, "WinDLL")  # noqa: B009 - 仅 Windows 存在的属性
            win_error = getattr(ctypes, "WinError")  # noqa: B009
            get_last_error = getattr(ctypes, "get_last_error")  # noqa: B009
            kernel32 = windll("kernel32", use_last_error=True)
            kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
            kernel32.SetThreadExecutionState.restype = ctypes.c_uint
            if not kernel32.SetThreadExecutionState(flags):
                raise win_error(get_last_error())
        except Exception as exc:  # pragma: no cover - 仅 Windows
            self._error = f"SetThreadExecutionState 失败：{exc}"
            self._ready.set()
            return
        self._ready.set()
        while not self._stop.wait(30.0):
            if not kernel32.SetThreadExecutionState(flags):
                self._error = "SetThreadExecutionState 续期失败"
                break
        kernel32.SetThreadExecutionState(es_continuous)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None


class _UnavailableBackend:
    name = "unsupported"

    def __init__(self, detail: str) -> None:
        self._detail = detail

    def start(self) -> None:
        raise KeepAwakeUnavailable(self._detail)

    def stop(self) -> None:
        return


def _posix_lifeline() -> list[str]:
    """等父进程退出的最小命令；父进程被强杀后抑制器也会自行退出。"""
    pid = os.getpid()
    return [
        "sh",
        "-c",
        f"while kill -0 {pid} 2>/dev/null; do sleep {_PROCESS_POLL_SECONDS:g}; done",
    ]


def _create_backend() -> _Backend:
    if _PLATFORM == "win32":
        return _WindowsBackend()
    if _PLATFORM == "darwin":
        caffeinate = shutil.which("caffeinate") or "/usr/bin/caffeinate"
        if not os.path.exists(caffeinate):
            return _UnavailableBackend("未找到 caffeinate")
        # -i 阻止空闲睡眠，-m 阻止磁盘空闲睡眠，-s 阻止 AC 供电时系统睡眠；
        # -w 让断言在 rdh-api 退出时自动结束。
        return _CommandBackend(
            "caffeinate",
            [caffeinate, "-i", "-m", "-s", "-w", str(os.getpid())],
        )
    if _PLATFORM.startswith("linux"):
        helper = _posix_lifeline()
        systemd = shutil.which("systemd-inhibit")
        if systemd is not None:
            return _CommandBackend(
                "systemd-inhibit",
                [
                    systemd,
                    "--what=idle:sleep",
                    "--mode=block",
                    "--who=ResearchDataHub",
                    "--why=数据下载进行中",
                    *helper,
                ],
            )
        gnome = shutil.which("gnome-session-inhibit")
        if gnome is not None:
            return _CommandBackend(
                "gnome-session-inhibit",
                [
                    gnome,
                    "--inhibit",
                    "suspend,idle",
                    "--reason",
                    "ResearchDataHub 数据下载进行中",
                    "--app-id",
                    "rdh",
                    *helper,
                ],
            )
        return _UnavailableBackend("未找到 systemd-inhibit 或 gnome-session-inhibit")
    return _UnavailableBackend(f"平台 {sys.platform} 没有防休眠实现")


def _disabled_by_env() -> bool:
    return os.environ.get(_ENV_DISABLE, "").strip().lower() in _FALSEY


class KeepAwakeLease:
    """一次下载作业持有的抑制租约；``release`` 可重复调用。"""

    def __init__(self, manager: KeepAwakeManager, reason: str) -> None:
        self._manager = manager
        self.reason = reason
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        """释放租约；重复调用无副作用。"""
        with self._lock:
            if self._released:
                return
            self._released = True
        self._manager.release(self)

    def __enter__(self) -> KeepAwakeLease:
        """进入上下文并返回自身。"""
        return self

    def __exit__(self, *exc: object) -> None:
        """离开上下文时释放租约。"""
        self.release()

    def __del__(self) -> None:  # pragma: no cover - 兜底
        """对象被回收时兜底释放，避免断言泄漏。"""
        with contextlib.suppress(Exception):
            self.release()


class KeepAwakeManager:
    """引用计数的休眠抑制管理器（进程内单例由 :func:`get_keep_awake` 提供）。"""

    def __init__(
        self,
        *,
        backend_factory: Any | None = None,
        disabled: bool | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._backend_factory = backend_factory or _create_backend
        self._disabled = _disabled_by_env() if disabled is None else bool(disabled)
        self._leases = 0
        self._backend: _Backend | None = None
        self._status = "disabled" if self._disabled else "idle"
        self._detail: str | None = (
            f"{_ENV_DISABLE}=0" if self._disabled else None
        )

    # -- 租约 ------------------------------------------------------------ #
    def acquire(self, reason: str = "download") -> KeepAwakeLease:
        """取得租约；第一个租约负责启动系统级断言。"""
        with self._lock:
            self._leases += 1
            if self._leases == 1:
                self._start_locked()
            return KeepAwakeLease(self, reason)

    def release(self, lease: KeepAwakeLease) -> None:
        """归还租约；计数归零时释放系统级断言。"""
        with self._lock:
            if self._leases <= 0:
                return
            self._leases -= 1
            if self._leases == 0:
                self._stop_locked()

    # -- 状态 ------------------------------------------------------------ #
    def status(self) -> dict[str, object]:
        """返回可直接序列化给 API/界面的状态。"""
        with self._lock:
            return {
                "active": self._status == "active",
                "status": self._status,
                "backend": self._backend.name if self._backend is not None else None,
                "supported": self._status != "unavailable",
                "disabled": self._disabled,
                "leases": self._leases,
                "detail": self._detail,
                "platform": sys.platform,
            }

    def shutdown(self) -> None:
        """进程退出时释放断言（``caffeinate -w`` 也会自行结束）。"""
        with self._lock:
            self._leases = 0
            self._stop_locked()

    # -- 内部 ------------------------------------------------------------ #
    def _start_locked(self) -> None:
        if self._disabled:
            self._status = "disabled"
            self._detail = f"{_ENV_DISABLE}=0"
            return
        try:
            backend = self._backend_factory()
        except Exception as exc:
            self._status = "unavailable"
            self._detail = f"无法创建防休眠后端：{exc}"
            _LOG.warning("keep-awake backend creation failed: %s", exc)
            return
        try:
            backend.start()
        except Exception as exc:
            self._status = "unavailable"
            self._detail = str(exc)
            _LOG.warning("keep-awake backend unavailable: %s", exc)
            return
        self._backend = backend
        self._status = "active"
        self._detail = None
        _LOG.info("keep-awake started via %s", backend.name)

    def _stop_locked(self) -> None:
        backend = self._backend
        self._backend = None
        if backend is not None:
            try:
                backend.stop()
            except Exception:  # pragma: no cover - 释放失败不阻断退出
                _LOG.warning("keep-awake stop failed", exc_info=True)
            else:
                _LOG.info("keep-awake released via %s", backend.name)
        if not self._disabled:
            self._status = "idle"
            self._detail = None


_MANAGER: KeepAwakeManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_keep_awake() -> KeepAwakeManager:
    """返回进程内唯一的抑制器管理器。"""
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                manager = KeepAwakeManager()
                atexit.register(manager.shutdown)
                _MANAGER = manager
    return _MANAGER


def keep_awake(reason: str = "download") -> KeepAwakeLease:
    """取得一个防休眠租约；可用 ``with`` 或手动 ``release()``。"""
    return get_keep_awake().acquire(reason)


def describe_keep_awake() -> dict[str, object]:
    """供 API/界面读取的只读状态。"""
    return get_keep_awake().status()
