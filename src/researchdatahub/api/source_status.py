"""数据源隔离状态视图：每源独立的暂停 / 健康 / 熔断 / 指标 / 队列。

数据来源分两层：
* **持久层**（``source_runtime``）：暂停开关与健康标签，跨重启保持；
* **进程内**（:class:`SourceExecutionRegistry`）：熔断状态、吞吐、失败数、限流次数。

队列长度与在途任务数直接从事实库按源统计，因此刷新页面看到的永远是当前状态。
"""

from __future__ import annotations

import contextlib
from typing import Any

from researchdatahub.api.context import AppContext

__all__ = ["describe_source_status"]

_ACTIVE = ("QUEUED", "RETRY_WAIT")
_RUNNING = ("RUNNING", "VERIFYING")


def _queue_counts(ctx: AppContext) -> dict[str, dict[str, int]]:
    with contextlib.closing(ctx.factory.connect()) as connection:
        rows = connection.execute(
            "SELECT a.source_id, t.state, COUNT(*) FROM tasks AS t "
            "JOIN assets AS a ON a.asset_id = t.asset_id "
            "WHERE t.archived_at IS NULL GROUP BY a.source_id, t.state"
        ).fetchall()
    result: dict[str, dict[str, int]] = {}
    for source_id, state, count in rows:
        result.setdefault(str(source_id), {})[str(state)] = int(count)
    return result


def describe_source_status(ctx: AppContext) -> dict[str, Any]:
    """全部数据源的执行域状态（按 source_id 排序）。"""
    registry = ctx.execution_registry()
    counts = _queue_counts(ctx)
    configured: dict[str, Any] = {}
    if ctx.sources_config is not None:
        configured = dict(ctx.sources_config.sources)

    source_ids = sorted(set(counts) | set(configured))
    for source_id in source_ids:
        config = configured.get(source_id)
        rate = getattr(config, "rate_limit_per_minute", None)
        registry.ensure(source_id, rate_limit_per_minute=rate)

    items: list[dict[str, Any]] = []
    for state in registry.snapshot():
        source_id = str(state["source_id"])
        bucket = counts.get(source_id, {})
        config = configured.get(source_id)
        metrics = state.get("metrics") or {}
        in_flight = sum(bucket.get(key, 0) for key in _RUNNING)
        waiting = sum(bucket.get(key, 0) for key in _ACTIVE)
        items.append(
            {
                **state,
                "display_name": getattr(config, "display_name", source_id),
                "configured": config is not None,
                "enabled": bool(getattr(config, "enabled", False)),
                "implemented": bool(getattr(config, "implemented", False)),
                "queue_length": waiting,
                "in_flight": in_flight,
                "failed_tasks": bucket.get("FAILED", 0),
                "quarantined_tasks": bucket.get("QUARANTINED", 0),
                "completed_tasks": bucket.get("COMPLETED", 0),
                "throughput_bps": metrics.get("bytes_transferred", 0),
            }
        )
    return {
        "generated_sources": source_ids,
        "sources": items,
        "config_ready": ctx.sources_config is not None,
        "config_error": ctx.sources_error,
        # 按源隔离：某个源缺凭据时，这里只有它一条错误，其它源照常运行。
        "config_errors": dict(ctx.sources_errors),
    }
