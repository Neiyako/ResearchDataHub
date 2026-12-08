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
import re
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
    "dispatch_plan",
    "frontend_dir",
    "frontend_ready",
    "is_running",
    "open_downloads_ui",
]

DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 8765
DOWNLOADS_PATH: Final[str] = "/downloads"
_LOG_REDACT_LIMIT: Final[int] = 5 * 1024 * 1024
_SECRET_RE: Final[re.Pattern[str]] = re.compile(r"rdh_[A-Za-z0-9_\-]{8,}")


def _redact_existing_log(path: Path) -> None:
    """清理历史日志中的本机密钥；只保留末尾 5MB，避免启动时读入超大文件。"""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _LOG_REDACT_LIMIT))
            data = handle.read()
    except OSError:
        return
    text = data.decode("utf-8", "replace")
    redacted = _SECRET_RE.sub("rdh_***", text)
    if redacted == text:
        return
    tmp = path.with_name(path.name + ".redact")
    try:
        tmp.write_text(redacted, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


@dataclass(frozen=True)
class LaunchResult:
    """一次打开下载中心的结果。"""

    app_url: str
    opened: bool
    already_running: bool
    started: bool
    error: str | None = None
    pid: int | None = None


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

    # 独立进程的 stdout/stderr 写入日志文件：启动失败时用户能看到真实原因，
    # 又不会污染调用方的终端/MCP 协议流。
    log_handle = None
    if root is not None:
        try:
            log_dir = Path(root).expanduser() / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / "rdh-api.log"
            _redact_existing_log(log_path)
            log_handle = log_path.open("ab")
        except OSError:
            log_handle = None
    output = log_handle if log_handle is not None else subprocess.DEVNULL
    try:
        if os.name == "nt":  # Windows：脱离当前控制台，调用方退出后继续运行
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
            return subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                close_fds=True,
                creationflags=creationflags,
            )
        # POSIX：新会话，避免收到调用方的 SIGINT/SIGHUP
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            close_fds=True,
            start_new_session=True,
        )
    finally:
        if log_handle is not None:
            log_handle.close()


def _wait_until_ready(host: str, port: int, *, timeout: float, poll: float = 0.25) -> bool:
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
    server_pid: int | None = None
    if not already_running:
        # 只有需要**打开浏览器**时才检查前端构建产物；缺失时降级为"不打开浏览器"，
        # 仍然启动 API——后台下载不应因为前端没构建而失败。
        if open_browser and not frontend_ready():
            open_browser = False
        try:
            process = _spawn_server(host, port, config=config, sources=sources, root=root)
            server_pid = process.pid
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
        pid=server_pid,
    )


def dispatch_plan(
    plan_id: str,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    config: Path | None = None,
    sources: Path | None = None,
    root: str | None = None,
    api_key: str | None = None,
    expected_db_path: str | None = None,
    max_workers: int | None = None,
    wait_seconds: float = 15.0,
) -> dict[str, object]:
    """确保本地 API 运行，并把采集计划交给它**后台执行**。

    只有 API 健康检查通过且 ``/api/runs`` 接受作业后才返回 ``ok=True``；任何一步失败
    都返回可区分的 ``stage`` 与错误原因，绝不伪装成功。
    """
    from researchdatahub.core.net import is_loopback_host

    if api_key and not is_loopback_host(host):
        # 本地 API 密钥只能发给本机回环地址；明文 HTTP 发到远端等于把密钥交给链路上的
        # 任何中间人，也违背了“本地密钥”的信任模型。先拒绝，避免无谓地启动本地服务。
        return {
            "ok": False,
            "stage": "auth",
            "error": (
                f"refusing to send the local API key to non-loopback host {host!r} over HTTP"
            ),
            "app_url": None,
            "health": "unknown",
        }
    ui = open_downloads_ui(
        host=host,
        port=port,
        open_browser=open_browser,
        config=config,
        sources=sources,
        root=root,
        wait_seconds=wait_seconds,
    )
    if ui.error is not None:
        return {
            "ok": False,
            "stage": "api_start",
            "error": ui.error,
            "app_url": ui.app_url,
            "health": "unavailable",
        }
    base = f"http://{host}:{port}"
    try:
        health = httpx.get(f"{base}/api/health", timeout=5.0, trust_env=False)
        health_payload = health.json()
    except Exception as exc:
        return {
            "ok": False,
            "stage": "health",
            "error": f"{type(exc).__name__}: {exc}",
            "app_url": ui.app_url,
            "health": "unavailable",
        }
    if health.status_code != 200 or health_payload.get("status") != "ok":
        return {
            "ok": False,
            "stage": "health",
            "error": f"health check failed: HTTP {health.status_code}",
            "app_url": ui.app_url,
            "health": "unavailable",
        }
    runtime = health_payload.get("runtime")
    runtime_db = runtime.get("db_path") if isinstance(runtime, dict) else None
    # 同一个 Manifest 是派发的前提：已有服务若指向别的数据库，作业会写到另一份计划表。
    if expected_db_path is not None and runtime_db is not None:
        expected = Path(expected_db_path).expanduser().resolve(strict=False)
        observed = Path(str(runtime_db)).expanduser().resolve(strict=False)
        if expected != observed:
            return {
                "ok": False,
                "stage": "health",
                "error": (
                    "already-running rdh-api uses a different manifest database "
                    f"({observed}); stop it or start with the same --root/--config"
                ),
                "app_url": ui.app_url,
                "health": "mismatch",
            }

    headers = {"X-RDH-Key": api_key} if api_key else {}
    body: dict[str, object] = {"plan_id": plan_id}
    if max_workers is not None:
        body["max_workers"] = max_workers
    try:
        response = httpx.post(
            f"{base}/api/runs", json=body, headers=headers, timeout=30.0, trust_env=False
        )
    except Exception as exc:
        return {
            "ok": False,
            "stage": "dispatch",
            "error": f"{type(exc).__name__}: {exc}",
            "app_url": ui.app_url,
            "health": "ok",
        }
    if response.status_code != 201:
        try:
            detail = response.json()
        except Exception:
            detail = response.text[:500]
        return {
            "ok": False,
            "stage": "dispatch",
            "error": f"HTTP {response.status_code}",
            "detail": detail,
            "app_url": ui.app_url,
            "health": "ok",
        }
    payload = response.json()
    return {
        "ok": True,
        "stage": "running",
        "app_url": ui.app_url,
        "health": "ok",
        "api_started": ui.started,
        **payload,
    }
