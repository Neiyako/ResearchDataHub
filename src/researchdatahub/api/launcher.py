"""确保本地 RDH API 已运行，并在浏览器打开 Vue 下载中心。

这个模块只做三件事：

1. 探测 ``127.0.0.1:<port>/api/health`` 是否已经可用；
2. 未运行时以**独立进程**启动 ``python -m researchdatahub.api.app``，不阻塞当前命令，
   也不随调用方退出而终止；
3. 用标准库 :mod:`webbrowser` 打开 ``/downloads``。

它不创建数据库、不修改任务状态；这些仍由 API 与 Core 负责。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "LaunchResult",
    "frontend_dir",
    "frontend_ready",
    "is_running",
    "open_downloads_ui",
]

DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 8765
DOWNLOADS_PATH: Final[str] = "/downloads"


@dataclass(frozen=True)
class LaunchResult:
    """一次打开下载中心的结果。"""

    app_url: str
    opened: bool
    already_running: bool
    started: bool
    error: str | None = None


def _repo_frontend_dist() -> Path:
    # src/researchdatahub/api/launcher.py -> 仓库根
    return Path(__file__).resolve().parents[3] / "frontend" / "dist"


def _packaged_frontend_dist() -> Path:
    return Path(__file__).resolve().parents[1] / "_frontend"


def frontend_dir() -> Path:
    """返回实际可用的前端构建目录（仓库 ``frontend/dist`` 或包内 ``_frontend``）。"""
    repo = _repo_frontend_dist()
    if (repo / "index.html").is_file():
        return repo
    return _packaged_frontend_dist()


def frontend_ready() -> bool:
    """前端构建产物是否存在（存在 ``index.html`` 即视为可服务）。"""
    return (frontend_dir() / "index.html").is_file()


def _health_url(host: str, port: int) -> str:
    return f"http://{host}:{port}/api/health"


def app_url(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> str:
    """下载中心地址。"""
    return f"http://{host}:{port}{DOWNLOADS_PATH}"


def is_running(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, timeout: float = 1.0) -> bool:
    """本地 API 是否已健康。"""
    try:
        response = httpx.get(_health_url(host, port), timeout=timeout)
    except Exception:
        return False
    return response.status_code == 200


def _spawn_server(
    host: str,
    port: int,
    *,
    config: Path | None = None,
    sources: Path | None = None,
    root: str | None = None,
) -> subprocess.Popen[bytes]:
    """以独立进程启动 API；stdout/stderr 丢弃，避免污染 MCP 协议流。"""
    command = [
        sys.executable,
        "-m",
        "researchdatahub.api.app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    if config is not None:
        command.extend(["--config", str(config)])
    if sources is not None:
        command.extend(["--sources", str(sources)])
    if root is not None:
        command.extend(["--root", str(root)])

    if os.name == "nt":  # Windows：脱离当前控制台，调用方退出后继续运行
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    # POSIX：新会话，避免收到调用方的 SIGINT/SIGHUP
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )


def _wait_until_ready(
    host: str, port: int, *, timeout: float, poll: float = 0.25
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_running(host, port, timeout=0.5):
            return True
        time.sleep(poll)
    return False


def open_downloads_ui(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    config: Path | None = None,
    sources: Path | None = None,
    root: str | None = None,
    wait_seconds: float = 15.0,
) -> LaunchResult:
    """确保 API 运行并打开下载中心；失败时返回结构化错误而不是抛异常。

    ``RDH_OPEN_UI=0`` 可关闭自动打开（仍返回地址），便于无桌面的 Agent/CI 环境。
    """
    url = app_url(host, port)
    disable = os.environ.get("RDH_OPEN_UI", "").strip() == "0"
    if disable:
        open_browser = False

    already_running = is_running(host, port)
    started = False
    if not already_running:
        if not frontend_ready():
            return LaunchResult(
                app_url=url,
                opened=False,
                already_running=False,
                started=False,
                error=(
                    "前端尚未构建：先运行 `cd frontend && npm install && npm run build`，"
                    "或重新安装带有预构建前端的发行包。"
                ),
            )
        try:
            _spawn_server(host, port, config=config, sources=sources, root=root)
        except OSError as exc:
            return LaunchResult(
                app_url=url,
                opened=False,
                already_running=False,
                started=False,
                error=f"无法启动 rdh-api：{exc}",
            )
        started = True
        if not _wait_until_ready(host, port, timeout=wait_seconds):
            return LaunchResult(
                app_url=url,
                opened=False,
                already_running=False,
                started=True,
                error="rdh-api 启动超时；请手动运行 `rdh-api` 查看日志。",
            )

    opened = False
    if open_browser:
        try:
            opened = bool(webbrowser.open(url, new=2))
        except Exception:
            opened = False
    return LaunchResult(
        app_url=url,
        opened=opened,
        already_running=already_running,
        started=started,
        error=None,
    )
