"""工具目录：全部工具的元数据（名称 / 描述 / schema / 副作用等级）。

副作用等级是给外部 Agent 的**能力声明**，不是注释：

* ``read_only``：无副作用，可任意调用、可并行；
* ``computes``：只读且只做计算（规划/估算），不落库；
* ``mutates_state``：写 Manifest / SQLite / 文件系统，需先确认前置条件；
* ``requires_approval``：必须携带 ``create_execution_plan`` 生成的审批令牌才能执行。

``mcp.types.ToolAnnotations`` 的 ``read_only_hint`` / ``destructive_hint`` 由本模块推导，
因此 Agent 在两处看到一致的结论（``tools/list`` 的 annotations 与描述文字）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final

from researchdatahub.interfaces.mcp.schemas import specs

__all__ = [
    "TOOL_ANNOTATIONS",
    "TOOL_CATALOG",
    "TOOL_NAMES",
    "SideEffect",
    "ToolAnnotations",
    "ToolSpec",
    "build_tool_list",
    "tool_names_by_side_effect",
]


class SideEffect(StrEnum):
    """工具对系统状态的影响等级。"""

    READ_ONLY = "read_only"
    COMPUTES = "computes"
    MUTATES_STATE = "mutates_state"
    REQUIRES_APPROVAL = "requires_approval"


@dataclass(frozen=True)
class ToolAnnotations:
    """MCP ``ToolAnnotations`` 的四个布尔提示（逐工具显式声明）。

    取值依据是 handler 的**真实行为**，不是副作用等级的同义反复：

    * ``read_only``：调用是否只读（不写本地状态、不入队）；
    * ``destructive``：是否可能破坏既有数据/进行中的工作（取消任务属于此类）；
    * ``idempotent``：用相同参数重复调用是否不再产生额外副作用；
    * ``open_world``：是否会访问外部系统（网络/远端作业/外部进程），
      即使默认参数不触发、只要能力存在就为 ``True``。
    """

    read_only: bool
    destructive: bool
    idempotent: bool
    open_world: bool


#: 逐工具注解真值表。键集合必须与 ``TOOL_NAMES`` 完全一致（单测守护）。
#:
#: 几个容易写错的真实行为：
#:
#: * ``estimate_acquisition`` / ``create_execution_plan`` / ``rdh_plan_validate``
#:   会调用 ``adapter.discover_assets()``，对 CDS 意味着一次远端检索提交，因此
#:   ``open_world=True``；
#: * ``search_datasets`` 只读本地配置，``open_world=False``；
#: * ``cancel_task`` 会终止进行中的下载（破坏既有工作），``destructive=True``；
#: * ``submit_acquisition`` 重复提交返回既有任务组、不重复入队，``idempotent=True``；
#: * 各 ``*_create`` / ``*_update`` 每次产生新版本，``idempotent=False``；
#: * ``get_manifest`` 可写新文件但拒绝覆盖，属于附加写入，``destructive=False``。
TOOL_ANNOTATIONS: Final[Mapping[str, ToolAnnotations]] = MappingProxyType(
    {
        # 本地只读 / 计算
        "search_datasets": ToolAnnotations(True, False, True, False),
        "inspect_dataset": ToolAnnotations(True, False, True, False),
        "compare_datasets": ToolAnnotations(True, False, True, False),
        "get_provider_capabilities": ToolAnnotations(True, False, True, False),
        "get_environment_requirements": ToolAnnotations(True, False, True, False),
        "validate_request": ToolAnnotations(True, False, True, False),
        "get_execution_plan": ToolAnnotations(True, False, True, False),
        "get_task_status": ToolAnnotations(True, False, True, False),
        "list_workers": ToolAnnotations(True, False, True, False),
        "verify_dataset": ToolAnnotations(True, False, True, False),
        "recall_workspace_memory": ToolAnnotations(True, False, True, False),
        "rdh_agent_bootstrap": ToolAnnotations(True, False, True, False),
        "rdh_agent_manifest": ToolAnnotations(True, False, True, False),
        "rdh_agent_instructions": ToolAnnotations(True, False, True, False),
        "rdh_agent_skills_list": ToolAnnotations(True, False, True, False),
        "rdh_agent_skills_get": ToolAnnotations(True, False, True, False),
        "rdh_agent_environment": ToolAnnotations(True, False, True, False),
        "rdh_agent_compatibility": ToolAnnotations(True, False, True, False),
        "rdh_agent_health": ToolAnnotations(True, False, True, False),
        "rdh_profile_search": ToolAnnotations(True, False, True, False),
        "rdh_profile_inspect": ToolAnnotations(True, False, True, False),
        "rdh_profile_validate": ToolAnnotations(True, False, True, False),
        "rdh_profile_version": ToolAnnotations(True, False, True, False),
        "rdh_research_resolve": ToolAnnotations(True, False, True, False),
        "rdh_research_validate": ToolAnnotations(True, False, True, False),
        "rdh_research_inspect": ToolAnnotations(True, False, True, False),
        "rdh_research_update": ToolAnnotations(True, False, True, False),
        "rdh_policy_list": ToolAnnotations(True, False, True, False),
        "rdh_policy_inspect": ToolAnnotations(True, False, True, False),
        "rdh_policy_evaluate": ToolAnnotations(True, False, True, False),
        # 会访问外部系统的只读探测
        "check_environment": ToolAnnotations(True, False, True, True),
        "validate_environment": ToolAnnotations(True, False, True, True),
        "get_route_status": ToolAnnotations(True, False, True, True),
        # planner 的 discover_assets 在 CDS 上会提交远端检索作业：不写本地状态
        # （readOnly=true），但会消耗远端配额且重复调用会再次提交（idempotent=false）。
        "estimate_acquisition": ToolAnnotations(True, False, False, True),
        "rdh_plan_validate": ToolAnnotations(True, False, False, True),
        # 写本地状态
        "create_execution_plan": ToolAnnotations(False, False, False, True),
        # 入队会 supersede 同签名旧计划的未执行任务 → destructive。
        # 重复调用在修复后不再派发后台执行，因此保持幂等。
        "submit_acquisition": ToolAnnotations(False, True, True, True),
        "cancel_task": ToolAnnotations(False, True, True, False),
        "get_manifest": ToolAnnotations(False, False, True, False),
        "remember_workspace_memory": ToolAnnotations(False, False, True, False),
        "rdh_profile_create": ToolAnnotations(False, False, False, False),
        "rdh_profile_update": ToolAnnotations(False, False, False, False),
    }
)


@dataclass(frozen=True)
class ToolSpec:
    """一个 MCP 工具的静态声明。"""

    name: str
    description: str
    schema: Mapping[str, Any]
    side_effect: SideEffect

    @property
    def annotations(self) -> ToolAnnotations:
        """该工具的注解真值（见 :data:`TOOL_ANNOTATIONS`）。"""
        return TOOL_ANNOTATIONS[self.name]

    @property
    def read_only(self) -> bool:
        """是否只读（来自注解真值表）。"""
        return self.annotations.read_only

    @property
    def destructive(self) -> bool:
        """是否可能破坏既有数据（来自注解真值表）。"""
        return self.annotations.destructive

    @property
    def argument_names(self) -> tuple[str, ...]:
        """Schema 声明的参数名（用于顶层未知字段拒绝）。"""
        properties = self.schema.get("properties")
        if not isinstance(properties, Mapping):
            return ()
        return tuple(str(key) for key in properties)


TOOL_CATALOG: Final[tuple[ToolSpec, ...]] = (
    ToolSpec(
        name="search_datasets",
        description=(
            "按关键词/变量/Provider 搜索当前配置中**已声明**的逻辑数据集。"
            "只读，返回 provider、dataset_id、可访问路线与已实现状态；不访问远端。"
        ),
        schema=specs.SEARCH_DATASETS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="inspect_dataset",
        description=(
            "查看单个逻辑数据集的详情：哪些 Provider 提供、可用访问路线、"
            "该 Provider 的适配器能力边界（verified/unverified）。"
        ),
        schema=specs.INSPECT_DATASET_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="compare_datasets",
        description="按指定维度比较 2–8 个逻辑数据集（变量/时间覆盖/空间范围/垂直层/Provider）。",
        schema=specs.COMPARE_DATASETS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="get_provider_capabilities",
        description=(
            "列出数据源适配器的能力边界：可用路线、已验证/未验证能力、"
            "缺失依赖与缺失凭证**名称**（绝不返回凭证值）。"
        ),
        schema=specs.GET_PROVIDER_CAPABILITIES_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="get_environment_requirements",
        description=(
            "查询某 Provider 的环境要求（Python 依赖/凭据引用/网络端点）。"
            "依赖 researchdatahub.environment 包；该包不可用时返回结构化 not_available。"
        ),
        schema=specs.GET_ENVIRONMENT_REQUIREMENTS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="check_environment",
        description=(
            "**真实探测**当前机器是否满足某 Provider 的执行前提（依赖可导入/凭据存在/"
            "端点可达/磁盘充足）。会发起网络请求，但不下载数据。"
        ),
        schema=specs.CHECK_ENVIRONMENT_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="validate_environment",
        description=(
            "判断某 Provider 现在能否真正执行采集：把 check_environment 的结果折叠成"
            "可用/不可用 + 阻断原因列表。不执行任何采集。"
        ),
        schema=specs.VALIDATE_ENVIRONMENT_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="validate_request",
        description=(
            "校验数据需求（支持分段格式与扁平 DatasetRequest 格式），返回规范化后的需求、"
            "警告与可满足性预判。不落库、不访问远端。"
        ),
        schema=specs.VALIDATE_REQUEST_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="estimate_acquisition",
        description=(
            "估算采集规模：任务数、按源分布、按拆分粒度的明细、文件字节总量。"
            "只调用 planner 计算、不落库；但会触发数据源的 discover_assets，"
            "CDS 上这意味着提交并等待一个远端作业（不是纯本地只读操作）。"
        ),
        schema=specs.ESTIMATE_ACQUISITION_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="create_execution_plan",
        description=(
            "生成并**落库**执行计划（requests + plans + tasks 同库），返回 plan_id、任务清单"
            "与一次性 approval_token。没有令牌无法执行，这是设计上的两阶段确认。"
        ),
        schema=specs.CREATE_EXECUTION_PLAN_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    ToolSpec(
        name="get_execution_plan",
        description="按 plan_id 读取已落库的计划、任务状态与审批状态（SQLite 读取，跨会话可查）。",
        schema=specs.GET_EXECUTION_PLAN_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="submit_acquisition",
        description=(
            "**执行**已审批的计划：校验 approval_token（HMAC 签名 + 计划指纹 + 未过期 + 未使用），"
            "通过后把任务推进到 QUEUED；带 max_workers 时同步执行。"
            "令牌无效时不做任何副作用。同一 plan 重复提交返回既有任务组，不重复入队、不再次派发。"
        ),
        schema=specs.SUBMIT_ACQUISITION_SCHEMA,
        side_effect=SideEffect.REQUIRES_APPROVAL,
    ),
    ToolSpec(
        name="get_task_status",
        description=(
            "批量查询任务状态：状态、尝试次数、租约/心跳、最近事件、文件数与最新校验结论。"
            "全部从 SQLite 读取，不依赖服务进程内存。"
        ),
        schema=specs.GET_TASK_STATUS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="cancel_task",
        description=(
            "取消任务（任意非终态 → CANCELLED，经状态机与乐观并发）。"
            "终态任务不会被改写，逐条返回 skipped 与原因。"
        ),
        schema=specs.CANCEL_TASK_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    ToolSpec(
        name="list_workers",
        description=(
            "列出分布式 worker 及其健康状态与能力。依赖 researchdatahub.network 包；"
            "该包不可用时返回结构化 not_available（不伪造 worker 列表）。"
        ),
        schema=specs.LIST_WORKERS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="get_route_status",
        description=(
            "列出数据源可用的访问路线（https/s3/cds_api/...）及其可用性与不可用原因；"
            "probe=true 时对端点发起真实 HEAD 探测。"
        ),
        schema=specs.GET_ROUTE_STATUS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="verify_dataset",
        description=(
            "逐文件校验完整性：调用 IntegrityChecker 做字节/格式检查，并用交付清单核对"
            "大小与 SHA-256。**未验证（skipped/unknown）绝不标记为通过**。"
        ),
        schema=specs.VERIFY_DATASET_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="get_manifest",
        description=(
            "返回交付清单（文件路径/大小/sha256/provider/worker/route/校验结论/manifest 路径）。"
            "可选写 JSON 到 output_path；目标已存在时返回 conflict，不覆盖。"
        ),
        schema=specs.GET_MANIFEST_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    # ------------------------------------------------------------------ #
    # Agent Enablement：Bootstrap / Skills / 环境 / 兼容性
    # ------------------------------------------------------------------ #
    # 工作区记忆：开始任务前检索、结束后复盘（issue：agent 使用要求）
    ToolSpec(
        name="recall_workspace_memory",
        description=(
            "检索本工作区历史经验：失败原因、规避方式与已完成任务的最优路径。"
            "开始任何多步任务前先调用；记忆是历史主张，套用前用当前工具结果复核。"
        ),
        schema=specs.RECALL_WORKSPACE_MEMORY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="remember_workspace_memory",
        description=(
            "记录本次任务的经验（成功/失败）供以后复用。任务结束后必须调用："
            "失败写错误现象、原因与规避方式；成功写最短路径与验证证据。禁止写入凭据。"
        ),
        schema=specs.REMEMBER_WORKSPACE_MEMORY_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    ToolSpec(
        name="rdh_agent_bootstrap",
        description=(
            "**新连接 Agent 的第一个调用**：一次性返回版本、工具分组、Skills、Profile/Policy "
            "摘要、环境就绪度与下一步动作。紧凑、只读，不返回数据库内容或凭据。"
        ),
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_manifest",
        description=(
            "返回完整机器可读清单：工具分组与逻辑名、Skills、Profiles、Policies、环境、"
            "兼容矩阵与安全边界。比 Bootstrap 大，仅在需要时调用。"
        ),
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_instructions",
        description="返回权威操作说明（compact/detailed）；内含实测硬规则与派发即停纪律。",
        schema=specs.RDH_AGENT_INSTRUCTIONS_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_skills_list",
        description="列出规范 Skill 的摘要（名称/版本/触发条件/依赖），不含正文。",
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_skills_get",
        description="按名称读取一个 Skill 的完整正文；名称不存在返回 not_found。",
        schema=specs.RDH_AGENT_SKILLS_GET_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_environment",
        description=(
            "返回实际运行环境：包版本/路径/安装形态、DB schema、数据源配置（只报凭证名称）、"
            "存储空间、DBAS 状态。不发起网络请求。"
        ),
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_compatibility",
        description="返回客户端/协议兼容矩阵；未做真实连接测试的项明确标记 NOT_VERIFIED。",
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_agent_health",
        description=(
            "诊断 Agent 集成就绪度（包/DB/存储/Skills/Profile/Policy/源/DBAS），"
            "逐项 PASS/WARN/FAIL/NOT_RUN。"
        ),
        schema=specs.AGENT_EMPTY_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    # ------------------------------------------------------------------ #
    # Scientific Profiles
    # ------------------------------------------------------------------ #
    ToolSpec(
        name="rdh_profile_search",
        description="搜索可复用的 Scientific Profile（变量/区域/数据集），返回证据与匹配理由。",
        schema=specs.RDH_PROFILE_SEARCH_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_profile_inspect",
        description="读取 Profile 全文、版本历史与 stale 状态；不返回任何凭据。",
        schema=specs.RDH_PROFILE_INSPECT_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_profile_create",
        description=(
            "创建 Profile 新版本（默认 draft，且 ACTIVE/VERIFIED 规则由模型强制）。"
            "创建不会自动把值标成已验证。"
        ),
        schema=specs.RDH_PROFILE_CREATE_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    ToolSpec(
        name="rdh_profile_update",
        description="以新版本落库顶层字段补丁；expected_version 不一致时拒绝并发覆盖。",
        schema=specs.RDH_PROFILE_UPDATE_SCHEMA,
        side_effect=SideEffect.MUTATES_STATE,
    ),
    ToolSpec(
        name="rdh_profile_validate",
        description="校验 Profile 与当前数据源/Policy 的一致性；返回 PASS/WARN/FAIL/UNKNOWN。",
        schema=specs.RDH_PROFILE_VALIDATE_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_profile_version",
        description="返回 Profile 的版本时间线。",
        schema=specs.RDH_PROFILE_VERSION_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    # ------------------------------------------------------------------ #
    # Research requirement resolution
    # ------------------------------------------------------------------ #
    ToolSpec(
        name="rdh_research_resolve",
        description=(
            "把自然语言/显式参数解析成结构化研究需求：复用 Profile 的变量、区域经纬度、"
            "分辨率与垂直层；缺失项进入 missing，不猜。**不落库、不下载**。"
        ),
        schema=specs.RDH_RESEARCH_RESOLVE_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="rdh_research_validate",
        description="校验解析结果：必填项、冲突与未验证项；不落库。",
        schema=specs.RDH_RESEARCH_VALIDATE_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="rdh_research_inspect",
        description="查看解析结果与候选 Profile（同 resolve，附更完整的匹配信息）。",
        schema=specs.RDH_RESEARCH_INSPECT_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="rdh_research_update",
        description="用当前任务的显式 overrides 重新解析（无状态；不修改 Profile）。",
        schema=specs.RDH_RESEARCH_UPDATE_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    # ------------------------------------------------------------------ #
    # Policies
    # ------------------------------------------------------------------ #
    ToolSpec(
        name="rdh_policy_list",
        description="列出有效 Policy（可按 source/dataset/scope 过滤）及其证据与版本指纹。",
        schema=specs.RDH_POLICY_LIST_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_policy_inspect",
        description="读取单条 Policy 的硬约束、软建议与证据。",
        schema=specs.RDH_POLICY_INSPECT_SCHEMA,
        side_effect=SideEffect.READ_ONLY,
    ),
    ToolSpec(
        name="rdh_policy_evaluate",
        description=(
            "对给定计划事实求值：窗口/并发/字段数/任务数/probe 的硬违规与软建议。"
            "只计算，不落库、不下载。"
        ),
        schema=specs.RDH_POLICY_EVALUATE_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
    ToolSpec(
        name="rdh_plan_validate",
        description=(
            "预检：加载需求 → 生成计划（不落库）→ 执行 Policy 校验，返回计划摘要与 violations。"
            "生成计划会触发 discover_assets（CDS 为远端作业）；"
            "违规时 create_execution_plan 会拒绝落库。"
        ),
        schema=specs.RDH_PLAN_VALIDATE_SCHEMA,
        side_effect=SideEffect.COMPUTES,
    ),
)

TOOL_NAMES: Final[tuple[str, ...]] = tuple(spec.name for spec in TOOL_CATALOG)
"""全部工具名（顺序即 ``tools/list`` 的返回顺序，便于人类阅读）。"""

_CATALOG_BY_NAME: Final[dict[str, ToolSpec]] = {spec.name: spec for spec in TOOL_CATALOG}


def spec_for(name: str) -> ToolSpec | None:
    """按名称查工具声明；未知工具返回 ``None``。"""
    return _CATALOG_BY_NAME.get(name)


def tool_names_by_side_effect(effect: SideEffect) -> tuple[str, ...]:
    """某个副作用等级下的全部工具名（文档与测试用）。"""
    return tuple(spec.name for spec in TOOL_CATALOG if spec.side_effect is effect)


def build_tool_list() -> list[dict[str, Any]]:
    """构造 ``tools/list`` 的返回内容（纯字典，避免接口层 import MCP SDK）。

    字典字段名与 MCP 规范的 ``Tool`` 对象一致（``name`` / ``description`` / ``inputSchema`` /
    ``annotations``），由 ``server.py`` 转成 SDK 类型。
    """
    result: list[dict[str, Any]] = []
    for spec in TOOL_CATALOG:
        annotations = spec.annotations
        result.append(
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": dict(spec.schema),
                "annotations": {
                    "title": spec.name,
                    "readOnlyHint": annotations.read_only,
                    "destructiveHint": annotations.destructive,
                    "idempotentHint": annotations.idempotent,
                    "openWorldHint": annotations.open_world,
                },
            }
        )
    return result
