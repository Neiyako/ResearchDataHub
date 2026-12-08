"""用户级下载任务视图：把文件级 ``tasks`` 聚合成用户能读懂的一件事。

为什么需要这一层
----------------
``tasks`` 表的一个行是**一个文件的一次传输尝试**：ERA5 一年数据会被拆成
``variable × year`` 甚至 ``variable × month`` 的几十个任务。直接把这张表渲染成列表，
用户看到的是 ``task-3f9a… / era5_clwc_201001.nc`` 这种彼此无法区分的行。

本模块不新增表、不改 Job/Request 关系，只做只读聚合：

* 分组键 = 计划来源（``requests.extensions['rdh.plan_id']``），缺失时退回
  ``tasks.plan_id``。同一份计划的所有执行尝试（可能跨多次作业）落进同一个视图。
* 标题自动生成：``产品 · 关键变量 · 时间范围``；计划原题作为 ``subtitle`` 保留。
* 状态、进度、速度、验证结论全部**派生**，不落库——派生量永远与事实库一致。

性能纪律
--------
WS 每秒推一次快照，因此这里**不做 N+1**：所有聚合都是分组 SQL，一次查询出一张
小表（按 request × state 聚合），再在内存里按视图键合并。请求数（= 计划版本数）
是几十量级，任务数是千量级，合并成本可忽略。
"""

from __future__ import annotations

import contextlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from researchdatahub.api.context import AppContext
from researchdatahub.core.redaction import redact_url

__all__ = [
    "TERMINAL",
    "DownloadView",
    "collect_views",
    "derive_title",
    "view_detail",
]

TERMINAL: Final[frozenset[str]] = frozenset(
    {"COMPLETED", "FAILED", "CANCELLED", "SKIPPED", "QUARANTINED", "SUPERSEDED"}
)

_ACTIVE: Final[frozenset[str]] = frozenset({"RUNNING", "VERIFYING"})
_WAITING: Final[frozenset[str]] = frozenset({"PENDING", "PLANNED", "QUEUED", "RETRY_WAIT"})

_STATUS_LABELS: Final[dict[str, str]] = {
    "PLANNED": "待下载",
    "QUEUED": "排队中",
    "RUNNING": "下载中",
    "PAUSED": "已暂停",
    "COMPLETED": "下载完成",
    "COMPLETED_WITH_ISSUES": "下载完成，但存在异常",
    "FAILED": "下载失败",
    "CANCELLED": "已取消",
    "SUPERSEDED": "已被新计划替代",
}


@dataclass
class _Accumulator:
    """单个视图键的聚合中间态（只在本次快照内存活）。"""

    view_id: str
    plan_id: str | None = None
    request_ids: list[str] = field(default_factory=list)
    states: dict[str, int] = field(default_factory=dict)
    sources: set[str] = field(default_factory=set)
    task_count: int = 0
    expected_bytes: int = 0
    retried_tasks: int = 0
    max_attempt: int = 0
    archived: bool = False
    created_at: str | None = None
    updated_at: str | None = None
    finished_at: str | None = None
    files_total: int = 0
    files_bytes: int = 0
    integrity: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    integrity_checked_at: str | None = None
    integrity_failures: list[str] = field(default_factory=list)
    window_bytes: int = 0


def _parse_iso(value: object) -> datetime | None:
    text = str(value) if value is not None else ""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _years(start: object, end: object) -> str:
    """把闭开时间区间压缩成 ``2010`` / ``2010–2014`` / ``2010-05–2010-10``。"""
    first, last = _parse_iso(start), _parse_iso(end)
    if first is None or last is None:
        return ""
    if first.year == last.year:
        if first.month == 1 and last.month == 1 and last.day == 1:
            return str(first.year)
        return f"{first.year}-{first.month:02d}–{last.year}-{last.month:02d}"
    return f"{first.year}–{last.year}"


def _year_month_range(start: object, end: object) -> str:
    """把闭开时间区间压成中文年月；``end`` 往前一天，避免显示成下一个月。"""
    first = _parse_iso(start)
    last = _parse_iso(end)
    if first is None:
        return ""
    if last is not None:
        last = last - timedelta(days=1)
    if last is None or last < first:
        last = first
    if last.year == first.year and last.month == first.month:
        return f"{first.year}年{first.month}月"
    return f"{first.year}年{first.month}月-{last.year}年{last.month}月"


def _region_label(metadata: dict[str, Any]) -> str:
    """把空间范围写成可读坐标，例如 ``25–40°N, 70–105°E``。"""
    spatial = metadata.get("spatial_extent")
    if not isinstance(spatial, dict):
        return ""
    try:
        west = float(spatial["west"])
        east = float(spatial["east"])
        south = float(spatial["south"])
        north = float(spatial["north"])
    except (KeyError, TypeError, ValueError):
        return ""
    return f"{south:g}–{north:g}°N, {west:g}–{east:g}°E"


def derive_title(metadata: dict[str, Any], fallback: str) -> tuple[str, str]:
    """生成用户可读标题，返回 ``(title, description)``。

    规则（第三轮 §1.2）：``Dataset/Product + 关键变量或主题 + 年份/时间范围``。
    变量超过 2 个时折叠成 ``xxx 等 N 个变量``，保证标题短且可区分；完整清单放在
    ``description`` 里，详情页可查。
    """
    product = str(metadata.get("product") or metadata.get("product_type") or "").strip()
    if not product:
        product = fallback
    extensions = metadata.get("extensions")
    if isinstance(extensions, dict):
        custom = extensions.get("rdh.title")
        if isinstance(custom, str) and custom.strip():
            return custom.strip(), ""
    raw_variables = metadata.get("variables")
    names: list[str] = []
    if isinstance(raw_variables, list):
        for item in raw_variables:
            if isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
    if len(names) > 2:
        variable_part = f"{', '.join(names[:2])} 等 {len(names)} 个变量"
    else:
        variable_part = ", ".join(names)
    coverage = metadata.get("temporal_coverage")
    period = ""
    if isinstance(coverage, dict):
        period = _year_month_range(coverage.get("start"), coverage.get("end"))
    region = _region_label(metadata)
    head = " ".join(part for part in (product, region, f"{period}数据" if period else "") if part)
    title = (head + (f"（变量：{variable_part}）" if variable_part else "")).strip() or fallback
    description_parts = []
    if fallback and fallback not in title:
        description_parts.append(fallback)
    if variable_part and variable_part != ", ".join(names):
        description_parts.append("变量：" + ", ".join(names))
    return title, "；".join(description_parts)


def _derive_status(states: dict[str, int]) -> str:
    """把状态计数折叠成用户级状态。**任何失败都不折叠成成功**（第三轮 §2.6）。"""
    if not states:
        return "PLANNED"
    if any(states.get(name, 0) for name in _ACTIVE):
        return "RUNNING"
    if any(states.get(name, 0) for name in _WAITING):
        # 全部未终态任务都被用户暂停时，显示"已暂停"而不是"排队中"。
        non_terminal = sum(count for state, count in states.items() if state not in TERMINAL)
        paused = states.get("PAUSED", 0)
        if non_terminal and paused >= non_terminal:
            return "PAUSED"
        return "QUEUED"
    if states.get("PAUSED", 0):
        return "PAUSED"
    completed = states.get("COMPLETED", 0) + states.get("SKIPPED", 0)
    problems = states.get("FAILED", 0) + states.get("QUARANTINED", 0)
    cancelled = states.get("CANCELLED", 0)
    if problems and completed:
        return "COMPLETED_WITH_ISSUES"
    if problems:
        return "FAILED"
    if cancelled and not completed:
        return "CANCELLED"
    if cancelled and completed:
        return "COMPLETED_WITH_ISSUES"
    return "COMPLETED"


@dataclass(frozen=True)
class DownloadView:
    """一份"用户任务"的只读快照。字段即前端卡片需要的全部信息。"""

    view_id: str
    title: str
    subtitle: str
    description: str
    plan_id: str | None
    request_ids: tuple[str, ...]
    dataset_id: str | None
    product: str | None
    variables: tuple[str, ...]
    temporal: dict[str, str] | None
    source_ids: tuple[str, ...]
    status: str
    status_label: str
    storage_root: str | None
    task_count: int
    counts: dict[str, int]
    total_files: int
    completed_files: int
    failed_files: int
    quarantined_files: int
    total_bytes: int
    completed_bytes: int
    expected_bytes: int
    throughput_bps: float
    integrity: dict[str, Any]
    retried_tasks: int
    max_attempt: int
    created_at: str | None
    updated_at: str | None
    finished_at: str | None
    archived: bool

    def as_dict(self) -> dict[str, Any]:
        """JSON 友好视图。"""
        return {
            "view_id": self.view_id,
            "title": self.title,
            "subtitle": self.subtitle,
            "description": self.description,
            "plan_id": self.plan_id,
            "request_ids": list(self.request_ids),
            "dataset_id": self.dataset_id,
            "product": self.product,
            "variables": list(self.variables),
            "temporal": self.temporal,
            "source_ids": list(self.source_ids),
            "status": self.status,
            "status_label": self.status_label,
            "storage_root": self.storage_root,
            "task_count": self.task_count,
            "counts": dict(self.counts),
            "total_files": self.total_files,
            "completed_files": self.completed_files,
            "failed_files": self.failed_files,
            "quarantined_files": self.quarantined_files,
            "total_bytes": self.total_bytes,
            "completed_bytes": self.completed_bytes,
            "expected_bytes": self.expected_bytes,
            "throughput_bps": self.throughput_bps,
            "integrity": self.integrity,
            "retried_tasks": self.retried_tasks,
            "max_attempt": self.max_attempt,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "archived": self.archived,
        }


def _request_index(ctx: AppContext) -> dict[str, dict[str, Any]]:
    """``request_id -> 需求负载``（用于标题、数据源、存储根）。"""
    with contextlib.closing(ctx.factory.connect()) as connection:
        rows = connection.execute("SELECT request_id, payload FROM requests").fetchall()
    index: dict[str, dict[str, Any]] = {}
    for request_id, payload in rows:
        try:
            index[str(request_id)] = json.loads(payload)
        except (TypeError, ValueError):
            continue
    return index


def _view_key(payload: dict[str, Any] | None, acquisition_plan_id: str) -> tuple[str, str | None]:
    """返回 ``(view_id, studio_plan_id)``。"""
    if payload is None:
        return acquisition_plan_id, None
    extensions = payload.get("extensions")
    if isinstance(extensions, dict):
        plan_id = extensions.get("rdh.plan_id")
        if isinstance(plan_id, str) and plan_id:
            return plan_id, plan_id
    return acquisition_plan_id, None


def collect_views(
    ctx: AppContext,
    *,
    include_archived: bool = False,
    speed_window_seconds: int = 15,
) -> list[DownloadView]:
    """聚合出全部用户级下载任务，按最近活动倒序。

    Parameters
    ----------
    include_archived:
        是否包含被"移除记录"的任务（默认不包含；详情页按 ID 仍可读取）。
    """
    since = (datetime.now(UTC) - timedelta(seconds=speed_window_seconds)).isoformat()
    requests = _request_index(ctx)
    accumulators: dict[str, _Accumulator] = {}
    request_views: dict[str, str] = {}
    archived_ids: set[str] = set()
    superseded_plan_ids: set[str] = set()

    with contextlib.closing(ctx.factory.connect()) as connection:
        archived_ids = {
            str(row[0])
            for row in connection.execute(
                "SELECT task_id FROM tasks WHERE archived_at IS NOT NULL"
            ).fetchall()
        }
        for row in connection.execute("SELECT plan_id, extensions FROM plans").fetchall():
            try:
                extensions = json.loads(row[1]) if row[1] else {}
            except (TypeError, ValueError):
                continue
            if isinstance(extensions, dict) and extensions.get("plan.superseded_by"):
                superseded_plan_ids.add(str(row[0]))
        task_rows = connection.execute(
            "SELECT t.task_id, t.plan_id, t.request_id, t.state, t.attempt, a.source_id, "
            "a.size_bytes, t.started_at, t.finished_at, t.updated_at "
            "FROM tasks AS t JOIN assets AS a ON a.asset_id = t.asset_id"
        ).fetchall()
        file_rows = connection.execute(
            "SELECT t.request_id, COUNT(*), COALESCE(SUM(f.size_bytes), 0) "
            "FROM files AS f JOIN tasks AS t ON t.task_id = f.task_id "
            "WHERE f.deleted_at IS NULL GROUP BY t.request_id"
        ).fetchall()
        integrity_rows = connection.execute(
            "SELECT t.request_id, r.status, COUNT(*), MAX(r.checked_at) "
            "FROM integrity_reports AS r JOIN tasks AS t ON t.task_id = r.task_id "
            "GROUP BY t.request_id, r.status"
        ).fetchall()
        failure_rows = connection.execute(
            "SELECT t.request_id, r.failures FROM integrity_reports AS r "
            "JOIN tasks AS t ON t.task_id = r.task_id "
            "WHERE r.status = 'failed' ORDER BY r.checked_at DESC LIMIT 200"
        ).fetchall()
        window_rows = connection.execute(
            "SELECT t.request_id, COALESCE(SUM(l.bytes_transferred), 0) "
            "FROM transfer_logs AS l JOIN tasks AS t ON t.task_id = l.task_id "
            "WHERE l.event_type = 'bytes_flushed' AND l.timestamp >= ? GROUP BY t.request_id",
            (since,),
        ).fetchall()
        target_rows = connection.execute(
            "SELECT plan_id, SUM(expected_bytes) FROM studio_storage_targets GROUP BY plan_id"
        ).fetchall()

    target_bytes = {str(row[0]): int(row[1] or 0) for row in target_rows}

    for row in task_rows:
        task_id, acquisition_plan_id, request_id, state, attempt, source_id, size_bytes = (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]),
            int(row[4]),
            str(row[5]),
            int(row[6]),
        )
        if task_id in archived_ids and not include_archived:
            continue
        if acquisition_plan_id in superseded_plan_ids and not include_archived:
            # 历史计划默认不出现在下载中心；详情页按 ID 仍可读取（issue #13）。
            continue
        payload = requests.get(request_id)
        view_id, studio_plan_id = _view_key(payload, acquisition_plan_id)
        request_views[request_id] = view_id
        accumulator = accumulators.get(view_id)
        if accumulator is None:
            accumulator = _Accumulator(view_id=view_id, plan_id=studio_plan_id)
            accumulators[view_id] = accumulator
        if request_id not in accumulator.request_ids:
            accumulator.request_ids.append(request_id)
        accumulator.states[state] = accumulator.states.get(state, 0) + 1
        accumulator.sources.add(source_id)
        accumulator.task_count += 1
        accumulator.expected_bytes += size_bytes
        accumulator.max_attempt = max(accumulator.max_attempt, attempt)
        if attempt > 0:
            accumulator.retried_tasks += 1
        if task_id in archived_ids:
            accumulator.archived = True
        for key, value in (
            ("created_at", row[7]),
            ("finished_at", row[8]),
            ("updated_at", row[9]),
        ):
            text = str(value) if value is not None else ""
            if not text:
                continue
            if key == "created_at":
                if accumulator.created_at is None or text < accumulator.created_at:
                    accumulator.created_at = text
            elif key == "finished_at":
                if accumulator.finished_at is None or text > accumulator.finished_at:
                    accumulator.finished_at = text
            else:
                if accumulator.updated_at is None or text > accumulator.updated_at:
                    accumulator.updated_at = text

    for request_id, count, size in file_rows:
        matched_view = request_views.get(str(request_id))
        accumulator = None if matched_view is None else accumulators.get(matched_view)
        if accumulator is None:
            continue
        accumulator.files_total += int(count)
        accumulator.files_bytes += int(size)

    for request_id, status, count, checked_at in integrity_rows:
        matched_view = request_views.get(str(request_id))
        accumulator = None if matched_view is None else accumulators.get(matched_view)
        if accumulator is None:
            continue
        accumulator.integrity[str(status)] += int(count)
        text = str(checked_at) if checked_at is not None else ""
        current_checked = accumulator.integrity_checked_at
        if text and (current_checked is None or text > current_checked):
            accumulator.integrity_checked_at = text

    for request_id, failures in failure_rows:
        matched_view = request_views.get(str(request_id))
        accumulator = None if matched_view is None else accumulators.get(matched_view)
        if accumulator is None:
            continue
        try:
            items = json.loads(failures) if failures else []
        except (TypeError, ValueError):
            items = []
        if isinstance(items, list):
            for item in items[:5]:
                text = str(item)
                if text and text not in accumulator.integrity_failures:
                    accumulator.integrity_failures.append(text)

    for request_id, total in window_rows:
        matched_view = request_views.get(str(request_id))
        accumulator = None if matched_view is None else accumulators.get(matched_view)
        if accumulator is None:
            continue
        accumulator.window_bytes += int(total)

    views: list[DownloadView] = []
    for view_id, accumulator in accumulators.items():
        metadata: dict[str, Any] = {}
        dataset_id: str | None = None
        storage_root: str | None = None
        temporal: dict[str, str] | None = None
        variables: tuple[str, ...] = ()
        product: str | None = None
        if accumulator.request_ids:
            payload = requests.get(accumulator.request_ids[0]) or {}
            raw_metadata = payload.get("metadata")
            if isinstance(raw_metadata, dict):
                metadata = raw_metadata
                dataset_id = str(payload.get("dataset_id") or "") or None
                product = str(raw_metadata.get("product") or "") or None
                raw_variables = raw_metadata.get("variables")
                if isinstance(raw_variables, list):
                    variables = tuple(
                        str(item.get("name"))
                        for item in raw_variables
                        if isinstance(item, dict) and item.get("name")
                    )
                coverage = raw_metadata.get("temporal_coverage")
                if isinstance(coverage, dict):
                    temporal = {
                        "start": str(coverage.get("start") or ""),
                        "end": str(coverage.get("end") or ""),
                    }
            extensions = payload.get("extensions")
            if isinstance(extensions, dict) and isinstance(extensions.get("rdh.storage_root"), str):
                storage_root = str(extensions["rdh.storage_root"])
        title, description = derive_title(metadata, dataset_id or view_id)
        expected = target_bytes.get(view_id) or accumulator.expected_bytes
        status = _derive_status(accumulator.states)
        completed_files = accumulator.states.get("COMPLETED", 0) + accumulator.states.get(
            "SKIPPED", 0
        )
        views.append(
            DownloadView(
                view_id=view_id,
                title=title,
                subtitle=view_id if view_id != title else "",
                description=description,
                plan_id=accumulator.plan_id,
                request_ids=tuple(accumulator.request_ids),
                dataset_id=dataset_id,
                product=product,
                variables=variables,
                temporal=temporal,
                source_ids=tuple(sorted(accumulator.sources)),
                status=status,
                status_label=_STATUS_LABELS.get(status, status),
                storage_root=storage_root,
                task_count=accumulator.task_count,
                counts=dict(accumulator.states),
                total_files=accumulator.files_total or accumulator.task_count,
                completed_files=completed_files,
                failed_files=accumulator.states.get("FAILED", 0),
                quarantined_files=accumulator.states.get("QUARANTINED", 0),
                total_bytes=accumulator.files_bytes or accumulator.expected_bytes,
                completed_bytes=accumulator.files_bytes,
                expected_bytes=expected,
                throughput_bps=accumulator.window_bytes / max(1, speed_window_seconds),
                integrity={
                    "passed": accumulator.integrity.get("passed", 0),
                    "failed": accumulator.integrity.get("failed", 0),
                    "skipped": accumulator.integrity.get("skipped", 0),
                    "unknown": accumulator.integrity.get("unknown", 0),
                    "checked_at": accumulator.integrity_checked_at,
                    "failures": accumulator.integrity_failures[:5],
                    "verified": accumulator.integrity.get("passed", 0),
                },
                retried_tasks=accumulator.retried_tasks,
                max_attempt=accumulator.max_attempt,
                created_at=accumulator.created_at,
                updated_at=accumulator.updated_at,
                finished_at=accumulator.finished_at,
                archived=accumulator.archived,
            )
        )
    views.sort(key=lambda item: item.updated_at or item.created_at or "", reverse=True)
    return views


def _file_state(row: Any) -> dict[str, Any]:
    return {
        "file_id": str(row[0]),
        "task_id": str(row[1]),
        "local_path": str(row[2]),
        "size_bytes": int(row[3]),
        "checksum": str(row[4]),
        "source_id": str(row[5]),
        "retrieved_at": str(row[6]),
        "deleted": row[7] is not None,
        "integrity": None,
    }


def view_detail(ctx: AppContext, view_id: str) -> dict[str, Any] | None:
    """单个用户任务的完整展开：需求、计划、存储目标、文件、验证、事件、底层请求。

    ``view_id`` 既可以是计划 ID，也可以是（未经过工作室的）采集计划 ID。
    找不到任务时返回 ``None``（调用方据此 404）。
    """
    views = collect_views(ctx, include_archived=True)
    view = next((item for item in views if item.view_id == view_id), None)
    if view is None:
        return None

    plan_payload: dict[str, Any] | None = None
    user_request: str | None = None
    targets: list[dict[str, Any]] = []
    if view.plan_id:
        try:
            plan = ctx.studio.get(view.plan_id)
        except Exception:  # 计划已被清除但任务仍在：不把详情整页打成 500
            plan = None
        if plan is not None:
            plan_payload = dict(plan.to_json_dict())
            plan_payload["selected_route"] = (
                None if plan.selected_route is None else plan.selected_route.to_json_dict()
            )
            targets = [
                {
                    "target_id": target.target_id,
                    "request_key": target.request_key,
                    "relative_dir": target.relative_dir,
                    "file_name": target.file_name,
                    "expected_bytes": target.expected_bytes,
                    "full_path": f"{plan.storage.root.rstrip('/')}/{target.relative_dir}/"
                    f"{target.file_name}",
                }
                for target in plan.storage.targets
            ]
            conversation_id = plan.ai_trace.conversation_id
            if conversation_id:
                try:
                    record = ctx.store.get_conversation(conversation_id)
                except Exception:
                    record = None
                if record is not None:
                    for message in record.messages:
                        if message.get("role") == "user" and message.get("content"):
                            user_request = str(message["content"])
                            break

    request_ids = list(view.request_ids)
    placeholders = ",".join("?" for _ in request_ids) or "''"
    with contextlib.closing(ctx.factory.connect()) as connection:
        task_rows = connection.execute(
            "SELECT t.task_id, t.state, t.attempt, t.max_attempts, t.last_error, t.worker_id, "
            "a.file_name, a.size_bytes, a.source_id, a.access_route, a.origin_uri, "
            "t.started_at, t.finished_at, t.archived_at "
            f"FROM tasks AS t JOIN assets AS a ON a.asset_id = t.asset_id "
            f"WHERE t.request_id IN ({placeholders}) "
            "ORDER BY a.source_id, a.file_name",
            request_ids,
        ).fetchall()
        file_rows = connection.execute(
            "SELECT f.file_id, f.task_id, f.local_path, f.size_bytes, f.checksum, f.source_id, "
            "f.retrieved_at, f.deleted_at FROM files AS f "
            "JOIN tasks AS t ON t.task_id = f.task_id "
            f"WHERE t.request_id IN ({placeholders}) ORDER BY f.local_path",
            request_ids,
        ).fetchall()
        report_rows = connection.execute(
            "SELECT r.report_id, r.task_id, r.file_id, r.status, r.failures, r.checked_at, "
            "r.checker_id FROM integrity_reports AS r JOIN tasks AS t ON t.task_id = r.task_id "
            f"WHERE t.request_id IN ({placeholders}) "
            "ORDER BY r.checked_at DESC LIMIT 1000",
            request_ids,
        ).fetchall()
        retry_rows = connection.execute(
            "SELECT t.task_id, l.event_type, l.message, l.metadata, l.timestamp "
            "FROM transfer_logs AS l JOIN tasks AS t ON t.task_id = l.task_id "
            f"WHERE t.request_id IN ({placeholders}) AND l.event_type IN "
            "('retry_scheduled', 'task_failed', 'quarantined', 'lease_lost_detected') "
            "ORDER BY l.timestamp DESC LIMIT 200",
            request_ids,
        ).fetchall()
        event_rows = connection.execute(
            "SELECT t.task_id, l.event_type, l.message, l.bytes_transferred, l.timestamp "
            "FROM transfer_logs AS l JOIN tasks AS t ON t.task_id = l.task_id "
            f"WHERE t.request_id IN ({placeholders}) "
            "ORDER BY l.timestamp DESC LIMIT 200",
            request_ids,
        ).fetchall()

    latest_by_file: dict[str, dict[str, Any]] = {}
    latest_by_task: dict[str, dict[str, Any]] = {}
    for row in report_rows:
        try:
            failures = json.loads(row[4]) if row[4] else []
        except (TypeError, ValueError):
            failures = []
        entry: dict[str, Any] = {
            "report_id": str(row[0]),
            "task_id": str(row[1]),
            "file_id": None if row[2] is None else str(row[2]),
            "status": str(row[3]),
            "failures": [str(item) for item in failures][:10] if isinstance(failures, list) else [],
            "checked_at": str(row[5]),
            "checker_id": str(row[6]),
        }
        if entry["file_id"]:
            latest_by_file.setdefault(entry["file_id"], entry)
        latest_by_task.setdefault(entry["task_id"], entry)

    files = []
    for row in file_rows:
        item = _file_state(row)
        item["integrity"] = latest_by_file.get(item["file_id"])
        files.append(item)

    tasks = [
        {
            "task_id": str(row[0]),
            "state": str(row[1]),
            "attempt": int(row[2]),
            "max_attempts": int(row[3]),
            "last_error": row[4],
            "worker_id": row[5],
            "file_name": str(row[6]),
            "size_bytes": int(row[7]),
            "source_id": str(row[8]),
            "access_route": str(row[9]),
            "origin_uri": redact_url(str(row[10])),
            "started_at": row[11],
            "finished_at": row[12],
            "archived": row[13] is not None,
            "integrity": latest_by_task.get(str(row[0])),
        }
        for row in task_rows
    ]

    coverage: list[dict[str, object]] = []
    if request_ids:
        from researchdatahub.integrity.coverage import request_variable_coverage

        repo = ctx.repository()
        try:
            for request_id in request_ids:
                coverage.append(request_variable_coverage(repo, request_id))
        finally:
            repo.close()

    return {
        "view": view.as_dict(),
        "user_request": user_request,
        "plan": plan_payload,
        "storage": {
            "root": view.storage_root,
            "targets": targets,
            "expected_bytes": view.expected_bytes,
        },
        "tasks": tasks,
        "files": files,
        "variable_coverage": coverage,
        "integrity_reports": list(latest_by_task.values()),
        "retries": [
            {
                "task_id": str(row[0]),
                "event_type": str(row[1]),
                "message": str(row[2]),
                "timestamp": str(row[4]),
            }
            for row in retry_rows
        ],
        "events": [
            {
                "task_id": str(row[0]),
                "event_type": str(row[1]),
                "message": str(row[2]),
                "bytes_transferred": int(row[3]),
                "timestamp": str(row[4]),
            }
            for row in event_rows
        ],
    }
