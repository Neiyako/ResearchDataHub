"""Agent Enablement 层：让外部 Agent 用一次 Bootstrap 理解 RDH。

本包只做**只读的自我描述与知识装配**，不执行下载、不修改任务状态。执行动作仍由
``interfaces.mcp`` / ``cli`` 调用各自领域的 service 完成（ADR-0009）。

模块边界
--------
* :mod:`.versions` —— 版本矩阵（包 / API / MCP / Skills / Profile / Policy）；
* :mod:`.runtime` —— 与 CLI/MCP 组合根解耦的只读运行时视图；
* :mod:`.skills` —— 规范 Skill 的发现、解析与读取；
* :mod:`.environment` —— 运行环境（数据源 / 存储 / 数据库）的如实快照；
* :mod:`.manifest` / :mod:`.bootstrap` —— 机器可读清单与紧凑初始化包；
* :mod:`.compatibility` —— 客户端兼容矩阵（只写有证据的结论）；
* :mod:`.instructions` —— 权威操作说明（从 Skills 与 Policy 派生）。
"""

from __future__ import annotations

from researchdatahub.enablement.bootstrap import build_bootstrap
from researchdatahub.enablement.compatibility import compatibility_matrix
from researchdatahub.enablement.environment import inspect_environment
from researchdatahub.enablement.manifest import build_manifest
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.enablement.skills import get_skill, list_skills
from researchdatahub.enablement.versions import version_matrix

__all__ = [
    "AgentRuntime",
    "build_bootstrap",
    "build_manifest",
    "compatibility_matrix",
    "get_skill",
    "inspect_environment",
    "list_skills",
    "version_matrix",
]
