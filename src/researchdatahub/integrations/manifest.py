"""生成 ``RDH Dataset Export Manifest``（v1）：RDH → DBAS 的只读交接契约。

这份清单回答三个问题，且只回答这三个：

1. **这是什么数据**（数据集身份 + 科学元数据）；
2. **具体有哪些文件、校验值是多少、验证是否通过**；
3. **它是怎么来的**（需求/计划/数据源/软件版本/配置快照）。

硬约束
------
* **不写敏感信息**：清单里没有 API Key、密码、Cookie；只有相对路径与哈希。
* **不以未验证文件冒充完整交付**：默认要求每个文件都有 ``PASSED`` 的完整性报告，
  否则拒绝生成（``allow_incomplete=True`` 只用于显式的人工排查场景）。
* **幂等**：``idempotency_key`` 由数据集身份 + 文件清单（路径/大小/校验值）规范化后
  计算，重复导出同一份数据得到同一个 ``manifest_id``，DBAS 可据此安全去重。
* **路径可移植**：文件用相对 ``data_root`` 的 POSIX 路径；绝对根单独放在
  ``provenance.data_root``，DBAS 可用 ``--data-root`` 覆盖。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from researchdatahub.core.errors import RdhError

__all__ = [
    "SCHEMA_VERSION",
    "build_export_manifest",
    "canonical_idempotency_key",
    "write_manifest",
]

SCHEMA_VERSION = "rdh.dataset-export/v1"


def build_export_manifest(
    context: Any,
    view_id: str,
    *,
    mode: str = "reference",
    dataset_id: str | None = None,
    volume_id: str | None = None,
    target_dir: str | None = None,
    allow_incomplete: bool = False,
) -> dict[str, Any]:
    """从用户级任务视图生成导出清单。

    Raises
    ------
    RdhError
        视图不存在、没有文件、文件逃逸 ``data_root``，或存在未通过验证的文件。
    """
    from researchdatahub.api.task_view import view_detail

    detail = view_detail(context, view_id)
    if detail is None:
        raise RdhError(
            "download view not found",
            detail={"view_id": view_id},
        )
    view = detail["view"]
    plan: dict[str, Any] = detail.get("plan") or {}
    files_payload: list[dict[str, Any]] = detail.get("files") or []
    tasks: list[dict[str, Any]] = detail.get("tasks") or []
    if not files_payload:
        raise RdhError(
            "download view has no completed files to export",
            detail={"view_id": view_id, "state": view.get("status")},
        )

    data_root_raw = detail.get("storage", {}).get("root") or context.default_data_root()
    data_root = Path(str(data_root_raw)).expanduser().resolve(strict=False)
    generated_at = datetime.now(UTC)

    dataset = _dataset_block(view, plan, dataset_id)
    files: list[dict[str, Any]] = []
    problems: list[str] = []
    for item in files_payload:
        entry, problem = _file_block(item, data_root, dataset["variables"])
        if problem:
            problems.append(problem)
        if entry is not None:
            files.append(entry)

    expected_names = {
        str(task.get("file_name") or "") for task in tasks if task.get("file_name")
    }
    expected = len(expected_names) or len(files)
    actual = len(files)
    verified = sum(1 for entry in files if entry["validation_status"] == "PASSED")
    failed = sum(1 for entry in files if entry["validation_status"] == "FAILED")
    total_bytes = sum(int(entry["size_bytes"]) for entry in files)
    status = _integrity_status(
        expected=expected,
        actual=actual,
        verified=verified,
        failed=failed,
        missing_problems=len(problems),
    )
    if (problems or status != "PASSED") and not allow_incomplete:
        raise RdhError(
            "dataset is not fully verified; refusing to export",
            detail={
                "view_id": view_id,
                "expected": expected,
                "actual": actual,
                "verified": verified,
                "failed": failed,
                "problems": problems[:20],
                "hint": "修复/重新验证失败文件，或显式允许不完整导出用于排查",
            },
        )

    source_ids = sorted({str(entry["source_id"]) for entry in files if entry.get("source_id")})
    selected_route = (plan.get("selected_route") or {}) if isinstance(plan, dict) else {}
    finished = [str(task.get("finished_at")) for task in tasks if task.get("finished_at")]
    checks = [
        str(item.get("checked_at"))
        for item in (detail.get("integrity_reports") or [])
        if item.get("checked_at")
    ]
    provenance = {
        "rdh_task_id": None,
        "download_plan_id": str(view.get("plan_id") or view_id),
        "request_id": str((view.get("request_ids") or [""])[0]),
        "source_route": (
            selected_route.get("route_id") if isinstance(selected_route, dict) else None
        ),
        "download_timestamp": max(finished) if finished else generated_at.isoformat(),
        "validation_timestamp": max(checks) if checks else generated_at.isoformat(),
        "software_version": _software_version(),
        "configuration_snapshot": {
            "plan_version": plan.get("version"),
            "checks": plan.get("checks"),
            "execution": plan.get("execution"),
            "split": plan.get("split"),
            "policy": plan.get("policy"),
        },
        "source_metadata": {
            "source_ids": source_ids,
            "access_routes": sorted(
                {str(item.get("access_route") or "") for item in files if item.get("access_route")}
            ),
        },
        "data_root": str(data_root),
    }

    integrity = {
        "expected_file_count": expected,
        "actual_file_count": actual,
        "verified_file_count": verified,
        "failed_file_count": failed,
        "total_size_bytes": total_bytes,
        "validation_summary": _validation_summary(status, verified, actual, failed, problems),
        "status": status,
    }
    import_block = {
        "mode": mode if mode in {"reference", "copy"} else "reference",
        "suggested_volume_id": volume_id
        or _slug(str(dataset["dataset_id"]) or "rdh-dataset"),
        "suggested_dataset_id": dataset_id
        or str(dataset["dataset_id"])
        or _slug(str(view.get("view_id"))),
        "target_dir": target_dir,
    }
    idempotency_key = canonical_idempotency_key(dataset, files)
    manifest = {
        "schema": SCHEMA_VERSION,
        "manifest_id": f"rdh-manifest-{idempotency_key[:16]}",
        "idempotency_key": idempotency_key,
        "generated_at": generated_at.isoformat(),
        "generator": {
            "name": "ResearchDataHub",
            "version": _software_version(),
            "software_version": _software_version(),
        },
        "dataset": dataset,
        "files": files,
        "provenance": provenance,
        "integrity": integrity,
        "import": import_block,
    }
    _assert_no_secrets(manifest)
    return manifest


def canonical_idempotency_key(dataset: dict[str, Any], files: list[dict[str, Any]]) -> str:
    """数据集身份 + 文件清单的规范化摘要（与导出时间、绝对路径无关）。"""
    identity = {
        "dataset_id": dataset.get("dataset_id"),
        "source_provider": dataset.get("source_provider"),
        "source_product": dataset.get("source_product"),
        "source_version": dataset.get("source_version"),
        "temporal": dataset.get("temporal_range"),
        "spatial": dataset.get("spatial_extent"),
        "variables": sorted(str(item.get("name")) for item in dataset.get("variables", [])),
        "files": sorted(
            [
                {
                    "relative_path": entry.get("relative_path"),
                    "size_bytes": entry.get("size_bytes"),
                    "checksum": entry.get("checksum"),
                }
                for entry in files
            ],
            key=lambda item: (
                str(item["relative_path"]),
                int(item["size_bytes"] or 0),
                str(item["checksum"]),
            ),
        ),
    }
    payload = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_manifest(manifest: dict[str, Any], directory: Path) -> Path:
    """原子写入清单文件；返回最终路径。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{manifest['manifest_id']}.json"
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=".manifest-", dir=str(directory))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, target)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise RdhError(
            "cannot write dataset export manifest",
            detail={"path": str(target), "error": str(exc)},
        ) from exc
    return target


# --------------------------------------------------------------------------- #
# 内部
# --------------------------------------------------------------------------- #
def _dataset_block(
    view: dict[str, Any], plan: dict[str, Any], dataset_id: str | None
) -> dict[str, Any]:
    variables_raw = plan.get("variables") or []
    if not variables_raw:
        variables_raw = [
            {"name": name, "units": None} for name in (view.get("variables") or ())
        ]
    variables = [
        {
            "name": str(item.get("name")),
            "units": _none_or_str(item.get("units")),
            "standard_name": _none_or_str(item.get("standard_name")),
            "long_name": _none_or_str(item.get("long_name")),
        }
        for item in variables_raw
        if isinstance(item, dict) and item.get("name")
    ]
    spatial = plan.get("spatial") or {}
    vertical = plan.get("vertical") or {"kind": "none", "levels": [], "units": None}
    temporal = plan.get("temporal") or view.get("temporal") or {"start": "", "end": ""}
    units = {
        str(item["name"]): _none_or_str(item.get("units"))
        for item in variables
    }
    return {
        "dataset_id": dataset_id
        or str(plan.get("dataset_id") or view.get("dataset_id") or view["view_id"]),
        "dataset_name": str(view.get("title") or view["view_id"]),
        "project_id": None,
        "dataset_type": str(plan.get("product_type") or "unknown"),
        "source_provider": str((view.get("source_ids") or ["unknown"])[0]),
        "source_product": str(plan.get("product") or "unknown"),
        "source_version": _none_or_str(plan.get("dataset_version")),
        "variables": variables
        or [
            {
                "name": "unknown",
                "units": None,
                "standard_name": None,
                "long_name": None,
            }
        ],
        "temporal_range": {
            "start": str(temporal.get("start") or ""),
            "end": str(temporal.get("end") or ""),
        },
        "spatial_extent": {
            "west": float(spatial.get("west", -180.0)),
            "east": float(spatial.get("east", 180.0)),
            "south": float(spatial.get("south", -90.0)),
            "north": float(spatial.get("north", 90.0)),
        },
        "spatial_resolution": spatial.get("grid_degrees"),
        "vertical_levels": {
            "kind": str(vertical.get("kind") or "none"),
            "levels": [float(level) for level in (vertical.get("levels") or [])],
            "units": _none_or_str(vertical.get("units")),
        },
        "coordinate_system": "WGS84 / regular latitude-longitude grid",
        "units": units,
        "grid_definition": {
            "west": spatial.get("west"),
            "east": spatial.get("east"),
            "south": spatial.get("south"),
            "north": spatial.get("north"),
            "grid_degrees": spatial.get("grid_degrees"),
        },
        "missing_value_definition": None,
        "time_coordinate": {
            "start": str(temporal.get("start") or ""),
            "end": str(temporal.get("end") or ""),
            "definition": str(plan.get("time_definition") or ""),
        },
        "processing_metadata": {
            "checks": plan.get("checks") or [],
            "policy": plan.get("policy"),
            "plan_version": plan.get("version"),
        },
    }


def _file_block(
    item: dict[str, Any], data_root: Path, variables: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, str | None]:
    local_raw = str(item.get("local_path") or "")
    local = Path(local_raw).expanduser()
    try:
        resolved = local.resolve(strict=False)
        relative = resolved.relative_to(data_root)
    except (OSError, ValueError):
        return None, f"file outside data_root: {local_raw}"
    relative_path = relative.as_posix()
    checksum_raw = str(item.get("checksum") or "")
    algorithm, _, digest = checksum_raw.partition(":")
    if not digest:
        digest = algorithm
        algorithm = "sha256"
    if algorithm != "sha256" or len(digest) != 64:
        return None, f"unsupported checksum for {relative_path}: {checksum_raw!r}"
    integrity = item.get("integrity") or {}
    validation = str(integrity.get("status") or "UNKNOWN").upper()
    deleted = bool(item.get("deleted"))
    size_bytes = int(item.get("size_bytes") or 0)
    if deleted or not resolved.is_file() or resolved.stat().st_size != size_bytes:
        validation = "FAILED"
    return (
        {
            "file_id": str(item.get("file_id") or ""),
            "relative_path": relative_path,
            "filename": resolved.name,
            "format": resolved.suffix.lstrip(".").lower() or "unknown",
            "size_bytes": size_bytes,
            "checksum_algorithm": "sha256",
            "checksum": digest.lower(),
            "validation_status": validation,
            "variables": [str(var["name"]) for var in variables],
            "time_range": None,
            "spatial_extent": None,
            "source_id": str(item.get("source_id") or ""),
            "access_route": str(item.get("access_route") or ""),
        },
        None,
    )


def _integrity_status(
    *, expected: int, actual: int, verified: int, failed: int, missing_problems: int
) -> str:
    if expected == 0 and actual == 0:
        return "UNKNOWN"
    if failed == 0 and missing_problems == 0 and verified == actual == expected:
        return "PASSED"
    if verified == 0 and (failed or missing_problems):
        return "FAILED"
    return "PARTIAL"


def _validation_summary(
    status: str, verified: int, actual: int, failed: int, problems: list[str]
) -> str:
    if status == "PASSED":
        return f"全部 {verified} 个文件通过完整性校验（存在性、大小、SHA-256）。"
    if status == "UNKNOWN":
        return "没有可导出的已校验文件。"
    return (
        f"{verified}/{actual} 个文件通过校验，{failed} 个失败，"
        f"{len(problems)} 个路径/校验值问题；不得视为完整交付。"
    )


def _assert_no_secrets(manifest: dict[str, Any]) -> None:
    """防御性检查：清单里出现明显凭据字段时直接失败。"""
    forbidden = {
        "api_key",
        "apikey",
        "password",
        "secret",
        "token",
        "credential",
        "authorization",
        "cookie",
        "private_key",
        "access_key",
        "secret_key",
        "signing_key",
    }

    def walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                lowered = str(key).lower()
                if lowered in forbidden:
                    raise RdhError(
                        "refusing to export manifest containing credentials",
                        detail={"field": f"{path}.{key}"},
                    )
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    walk(manifest, "$")


def _software_version() -> str:
    from researchdatahub import __version__

    return str(__version__)


def _slug(value: str) -> str:
    cleaned = "".join(
        character.lower() if character.isalnum() else "-" for character in value
    ).strip("-")
    while "--" in cleaned:
        cleaned = cleaned.replace("--", "-")
    return cleaned or "rdh-dataset"


def _none_or_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
