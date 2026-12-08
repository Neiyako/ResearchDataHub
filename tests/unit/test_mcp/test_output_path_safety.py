"""``get_manifest`` 输出路径的沙箱边界（MCP 工具不得向任意目录写文件）。"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from researchdatahub.interfaces.mcp.errors import MCPError
from researchdatahub.interfaces.mcp.tools.verification_tools import _resolve_output_target


def _context(root: object) -> SimpleNamespace:
    return SimpleNamespace(storage_root=root)


def test_relative_path_is_resolved_under_storage_root(tmp_path) -> None:
    target = _resolve_output_target(_context(tmp_path), "exports/delivery.json")
    assert target == (tmp_path / "exports/delivery.json").resolve()


def test_absolute_path_inside_storage_root_is_allowed(tmp_path) -> None:
    target = _resolve_output_target(_context(tmp_path), str(tmp_path / "delivery.json"))
    assert target == (tmp_path / "delivery.json").resolve()


def test_parent_traversal_is_rejected(tmp_path) -> None:
    with pytest.raises(MCPError) as excinfo:
        _resolve_output_target(_context(tmp_path), "../escape.json")
    assert excinfo.value.code == "invalid_arguments"


def test_absolute_path_outside_storage_root_is_rejected(tmp_path) -> None:
    outside = tmp_path.parent / "elsewhere.json"
    with pytest.raises(MCPError) as excinfo:
        _resolve_output_target(_context(tmp_path / "root"), str(outside))
    assert excinfo.value.code == "invalid_arguments"


@pytest.mark.skipif(os.name == "nt", reason="Windows 创建符号链接需要额外权限")
def test_symlink_escape_is_rejected(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(MCPError) as excinfo:
        _resolve_output_target(_context(root), "link/escape.json")
    assert excinfo.value.code == "invalid_arguments"
