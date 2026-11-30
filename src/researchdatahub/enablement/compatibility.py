"""客户端兼容矩阵：只写有证据的结论。

状态口径
--------
* ``SUPPORTED``：本仓库有代码/测试持续验证；
* ``DOCUMENTED``：上游文档明确支持，但本仓库未做真实连接测试；
* ``NOT_VERIFIED``：没有足够证据，不接受"应该可以"；
* ``NOT_SUPPORTED``：已知不支持。

本轮**没有**对任何外部客户端做真实连接测试，因此 ``live_connection`` 一律
``NOT_VERIFIED``；不要把它读成"已验证可用"。
"""

from __future__ import annotations

from typing import Any, Final

__all__ = ["compatibility_matrix"]

_AS_OF: Final[str] = "2026-11-30"


def compatibility_matrix() -> dict[str, Any]:
    """返回客户端 × 能力矩阵与协议版本。"""
    skills_format = "Agent Skills (name + description + metadata)"
    return {
        "as_of": _AS_OF,
        "protocols": {
            "mcp_sdk": "mcp>=1.2 (lowlevel Server, stdio)",
            "envelope_schema": "1.0",
            "bootstrap": "1",
            "api": "v1 (FastAPI, /api)",
        },
        "clients": {
            "claude-code": {
                "mcp": {"transport": "stdio", "status": "DOCUMENTED"},
                "skills": {"format": skills_format, "status": "SUPPORTED"},
                "auto_config": {
                    "status": "SUPPORTED",
                    "how": "scripts/install_skills.sh --claude-only; claude mcp add ...",
                },
                "live_connection": {
                    "status": "NOT_VERIFIED",
                    "reason": "no live test in this build",
                },
            },
            "codex": {
                "mcp": {"transport": "stdio", "status": "DOCUMENTED"},
                "skills": {"format": skills_format, "status": "SUPPORTED"},
                "auto_config": {
                    "status": "SUPPORTED",
                    "how": "scripts/install_skills.sh --codex-only; codex mcp add ...",
                },
                "live_connection": {
                    "status": "NOT_VERIFIED",
                    "reason": "no live test in this build",
                },
            },
            "opencode": {
                "mcp": {"transport": "stdio", "status": "DOCUMENTED"},
                "skills": {
                    "format": "not a standard skill directory",
                    "status": "NOT_VERIFIED",
                    "how": "paste rdh_agent_instructions into the client's instruction file",
                },
                "auto_config": {"status": "NOT_SUPPORTED", "how": "manual configuration"},
                "live_connection": {
                    "status": "NOT_VERIFIED",
                    "reason": "no live test in this build",
                },
            },
            "dsh": {
                "mcp": {"transport": "stdio", "status": "DOCUMENTED"},
                "skills": {
                    "format": "Agent Skills compatible layer",
                    "status": "NOT_VERIFIED",
                    "how": "install the same SKILL.md files into the DSH skills directory",
                },
                "auto_config": {"status": "NOT_SUPPORTED", "how": "manual configuration"},
                "live_connection": {
                    "status": "NOT_VERIFIED",
                    "reason": "no live test in this build",
                },
            },
        },
        "notes": (
            "MCP tool names are snake_case for protocol compatibility; logical dotted names "
            "are exposed in the manifest."
        ),
    }
