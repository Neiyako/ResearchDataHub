"""RDH 的版本矩阵：Agent 必须能判断本地知识是否过期。

为什么集中定义
--------------
版本号散落在包元数据、MCP 信封、Skill frontmatter、Profile/Policy schema 中。Agent
需要一次性看到全部版本并做兼容判断，因此这里提供**唯一**的汇总点；各子系统仍持有自己
的权威常量，本模块只做汇聚，不复制它们的语义。

``mcp_envelope`` 不直接从 ``interfaces.mcp.errors`` 导入：那是接口层，本包不应反向依赖。
两者的一致性由单测守护（``tests/unit/test_agent/test_versions.py``）。
"""

from __future__ import annotations

from typing import Final

from researchdatahub import __version__
from researchdatahub.core.models import MODELS_VERSION

__all__ = [
    "API_VERSION",
    "BOOTSTRAP_VERSION",
    "CAPABILITY_REGISTRY_VERSION",
    "INSTRUCTIONS_VERSION",
    "MCP_TOOL_SCHEMA_VERSION",
    "POLICY_SCHEMA_VERSION",
    "PROFILE_SCHEMA_VERSION",
    "SKILLS_PACKAGE_VERSION",
    "version_matrix",
]

API_VERSION: Final[str] = "v1"
"""对外逻辑 API 版本（CLI/MCP 共享同一套 service 语义）。"""

MCP_TOOL_SCHEMA_VERSION: Final[str] = "1.0"
"""MCP 返回信封与工具 schema 的版本；须与 ``interfaces.mcp.errors.ENVELOPE_SCHEMA_VERSION`` 一致。"""

BOOTSTRAP_VERSION: Final[str] = "1"
"""Bootstrap 响应结构的版本。结构破坏性变更时递增。"""

SKILLS_PACKAGE_VERSION: Final[str] = "1"
"""规范 Skills 包的版本（repo ``skills/`` 目录整体）。"""

PROFILE_SCHEMA_VERSION: Final[str] = "1"
"""Scientific Profile 的 schema 版本。"""

POLICY_SCHEMA_VERSION: Final[str] = "1"
"""Policy Registry 的 schema 版本。"""

CAPABILITY_REGISTRY_VERSION: Final[str] = "1"
"""能力注册表（工具 / 数据源 / 存储）的版本。"""

INSTRUCTIONS_VERSION: Final[str] = "1"
"""权威操作说明的版本；Agent 可据此判断本地缓存是否过期。"""


def version_matrix() -> dict[str, str]:
    """返回全部对外版本号（键名稳定，供 Bootstrap / Manifest 直接返回）。"""
    return {
        "rdh": __version__,
        "api": API_VERSION,
        "models": MODELS_VERSION,
        "mcp_tool_schema": MCP_TOOL_SCHEMA_VERSION,
        "bootstrap": BOOTSTRAP_VERSION,
        "skills_package": SKILLS_PACKAGE_VERSION,
        "profile_schema": PROFILE_SCHEMA_VERSION,
        "policy_schema": POLICY_SCHEMA_VERSION,
        "capability_registry": CAPABILITY_REGISTRY_VERSION,
        "instructions": INSTRUCTIONS_VERSION,
    }
