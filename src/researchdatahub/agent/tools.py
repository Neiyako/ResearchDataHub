"""agent 级工具：只属于运行时、不对应业务服务的工具。

目前只有一个 ``update_todo_list``：模型用它把多步任务显式列出来，界面据此渲染
任务进度条。它不改变任何 RDH 状态，只是把计划写进当前 turn 的事件流。
"""

from __future__ import annotations

from collections.abc import Mapping

from researchdatahub.studio.llm import ToolSpec

__all__ = ["TODO_SPEC", "TODO_TOOL_NAME", "normalize_todos"]

TODO_TOOL_NAME = "update_todo_list"

_TODO_STATUSES = frozenset({"pending", "in_progress", "completed"})


TODO_SPEC = ToolSpec(
    name=TODO_TOOL_NAME,
    description=(
        "维护本次任务的待办清单。任务超过两步、或需要多次调用工具时先调用它，"
        "之后每完成一步就更新状态；用户界面会把清单显示在回答上方。"
        "只在清单内容真的变化时调用，不要每一步都重发同一份清单。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "description": "完整清单（覆盖式更新，最多 12 条）",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "一步任务，动宾短语"},
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed"],
                        },
                    },
                    "required": ["text", "status"],
                },
            }
        },
        "required": ["items"],
    },
)


def normalize_todos(arguments: Mapping[str, object]) -> list[dict[str, object]]:
    """把模型给的清单收敛成稳定的结构；非法项直接丢弃，不抛异常。"""
    raw = arguments.get("items")
    items: list[dict[str, object]] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, Mapping):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        status = str(entry.get("status") or "pending")
        items.append(
            {
                "text": text[:160],
                "status": status if status in _TODO_STATUSES else "pending",
            }
        )
        if len(items) >= 12:
            break
    return items
