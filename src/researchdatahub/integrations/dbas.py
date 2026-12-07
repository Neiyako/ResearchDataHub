"""DBAS 客户端：用子进程调用 DBAS 的正式 CLI，而不是直接写它的数据库。

为什么选子进程 + JSON
---------------------
DBAS 目前是 CLI + SQLite 的本地工具，**没有 HTTP API**。直接写它的 catalog 会绕过
它的迁移、去重与元数据解析逻辑，是审计里明确禁止的做法。``dbas import rdh --json``
是 DBAS 提供的正式导入入口，返回结构化结果；RDH 只负责生成清单、发起请求、
记录两端各自的导入状态。

边界
----
* DBAS 不在线/未安装：下载任务照常完成，导入请求进入持久化待处理队列。
* 清单文件是唯一的数据载体；不复制 API Key、不传凭据。
* 超时、非零退出、JSON 解析失败都归类为可重试错误，由调用方决定重试策略。
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from researchdatahub.core.errors import ConfigError, RdhError

__all__ = [
    "DbasClient",
    "DbasResult",
    "DbasSettings",
    "load_dbas_settings",
    "save_dbas_settings",
]

_FILE_NAME = "dbas.json"


@dataclass(frozen=True)
class DbasSettings:
    """RDH 侧的 DBAS 连接配置（``<ai_home>/dbas.json``，0600）。"""

    enabled: bool = False
    python: str = ""
    project_root: str = ""
    dataset_id: str | None = None
    volume_id: str | None = None
    mode: str = "reference"
    target_dir: str | None = None
    auto_import: bool = False
    timeout_seconds: float = 600.0

    def as_dict(self) -> dict[str, object]:
        """公开视图（没有凭据字段，因此可原样返回给前端）。"""
        return {
            "enabled": self.enabled,
            "python": self.python,
            "project_root": self.project_root,
            "dataset_id": self.dataset_id,
            "volume_id": self.volume_id,
            "mode": self.mode if self.mode in {"reference", "copy"} else "reference",
            "target_dir": self.target_dir,
            "auto_import": self.auto_import,
            "timeout_seconds": self.timeout_seconds,
        }


@dataclass(frozen=True)
class DbasResult:
    """一次导入调用的结果（``payload`` 是 DBAS 的原始 JSON）。"""

    ok: bool
    status: str
    payload: dict[str, Any]
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0

    def as_dict(self) -> dict[str, object]:
        """JSON 友好视图（保留 DBAS 原始结果与末尾日志）。"""
        return {
            "ok": self.ok,
            "status": self.status,
            "returncode": self.returncode,
            "result": self.payload,
            "stdout": self.stdout[-4000:],
            "stderr": self.stderr[-4000:],
        }


def _settings_path(ai_home: Path) -> Path:
    return Path(ai_home) / _FILE_NAME


def load_dbas_settings(ai_home: Path) -> DbasSettings:
    """读取配置；文件缺失/损坏时返回未启用（不猜测 DBAS 位置）。"""
    path = _settings_path(ai_home)
    if not path.is_file():
        return DbasSettings()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DbasSettings()
    if not isinstance(payload, dict):
        return DbasSettings()
    return DbasSettings(
        enabled=bool(payload.get("enabled")),
        python=str(payload.get("python") or ""),
        project_root=str(payload.get("project_root") or ""),
        dataset_id=_optional_str(payload.get("dataset_id")),
        volume_id=_optional_str(payload.get("volume_id")),
        mode="copy" if payload.get("mode") == "copy" else "reference",
        target_dir=_optional_str(payload.get("target_dir")),
        auto_import=bool(payload.get("auto_import")),
        timeout_seconds=max(10.0, float(payload.get("timeout_seconds") or 600.0)),
    )


def save_dbas_settings(ai_home: Path, settings: DbasSettings) -> DbasSettings:
    """原子写入 0600 配置。"""
    directory = Path(ai_home)
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"cannot create AI home {directory}: {exc}") from exc
    target = _settings_path(directory)
    payload = json.dumps(settings.as_dict(), ensure_ascii=False, indent=2, sort_keys=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=".dbas-", dir=str(directory))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, target)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise ConfigError(f"cannot write DBAS settings {target}: {exc}") from exc
    return settings


Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


class DbasClient:
    """调用 DBAS CLI 的薄客户端（所有方法都不抛底层异常，转成结构化结果）。"""

    def __init__(
        self,
        settings: DbasSettings,
        *,
        runner: Runner | None = None,
    ) -> None:
        self.settings = settings
        self._runner = runner or self._default_runner

    # -- 可用性 ---------------------------------------------------------- #
    def describe(self) -> dict[str, object]:
        """静态可用性：路径是否存在、是否已显式启用。不执行 DBAS。"""
        project_root = self._project_root()
        python = self._python()
        catalog = project_root / "data" / "catalog.db" if project_root else None
        return {
            "enabled": self.settings.enabled,
            "configured": bool(self.settings.project_root and self.settings.python),
            "project_root": str(project_root) if project_root else "",
            "project_root_exists": bool(project_root and project_root.is_dir()),
            "python": python,
            "python_exists": bool(python and (Path(python).is_file() or shutil.which(python))),
            "catalog_db": str(catalog) if catalog else "",
            "catalog_exists": bool(catalog and catalog.is_file()),
            "mode": self.settings.mode,
            "auto_import": self.settings.auto_import,
        }

    def health(self, *, probe: bool = False) -> dict[str, object]:
        """健康状态；``probe=True`` 时真实执行 ``python -m dbas status``。"""
        described = self.describe()
        if not probe or not described["configured"]:
            described["reachable"] = bool(described["project_root_exists"])
            described["probe"] = "SKIPPED"
            return described
        result = self._run(["status"], timeout=min(self.settings.timeout_seconds, 30.0))
        described["reachable"] = result.returncode == 0
        described["probe"] = "PASS" if result.returncode == 0 else "FAIL"
        described["detail"] = (result.stderr or result.stdout)[-800:]
        return described

    # -- 导入 ------------------------------------------------------------ #
    def import_manifest(
        self,
        manifest_path: Path,
        *,
        data_root: str | None = None,
        mode: str | None = None,
        volume_id: str | None = None,
        dataset_id: str | None = None,
        target_dir: str | None = None,
        allow_incomplete: bool = False,
    ) -> DbasResult:
        """调用 ``dbas import rdh <manifest> --json``。"""
        if not self.settings.enabled:
            raise RdhError(
                "DBAS integration is disabled",
                detail={"hint": "在设置里启用并提供 DBAS 项目路径"},
            )
        effective_mode = mode or self.settings.mode or "reference"
        if effective_mode not in {"reference", "copy"}:
            raise RdhError(f"unsupported DBAS import mode: {effective_mode}")
        args = [
            "import",
            "rdh",
            str(Path(manifest_path)),
            "--json",
            "--mode",
            effective_mode,
        ]
        if data_root:
            args.extend(["--data-root", str(data_root)])
        volume = volume_id or self.settings.volume_id
        dataset = dataset_id or self.settings.dataset_id
        target = target_dir or self.settings.target_dir
        if volume:
            args.extend(["--volume-id", volume])
        if dataset:
            args.extend(["--dataset-id", dataset])
        if target:
            args.extend(["--target-dir", target])
        if allow_incomplete:
            args.append("--allow-incomplete")
        completed = self._run(args, timeout=self.settings.timeout_seconds)
        payload, parse_error = _parse_json_output(completed.stdout)
        status = str(payload.get("status") or "").strip() if payload else ""
        ok = completed.returncode == 0 and bool(payload)
        if not status:
            status = "imported" if ok else "error"
        return DbasResult(
            ok=ok,
            status=status,
            payload=payload or {"parse_error": parse_error},
            stdout=completed.stdout,
            stderr=completed.stderr,
            returncode=completed.returncode,
        )

    # -- 内部 ------------------------------------------------------------ #
    def _project_root(self) -> Path | None:
        raw = self.settings.project_root.strip()
        if not raw:
            return None
        return Path(raw).expanduser()

    def _python(self) -> str:
        raw = self.settings.python.strip()
        if raw:
            return raw
        root = self._project_root()
        if root is None:
            return ""
        candidate = root / ".venv" / "bin" / "python"
        if candidate.is_file():
            return str(candidate)
        return "python3"

    def _run(self, args: list[str], *, timeout: float) -> subprocess.CompletedProcess[str]:
        root = self._project_root()
        if root is None or not root.is_dir():
            raise RdhError(
                "DBAS project root is not configured or missing",
                detail={"project_root": str(root) if root else ""},
            )
        # ``-P`` 阻止 ``-m`` 把 cwd 预置到 sys.path：即使 project_root 里有
        # 同名 ``dbas.py``，也不会被导入执行。
        argv = [self._python(), "-P", "-m", "dbas", *args]
        return self._runner(argv, timeout)

    def _default_runner(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        root = self._project_root()
        assert root is not None
        env = os.environ.copy()
        prior = env.get("PYTHONPATH", "")
        source = root / "src"
        env["PYTHONPATH"] = str(source) if not prior else f"{source}{os.pathsep}{prior}"
        try:
            return subprocess.run(
                argv,
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RdhError(
                "DBAS import timed out",
                detail={"timeout_seconds": timeout, "command": argv[:4]},
            ) from exc
        except OSError as exc:
            raise RdhError(
                "cannot execute DBAS",
                detail={"error": str(exc), "command": argv[:4]},
            ) from exc


def _parse_json_output(stdout: str) -> tuple[dict[str, Any] | None, str | None]:
    """从 stdout 里取最后一行 JSON（容忍库/日志偶发混入）。"""
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for line in reversed(lines):
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload, None
    return None, "no JSON object found in DBAS stdout"


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
