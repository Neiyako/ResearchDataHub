"""Worker 身份与同机存活判断。

为什么 owner 不能只是一个序号
----------------------------
前台 ``task run`` 被中断后，任务仍处于 ``RUNNING`` 且心跳时间很新。仅凭"心跳新鲜"
无法区分"进程还活着、只是慢"与"进程已经死了"。把主机名 + 进程号编码进 owner，
恢复流程就能对**同机**失联 worker 立即、安全地回收租约，而不必等待一小时的 stale
阈值（issue #12）。

跨机 owner（无法安全判断存活）返回 ``None``：调用方应按原逻辑等心跳过期，不猜测。
"""

from __future__ import annotations

import errno
import os
import re
import socket

__all__ = ["build_worker_id", "owner_is_alive", "owner_process_identity"]

_HOST_UNSAFE = re.compile(r"[^A-Za-z0-9_]+")


def _host_token() -> str:
    # 主机名里不能出现 ``-``：owner 用 ``-`` 分隔字段，保留连字符会让
    # ``owner_process_identity`` 的 rsplit 解析错位（例如 "my-host"）。
    host = socket.gethostname().split(".", 1)[0] or "localhost"
    return _HOST_UNSAFE.sub("_", host)[:24]


def build_worker_id(prefix: str, index: int) -> str:
    """生成可解析、可审计且不超过仓库 64 字符限制的 worker owner。

    截断只作用于前缀：host/pid/index 尾部必须完整，否则恢复流程无法解析
    出进程身份，只能等 stale 超时。
    """
    tail = f"-{_host_token()}-{os.getpid()}-{index}"
    prefix_token = _HOST_UNSAFE.sub("-", prefix.strip() or "rdh-worker")
    room = max(1, 64 - len(tail))
    owner = f"{prefix_token[:room]}{tail}"
    return owner[:64]


def owner_process_identity(owner: str | None) -> tuple[str, int] | None:
    """从 owner 解析 ``(host, pid)``；不是本模块生成的格式时返回 ``None``。"""
    if not owner:
        return None
    parts = owner.rsplit("-", 3)
    if len(parts) != 4:
        return None
    _prefix, host, pid_text, index_text = parts
    if not pid_text.isdigit() or not index_text.isdigit():
        return None
    return host, int(pid_text)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # 进程存在但属于别的用户：仍然算活着（不能回收）。
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH
    return True


def owner_is_alive(owner: str | None) -> bool | None:
    """判断 owner 进程是否仍在本机运行。

    Returns
    -------
    bool | None
        ``True``/``False`` 仅对**同机**且可解析的 owner 成立；``None`` 表示无法判断
        （跨机或第三方格式），调用方不得据此回收租约。
    """
    identity = owner_process_identity(owner)
    if identity is None:
        return None
    host, pid = identity
    if host != _host_token():
        return None
    return _pid_alive(pid)
