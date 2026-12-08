"""静态工具清单（``mcp-tools.json``）与运行期目录的一致性。

静态文件是给扫描器看的证据，不是第二份事实源；本测试保证它不会悄悄过期。
"""

from __future__ import annotations

import json
from pathlib import Path

from researchdatahub.interfaces.mcp.server import SERVER_NAME, list_tools_payload

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST = REPO_ROOT / "mcp-tools.json"


def test_static_manifest_matches_runtime_catalog() -> None:
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert payload["server"] == SERVER_NAME
    assert payload["tool_count"] == 42
    assert payload["tools"] == list_tools_payload()


def test_static_manifest_annotations_are_complete_booleans() -> None:
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for tool in payload["tools"]:
        annotations = tool["annotations"]
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert isinstance(annotations[hint], bool), f"{tool['name']}.{hint}"
