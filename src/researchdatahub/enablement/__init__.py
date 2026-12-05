"""Agent Enablement 层：让外部 Agent 用一次 Bootstrap 理解 RDH。

本包只做**只读的自我描述与知识装配**，不执行下载、不修改任务状态。执行动作仍由
``interfaces.mcp`` / ``api`` / ``cli`` 调用各自领域的 service 完成（ADR-0009）。

与 ``researchdatahub.agent`` 的区别
-----------------------------------
``agent`` 是 Studio 内置聊天 Agent 的 turn/step 运行时；本包是面向**外部客户端**
的 Enablement 层（Bootstrap / Skills / Profiles / Policies / Capability）。两者
互不依赖，避免把聊天状态机塞进对外协议。
"""

from __future__ import annotations

from researchdatahub.enablement.bootstrap import build_bootstrap
from researchdatahub.enablement.compatibility import compatibility_matrix
from researchdatahub.enablement.environment import inspect_environment
from researchdatahub.enablement.manifest import build_manifest
from researchdatahub.enablement.runtime import AgentRuntime
from researchdatahub.enablement.service import (
    bootstrap,
    compatibility,
    environment,
    health,
    instructions,
    manifest,
    skill_detail,
    skills_list,
)
from researchdatahub.enablement.skills import get_skill, list_skills
from researchdatahub.enablement.versions import version_matrix

__all__ = [
    "AgentRuntime",
    "bootstrap",
    "build_bootstrap",
    "build_manifest",
    "compatibility",
    "compatibility_matrix",
    "environment",
    "get_skill",
    "health",
    "inspect_environment",
    "instructions",
    "list_skills",
    "manifest",
    "skill_detail",
    "skills_list",
    "version_matrix",
]
