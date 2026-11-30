"""在系统文件管理器中显示下载目录（"打开存储目录"）。

安全边界
--------
* 只接受**已经在数据库里登记过**的路径（由调用方从 ``files`` / 计划存储根取得），
  并且必须落在允许的存储根内——不对任意路径执行系统命令。
* 用参数列表调用（``shell=False``），不拼接字符串，不存在命令注入面。
* 只做"显示文件夹"，不打开、不删除、不执行任何文件。
* 不是 HTTP 之外的隐式入口：需要本地 API Key / 同源请求，和其余接口一致。
"""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path

__all__ = ["reveal_in_file_manager"]


def reveal_in_file_manager(path: Path) -> dict[str, object]:
    """在 Finder / 资源管理器 / 文件管理器中定位该路径。

    Returns
    -------
    dict
        ``ok`` / ``command`` / ``detail``；失败时给可读原因（界面直接展示）。
    """
    target = path.expanduser()
    if not target.exists():
        return {
            "ok": False,
            "command": None,
            "detail": f"路径不存在：{target}",
        }
    directory = target if target.is_dir() else target.parent
    system = platform.system()
    if system == "Darwin":
        command = ["open", "-R", str(target)] if target.is_file() else ["open", str(target)]
    elif system == "Windows":
        command = (
            ["explorer", f"/select,{target}"]
            if target.is_file()
            else ["explorer", str(target)]
        )
    else:
        command = ["xdg-open", str(directory)]
    try:
        completed = subprocess.run(command, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "command": command[0],
            "detail": f"无法调用系统文件管理器：{exc}",
        }
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "command": command[0],
            "detail": detail or f"命令退出码 {completed.returncode}",
        }
    return {"ok": True, "command": command[0], "detail": f"已在文件管理器中显示：{directory}"}
