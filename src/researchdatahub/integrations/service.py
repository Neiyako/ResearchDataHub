"""RDH → DBAS 交接服务：清单导出、导入请求、状态机与失败重试。

两端状态分开保存
----------------
RDH 的 ``dbas_imports.state`` 只描述**这次交接**：

``EXPORT_READY → IMPORT_REQUESTED → IMPORTING → IMPORT_VALIDATING →
REGISTERED``；失败进入 ``IMPORT_FAILED``（可重试）或 ``NEEDS_ATTENTION``
（DBAS 明确判定清单/数据不合格，需要人处理）。

下载完成 ≠ DBAS 导入成功；DBAS 登记成功 ≠ 科学质量通过。这里不合并这两个状态。

可靠性
------
* DBAS 未启用、进程不存在、超时、非零退出都不会回滚下载结果；请求留在
  ``IMPORT_REQUESTED``，可重复提交。
* 同一 ``manifest_id`` 重复提交不会产生第二条记录（唯一索引 + 幂等 key）。
* 每次跨系统动作都发布 ``dbas.import.*`` 事件并写入 ``dbas_imports``。
"""

from __future__ import annotations

import contextlib
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from researchdatahub.core.errors import RdhError
from researchdatahub.integrations.dbas import (
    DbasClient,
    DbasResult,
    DbasSettings,
    load_dbas_settings,
    save_dbas_settings,
)
from researchdatahub.integrations.manifest import build_export_manifest, write_manifest
from researchdatahub.progress.events import EventType

__all__ = [
    "dbas_client",
    "dbas_status",
    "export_manifest",
    "import_queue_summary",
    "list_imports",
    "retry_import",
    "save_dbas_config",
    "send_to_dbas",
    "sync_pending",
]

_STATES_RETRYABLE = ("IMPORT_REQUESTED", "IMPORT_FAILED")


# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
def dbas_client(context: Any) -> DbasClient:
    """按当前配置创建客户端（测试可注入 runner）。"""
    return DbasClient(load_dbas_settings(context.ai_home))


def _validate_dbas_paths(context: Any, python: str, project_root: str) -> None:
    """限制 DBAS 解释器与项目根，避免把下载目录变成可执行代码目录。"""
    if not project_root:
        return
    root = Path(project_root).expanduser()
    if not root.is_absolute():
        raise RdhError(
            "DBAS project_root must be an absolute path",
            detail={"project_root": project_root},
        )
    try:
        resolved_root = root.resolve(strict=True)
    except OSError as exc:
        raise RdhError(
            "DBAS project_root does not exist",
            detail={"project_root": project_root, "reason": str(exc)},
        ) from exc
    if not resolved_root.is_dir():
        raise RdhError(
            "DBAS project_root must be a directory",
            detail={"project_root": project_root},
        )

    storage_root = getattr(context, "storage_root", None)
    if storage_root:
        storage = Path(storage_root).expanduser().resolve()
        if resolved_root == storage or resolved_root.is_relative_to(storage):
            raise RdhError(
                "DBAS project_root must not be inside the RDH storage root",
                detail={"project_root": project_root, "storage_root": str(storage)},
            )

    if not python:
        return
    interpreter = Path(python).expanduser()
    if not interpreter.is_absolute():
        raise RdhError(
            "DBAS python must be an absolute path",
            detail={"python": python, "hint": "使用 <project_root>/.venv/bin/python"},
        )
    try:
        resolved_python = interpreter.resolve(strict=True)
    except OSError as exc:
        raise RdhError(
            "DBAS python does not exist",
            detail={"python": python, "reason": str(exc)},
        ) from exc
    if not resolved_python.is_file():
        raise RdhError("DBAS python must be a file", detail={"python": python})
    trusted = resolved_python == Path(sys.executable).resolve() or (
        resolved_python.is_relative_to(resolved_root)
    )
    if not trusted:
        raise RdhError(
            "DBAS python must be RDH's interpreter or inside project_root",
            detail={"python": python, "project_root": str(resolved_root)},
        )


def save_dbas_config(context: Any, body: dict[str, Any]) -> dict[str, Any]:
    """保存 DBAS 连接配置；不会启动 DBAS，也不会读取任何凭据。"""
    current = load_dbas_settings(context.ai_home)
    python = str(body.get("python", current.python) or "").strip()
    project_root = str(body.get("project_root", current.project_root) or "").strip()
    _validate_dbas_paths(context, python, project_root)
    updated = save_dbas_settings(
        context.ai_home,
        DbasSettings(
            enabled=bool(body.get("enabled", current.enabled)),
            python=python,
            project_root=project_root,
            dataset_id=_optional(body.get("dataset_id"), current.dataset_id),
            volume_id=_optional(body.get("volume_id"), current.volume_id),
            mode="copy"
            if str(body.get("mode", current.mode) or "reference") == "copy"
            else "reference",
            target_dir=_optional(body.get("target_dir"), current.target_dir),
            auto_import=bool(body.get("auto_import", current.auto_import)),
            timeout_seconds=max(
                10.0, float(body.get("timeout_seconds", current.timeout_seconds) or 600.0)
            ),
        ),
    )
    return updated.as_dict()


def dbas_status(context: Any, *, probe: bool = False) -> dict[str, Any]:
    """DBAS 可用性 + 交接队列概览（DBAS 故障时仍返回 RDH 侧事实）。"""
    settings = load_dbas_settings(context.ai_home)
    client = DbasClient(settings)
    try:
        health = client.health(probe=probe)
    except RdhError as exc:
        health = {**client.describe(), "reachable": False, "probe": "FAIL", "detail": exc.message}
    health["settings"] = settings.as_dict()
    health["queue"] = import_queue_summary(context)
    health["recent"] = list_imports(context, limit=10)
    return health


# --------------------------------------------------------------------------- #
# 导出与导入
# --------------------------------------------------------------------------- #
def export_manifest(
    context: Any,
    view_id: str,
    *,
    mode: str = "reference",
    dataset_id: str | None = None,
    volume_id: str | None = None,
    target_dir: str | None = None,
    allow_incomplete: bool = False,
) -> dict[str, Any]:
    """生成并落盘清单；只登记 ``EXPORT_READY``，不联系 DBAS。"""
    manifest = build_export_manifest(
        context,
        view_id,
        mode=mode,
        dataset_id=dataset_id,
        volume_id=volume_id,
        target_dir=target_dir,
        allow_incomplete=allow_incomplete,
    )
    path = _write_to_storage(context, manifest)
    row = _upsert_import(
        context,
        manifest,
        view_id=view_id,
        manifest_path=path,
        state="EXPORT_READY",
    )
    return {
        "manifest": manifest,
        "manifest_path": str(path),
        "import": row,
        "integrity": manifest["integrity"],
    }


def send_to_dbas(
    context: Any,
    view_id: str,
    *,
    mode: str | None = None,
    dataset_id: str | None = None,
    volume_id: str | None = None,
    target_dir: str | None = None,
    allow_incomplete: bool = False,
) -> dict[str, Any]:
    """导出清单并提交 DBAS；失败只影响交接状态，不影响已完成的下载。"""
    settings = load_dbas_settings(context.ai_home)
    effective_mode = mode or settings.mode or "reference"
    dataset = dataset_id or settings.dataset_id
    volume = volume_id or settings.volume_id
    target = target_dir or settings.target_dir

    exported = export_manifest(
        context,
        view_id,
        mode=effective_mode,
        dataset_id=dataset,
        volume_id=volume,
        target_dir=target,
        allow_incomplete=allow_incomplete,
    )
    manifest = exported["manifest"]
    row = exported["import"]
    manifest_path = Path(exported["manifest_path"])
    _publish(
        context,
        EventType.DBAS_IMPORT_REQUESTED,
        manifest,
        {"import_id": row["import_id"], "manifest_path": str(manifest_path)},
    )
    _update_import(
        context,
        row["import_id"],
        state="IMPORT_REQUESTED",
        started_at=_now(),
        error=None,
    )
    if not settings.enabled:
        message = "DBAS integration is disabled; request is queued in RDH"
        _update_import(context, row["import_id"], error=message)
        return _result(
            context,
            row["import_id"],
            manifest,
            exported["manifest_path"],
            {
                "ok": False,
                "status": "queued",
                "message": message,
            },
        )
    client = DbasClient(settings)
    try:
        outcome = client.import_manifest(
            manifest_path,
            data_root=str(manifest["provenance"]["data_root"]),
            mode=effective_mode,
            volume_id=volume,
            dataset_id=dataset,
            target_dir=target,
            allow_incomplete=allow_incomplete,
        )
    except RdhError as exc:
        message = exc.message
        _update_import(
            context,
            row["import_id"],
            state="IMPORT_REQUESTED",
            error=message,
            attempts_delta=1,
        )
        _publish(
            context,
            EventType.DBAS_IMPORT_FAILED,
            manifest,
            {"import_id": row["import_id"], "error": message, "retryable": True},
        )
        return _result(
            context,
            row["import_id"],
            manifest,
            exported["manifest_path"],
            {
                "ok": False,
                "status": "queued",
                "message": f"DBAS unavailable: {message}",
            },
        )
    state = _map_state(outcome)
    _update_import(
        context,
        row["import_id"],
        state=state,
        finished_at=_now(),
        attempts_delta=1,
        error=None if outcome.ok else _error_from(outcome),
        **_remote_fields(outcome),
    )
    event = (
        EventType.DBAS_IMPORT_COMPLETED if state == "REGISTERED" else EventType.DBAS_IMPORT_FAILED
    )
    _publish(
        context,
        event,
        manifest,
        {
            "import_id": row["import_id"],
            "state": state,
            "remote": outcome.payload,
            "error": None if outcome.ok else _error_from(outcome),
        },
    )
    return _result(
        context,
        row["import_id"],
        manifest,
        exported["manifest_path"],
        outcome.as_dict(),
    )


def retry_import(context: Any, import_id: str) -> dict[str, Any]:
    """重试一条待处理/失败的交接；清单缺失时明确失败而不是重建。"""
    row = _get_import(context, import_id)
    if row is None:
        raise RdhError("DBAS import record not found", detail={"import_id": import_id})
    if str(row["state"]) == "REGISTERED":
        return {
            "import": row,
            "result": {"ok": True, "status": "already_imported", "message": "已登记，无需重复导入"},
        }
    manifest_path = Path(str(row["manifest_path"]))
    if not manifest_path.is_file():
        _update_import(
            context,
            import_id,
            state="IMPORT_FAILED",
            error=f"manifest file is missing: {manifest_path}",
        )
        raise RdhError(
            "manifest file is missing; re-export from the task detail",
            detail={"import_id": import_id, "manifest_path": str(manifest_path)},
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    settings = load_dbas_settings(context.ai_home)
    if not settings.enabled:
        return {
            "import": _get_import(context, import_id),
            "result": {"ok": False, "status": "queued", "message": "DBAS is disabled"},
        }
    client = DbasClient(settings)
    _update_import(context, import_id, state="IMPORTING", started_at=_now())
    try:
        outcome = client.import_manifest(
            manifest_path,
            data_root=str(manifest.get("provenance", {}).get("data_root") or ""),
            mode=str(row["mode"]),
            volume_id=str(row["remote_volume_id"] or "") or None,
            dataset_id=str(row["dataset_id"]),
            target_dir=None,
        )
    except RdhError as exc:
        _update_import(
            context,
            import_id,
            state="IMPORT_REQUESTED",
            error=exc.message,
            attempts_delta=1,
        )
        return {
            "import": _get_import(context, import_id),
            "result": {"ok": False, "status": "queued", "message": exc.message},
        }
    state = _map_state(outcome)
    _update_import(
        context,
        import_id,
        state=state,
        finished_at=_now(),
        attempts_delta=1,
        error=None if outcome.ok else _error_from(outcome),
        **_remote_fields(outcome),
    )
    return {"import": _get_import(context, import_id), "result": outcome.as_dict()}


def sync_pending(context: Any, *, limit: int = 10) -> dict[str, Any]:
    """重试所有可重试的交接（DBAS 恢复后由用户触发或后台任务调用）。"""
    with contextlib.closing(context.factory.connect()) as connection:
        rows = connection.execute(
            "SELECT import_id FROM dbas_imports WHERE state IN (?, ?) "
            "AND attempts < 5 ORDER BY updated_at ASC LIMIT ?",
            (*_STATES_RETRYABLE, max(1, min(limit, 100))),
        ).fetchall()
    results = []
    for (import_id,) in rows:
        try:
            results.append(retry_import(context, str(import_id)))
        except RdhError as exc:
            results.append({"import_id": import_id, "error": exc.message})
    return {"attempted": len(results), "results": results}


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def list_imports(
    context: Any, *, view_id: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """列出交接记录（按更新时间倒序）。"""
    sql = (
        "SELECT import_id, view_id, plan_id, request_id, manifest_id, manifest_path, "
        "dataset_id, dataset_name, mode, state, remote_dataset_id, remote_volume_id, "
        "files_total, files_registered, files_verified, files_failed, error, attempts, "
        "requested_at, started_at, finished_at, updated_at FROM dbas_imports"
    )
    params: list[object] = []
    if view_id is not None:
        sql += " WHERE view_id = ?"
        params.append(view_id)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    with contextlib.closing(context.factory.connect()) as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_row_to_dict(row) for row in rows]


def import_queue_summary(context: Any) -> dict[str, int]:
    """按状态汇总交接队列。"""
    with contextlib.closing(context.factory.connect()) as connection:
        rows = connection.execute(
            "SELECT state, COUNT(*) FROM dbas_imports GROUP BY state"
        ).fetchall()
    counts = {str(state): int(count) for state, count in rows}
    counts["total"] = sum(counts.values())
    return counts


# --------------------------------------------------------------------------- #
# 内部
# --------------------------------------------------------------------------- #
def _write_to_storage(context: Any, manifest: dict[str, Any]) -> Path:
    data_root = Path(str(manifest["provenance"]["data_root"]))
    # 只写清单，不写数据；数据根当前不可用时退回应用状态根，避免在失联挂载点上
    # 意外创建目录（那会落到系统盘）。
    if data_root.is_dir():
        preferred = data_root / "deliveries" / "rdh-export"
        try:
            return write_manifest(manifest, preferred)
        except (RdhError, OSError):
            pass
    return write_manifest(manifest, Path(context.storage_root) / "exports")


def _upsert_import(
    context: Any,
    manifest: dict[str, Any],
    *,
    view_id: str,
    manifest_path: Path,
    state: str,
) -> dict[str, Any]:
    now = _now()
    dataset = manifest["dataset"]
    with contextlib.closing(context.factory.connect()) as connection:
        existing = connection.execute(
            "SELECT import_id, state FROM dbas_imports WHERE manifest_id = ?",
            (manifest["manifest_id"],),
        ).fetchone()
        if existing is not None:
            import_id = str(existing[0])
            current_state = str(existing[1])
            # 已登记/正在导入的记录不因重复导出而回退状态。
            preserved = current_state if current_state in {"REGISTERED", "IMPORTING"} else state
            connection.execute(
                "UPDATE dbas_imports SET view_id=?, manifest_path=?, state=?, "
                "dataset_id=?, dataset_name=?, mode=?, updated_at=? WHERE import_id=?",
                (
                    view_id,
                    str(manifest_path),
                    preserved,
                    dataset["dataset_id"],
                    dataset["dataset_name"],
                    manifest["import"]["mode"],
                    now,
                    import_id,
                ),
            )
            connection.commit()
            row = _get_import(context, import_id)
            assert row is not None
            return row
        import_id = f"dbas-{uuid.uuid4().hex[:16]}"
        connection.execute(
            "INSERT INTO dbas_imports(import_id, view_id, plan_id, request_id, "
            "manifest_id, manifest_path, idempotency_key, dataset_id, dataset_name, "
            "mode, state, files_total, requested_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                import_id,
                view_id,
                manifest["provenance"]["download_plan_id"],
                manifest["provenance"]["request_id"],
                manifest["manifest_id"],
                str(manifest_path),
                manifest["idempotency_key"],
                dataset["dataset_id"],
                dataset["dataset_name"],
                manifest["import"]["mode"],
                state,
                manifest["integrity"]["actual_file_count"],
                now,
                now,
            ),
        )
        connection.commit()
    row = _get_import(context, import_id)
    assert row is not None
    return row


def _update_import(context: Any, import_id: str, **fields: Any) -> None:
    allowed = {
        "state",
        "manifest_path",
        "remote_dataset_id",
        "remote_volume_id",
        "error",
        "started_at",
        "finished_at",
        "files_total",
        "files_registered",
        "files_verified",
        "files_failed",
    }
    assignments: list[str] = []
    params: list[object] = []
    attempts_delta = int(fields.pop("attempts_delta", 0))
    for key, value in fields.items():
        if key not in allowed:
            continue
        assignments.append(f"{key} = ?")
        params.append(value)
    if attempts_delta:
        assignments.append("attempts = attempts + ?")
        params.append(attempts_delta)
    assignments.append("updated_at = ?")
    params.append(_now())
    params.append(import_id)
    with contextlib.closing(context.factory.connect()) as connection:
        connection.execute(
            f"UPDATE dbas_imports SET {', '.join(assignments)} WHERE import_id = ?",
            params,
        )
        connection.commit()


def _get_import(context: Any, import_id: str) -> dict[str, Any] | None:
    with contextlib.closing(context.factory.connect()) as connection:
        row = connection.execute(
            "SELECT import_id, view_id, plan_id, request_id, manifest_id, manifest_path, "
            "dataset_id, dataset_name, mode, state, remote_dataset_id, remote_volume_id, "
            "files_total, files_registered, files_verified, files_failed, error, attempts, "
            "requested_at, started_at, finished_at, updated_at FROM dbas_imports "
            "WHERE import_id = ?",
            (import_id,),
        ).fetchone()
    return None if row is None else _row_to_dict(row)


def _row_to_dict(row: Any) -> dict[str, Any]:
    keys = (
        "import_id",
        "view_id",
        "plan_id",
        "request_id",
        "manifest_id",
        "manifest_path",
        "dataset_id",
        "dataset_name",
        "mode",
        "state",
        "remote_dataset_id",
        "remote_volume_id",
        "files_total",
        "files_registered",
        "files_verified",
        "files_failed",
        "error",
        "attempts",
        "requested_at",
        "started_at",
        "finished_at",
        "updated_at",
    )
    return {key: row[index] for index, key in enumerate(keys)}


def _map_state(result: DbasResult) -> str:
    status = (result.status or "").lower()
    if result.ok and status in {"imported", "already_imported"}:
        return "REGISTERED"
    if status == "validation_failed":
        return "NEEDS_ATTENTION"
    if status == "already_imported":
        return "REGISTERED"
    return "IMPORT_FAILED"


def _remote_fields(result: DbasResult) -> dict[str, Any]:
    payload = result.payload or {}
    return {
        "remote_dataset_id": _optional(payload.get("dataset_id"), None),
        "remote_volume_id": _optional(payload.get("volume_id"), None),
        "files_total": _int(payload.get("files_total"), 0),
        "files_registered": _int(payload.get("files_registered"), 0),
        "files_verified": _int(payload.get("files_verified"), 0),
        "files_failed": _int(payload.get("files_failed"), 0),
    }


def _error_from(result: DbasResult) -> str:
    payload = result.payload or {}
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(item) for item in errors[:5])
    warnings = payload.get("warnings")
    if isinstance(warnings, list) and warnings:
        return "; ".join(str(item) for item in warnings[:5])
    detail = result.stderr.strip() or result.stdout.strip()
    return detail[-800:] or f"DBAS exited with code {result.returncode}"


def _result(
    context: Any,
    import_id: str,
    manifest: dict[str, Any],
    manifest_path: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    return {
        "import": _get_import(context, import_id),
        "manifest": {
            "manifest_id": manifest["manifest_id"],
            "path": manifest_path,
            "integrity": manifest["integrity"],
            "files": len(manifest["files"]),
        },
        "result": result,
    }


def _publish(
    context: Any, event_type: EventType, manifest: dict[str, Any], payload: dict[str, Any]
) -> None:
    try:
        context.progress_bus().publish(
            event_type,
            plan_id=manifest["provenance"]["download_plan_id"],
            request_id=manifest["provenance"]["request_id"],
            payload=payload,
        )
    except Exception:
        return


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _optional(value: object, fallback: str | None) -> str | None:
    if value is None:
        return fallback
    text = str(value).strip()
    return text or None


def _int(value: object, fallback: int) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback
    return fallback
