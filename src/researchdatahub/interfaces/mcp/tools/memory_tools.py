"""工作区记忆工具：``recall_workspace_memory`` / ``remember_workspace_memory``。

外部 Agent 通过这两个工具读写同一份本地记忆；运行结束时的自动复盘也写入同一文件。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from researchdatahub.agent.workspace_memory import MEMORY_KINDS, WorkspaceMemoryStore
from researchdatahub.interfaces.mcp.context import McpContext
from researchdatahub.interfaces.mcp.errors import invalid_arguments
from researchdatahub.interfaces.mcp.schemas import (
    RECALL_WORKSPACE_MEMORY_SCHEMA,
    REMEMBER_WORKSPACE_MEMORY_SCHEMA,
    coerce_arguments,
    optional_int,
    optional_str,
    optional_str_list,
    require_str,
)

__all__ = ["recall_workspace_memory", "remember_workspace_memory"]


def _fields(schema: Mapping[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    return tuple(str(key) for key in properties) if isinstance(properties, Mapping) else ()


def recall_workspace_memory(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """检索本工作区的历史失败与最优路径。"""
    args = coerce_arguments(
        "recall_workspace_memory", arguments, _fields(RECALL_WORKSPACE_MEMORY_SCHEMA)
    )
    query = optional_str(args, "query", max_length=256)
    kind = optional_str(args, "kind", max_length=32)
    if kind is not None and kind not in MEMORY_KINDS:
        raise invalid_arguments(
            f"kind must be one of {MEMORY_KINDS}",
            detail={"field": "kind", "received": kind},
        )
    limit = optional_int(args, "limit", default=8, minimum=1, maximum=20)
    store = WorkspaceMemoryStore(context.storage_root)
    entries = store.recall(query, kind=kind, limit=limit or 8)
    return {
        "path": str(store.path),
        "count": len(entries),
        "entries": [entry.as_dict() for entry in entries],
        "policy": "记忆是历史主张；套用前用当前工具结果复核。",
    }


def remember_workspace_memory(context: McpContext, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """写入一条工作区记忆（不写凭据）。"""
    args = coerce_arguments(
        "remember_workspace_memory", arguments, _fields(REMEMBER_WORKSPACE_MEMORY_SCHEMA)
    )
    kind = require_str(args, "kind")
    if kind not in MEMORY_KINDS:
        raise invalid_arguments(
            f"kind must be one of {MEMORY_KINDS}",
            detail={"field": "kind", "received": kind},
        )
    summary = require_str(args, "summary")
    details = optional_str(args, "details", default="", max_length=4000) or ""
    task = optional_str(args, "task", default="", max_length=200) or ""
    plan_id = optional_str(args, "plan_id", max_length=128)
    tags = optional_str_list(args, "tags", max_items=32, item_max_length=64) or ()
    store = WorkspaceMemoryStore(context.storage_root)
    entry = store.record(
        kind=kind,
        task=task,
        summary=summary,
        details=details,
        tags=tags,
        plan_id=plan_id,
    )
    return {"entry": entry.as_dict(), "path": str(store.path)}
