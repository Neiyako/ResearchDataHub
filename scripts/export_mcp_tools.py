#!/usr/bin/env python3
"""导出 MCP 工具目录为静态 JSON（``mcp-tools.json``）。

为什么需要静态文件
------------------
``tools/list`` 是运行期事实，但静态分析器/供应链扫描器不会启动服务器。把同一份
工具目录（名称、描述、inputSchema、四个 annotations）落成仓库根目录的 JSON，
可以让扫描器在不执行代码的前提下看到**真实**工具定义；CI 用 ``--check`` 保证它
与 ``TOOL_CATALOG`` 同步，防止"文件是旧的"这种假证据。

用法::

    python scripts/export_mcp_tools.py          # 写入 mcp-tools.json
    python scripts/export_mcp_tools.py --check  # 只校验，不一致时退出码 1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from researchdatahub.interfaces.mcp.server import SERVER_NAME, list_tools_payload  # noqa: E402

MANIFEST_PATH = ROOT / "mcp-tools.json"
SCHEMA_VERSION = "1.0"


def build_manifest() -> dict[str, object]:
    """构造静态清单（确定性输出：无时间戳、无路径、按目录顺序）。"""
    tools = list_tools_payload()
    return {
        "schema_version": SCHEMA_VERSION,
        "server": SERVER_NAME,
        "tool_count": len(tools),
        "tools": tools,
    }


def render(manifest: dict[str, object]) -> str:
    """稳定的 JSON 文本（UTF-8、两空格缩进、保留中文）。"""
    return json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export the MCP tool catalog")
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify mcp-tools.json matches the catalog instead of writing it",
    )
    args = parser.parse_args(argv)

    expected = render(build_manifest())
    if args.check:
        if not MANIFEST_PATH.is_file():
            print(f"missing {MANIFEST_PATH.name}; run scripts/export_mcp_tools.py", file=sys.stderr)
            return 1
        actual = MANIFEST_PATH.read_text(encoding="utf-8")
        if actual != expected:
            print(
                f"{MANIFEST_PATH.name} is out of date; run scripts/export_mcp_tools.py",
                file=sys.stderr,
            )
            return 1
        print(f"{MANIFEST_PATH.name} is up to date")
        return 0

    MANIFEST_PATH.write_text(expected, encoding="utf-8")
    print(f"wrote {MANIFEST_PATH} ({len(build_manifest()['tools'])} tools)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
