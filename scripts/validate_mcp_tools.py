#!/usr/bin/env python3
"""MCP 工具契约校验（CI 门禁）：名称、schema、注解、handler 一致性。

静态检查会失败即退出码 1；它检查的是运行期 ``tools/list`` 的来源
（``TOOL_CATALOG`` / ``TOOL_ANNOTATIONS`` / ``TOOL_HANDLERS``），不是另一份副本。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from researchdatahub.interfaces.mcp.schemas.catalog import (  # noqa: E402
    TOOL_ANNOTATIONS,
    TOOL_CATALOG,
    TOOL_NAMES,
    build_tool_list,
)
from researchdatahub.interfaces.mcp.tools import TOOL_HANDLERS  # noqa: E402

_HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")


def validate() -> list[str]:
    """返回问题列表；空列表表示通过。"""
    problems: list[str] = []
    names = list(TOOL_NAMES)
    if len(set(names)) != len(names):
        problems.append("tool names are not unique")
    if set(names) != set(TOOL_HANDLERS):
        missing = sorted(set(names) - set(TOOL_HANDLERS))
        extra = sorted(set(TOOL_HANDLERS) - set(names))
        problems.append(f"catalog/handler mismatch: missing={missing} extra={extra}")
    if set(names) != set(TOOL_ANNOTATIONS):
        missing = sorted(set(names) - set(TOOL_ANNOTATIONS))
        extra = sorted(set(TOOL_ANNOTATIONS) - set(names))
        problems.append(f"catalog/annotation mismatch: missing={missing} extra={extra}")

    for spec in TOOL_CATALOG:
        if not spec.name.strip():
            problems.append("empty tool name")
        if not spec.description.strip():
            problems.append(f"{spec.name}: empty description")
        schema = spec.schema
        if schema.get("type") != "object":
            problems.append(f"{spec.name}: inputSchema.type must be 'object'")
        if schema.get("additionalProperties") is not False:
            problems.append(f"{spec.name}: additionalProperties must be false")
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            problems.append(f"{spec.name}: properties must be an object")
            properties = {}
        for required in schema.get("required", []):
            if required not in properties:
                problems.append(f"{spec.name}: required {required!r} not declared in properties")
        for prop, definition in properties.items():
            if not isinstance(definition, dict) or "type" not in definition:
                problems.append(f"{spec.name}.{prop}: missing type")
            if not isinstance(definition, dict) or not definition.get("description"):
                problems.append(f"{spec.name}.{prop}: missing description")

    for item in build_tool_list():
        annotations = item.get("annotations")
        if not isinstance(annotations, dict):
            problems.append(f"{item.get('name')}: missing annotations")
            continue
        for hint in _HINTS:
            if not isinstance(annotations.get(hint), bool):
                problems.append(f"{item.get('name')}: {hint} must be a boolean")

    return problems


def main() -> int:
    problems = validate()
    if problems:
        print(f"MCP tool contract: FAIL ({len(problems)} problem(s))", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print(
        f"MCP tool contract: PASS ({len(TOOL_CATALOG)} tools, 4 boolean annotations each)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
