"""权威操作说明：从真实事故中提炼的、必须每次加载的规则。

为什么需要两份
--------------
``compact`` 用于 Bootstrap 后的第一次加载（约 40 行，控制上下文）；``detailed`` 用于
Agent 即将执行下载、或需要排障时。两者内容同源，不允许一份说"可以探测"、另一份说
"禁止探测"。
"""

from __future__ import annotations

from typing import Any, Final

from researchdatahub.enablement.skills import list_skills
from researchdatahub.enablement.versions import INSTRUCTIONS_VERSION

__all__ = ["instructions"]

_COMPACT: Final[str] = """RDH Agent 操作守则（v1，精简）

1. 先一次性 Bootstrap：了解版本、工具、Skills、Profile、Policy、环境；不要通读仓库。
2. 动手前确认实际运行的是哪份代码：Bootstrap 的 install_mode / package_path /
   schema_version 与预期不一致时，先停下来说明差异，不要按源码推断行为。
3. 科学参数优先复用 Profile：变量、区域经纬度、垂直层、时间分辨率。速查见
   rdh-research-intake 的变量表与区域表；表里没有就调用 rdh_research_resolve，
   仍缺的关键字段只问用户，不猜。
4. 选源只复用已有证据（Route Registry / 历史执行记录）。禁止为"选路"另跑
   curl / cdsapi 测速或基准测试（ADR-0013）；基准测试是独立的、用户显式要求的操作。
5. 不做尺寸探测：NCAR 的 HEAD 与 GET 成本相当，probe_size 默认关闭。
6. 计划必须先过 Policy 校验；确认/提交由 RDH 强制，不依赖 Agent 自觉。
   Policy 违规时按返回的 violations 修正（窗口/并发/字段数/源），不要换端点绕过。
7. 派发即停：submit/确认成功后立即结束本轮，返回 plan_id、任务组与查看入口；
   不轮询、不 sleep 等待、不自建进度页。
8. 失败归因必须有证据：分清超时、503、限流、配置冲突；没有证据就报 BLOCKED，
   不要编一个原因。
9. 不通过改配置绕过不可回退状态；失败任务用 retry / 新计划，不用改 segment_hours
   掩盖问题。
10. 结论区分 PASS / BLOCKED / NOT_VERIFIED；NOT_RUN 不等于 PASS。
11. 绝不输出凭据；不把密钥写进聊天、Skill 或日志。
12. 工作区记忆：开始前用 recall_workspace_memory 检索同类任务的失败与最优路径；
    结束后必须用 remember_workspace_memory 记录（失败写原因与规避方式，成功写最短路径
    与验证证据）。记忆是历史主张，套用前用当前工具结果复核；不写凭据。
"""

_DETAILED: Final[str] = """RDH Agent 操作守则（v1，详细）

A. 初始化
- 调用 rdh_agent_bootstrap；需要完整工具/技能清单时再调用 rdh_agent_manifest。
- 读取 rdh_agent_instructions（本文件）；按请求类型只加载需要的 Skill：
  普通操作→rdh-core；科研需求→rdh-research-intake；数据集识别→rdh-dataset-discovery；
  下载执行→rdh-data-acquisition；校验→rdh-data-validation；派发/交接→rdh-task-handoff。
- 环境不一致（包版本、install_mode、schema_version）时先报告，不继续执行。

B. 需求解析
- 先 rdh_profile_search / rdh_research_resolve 复用已知配置；Profile 的
  verification_status=draft 时必须告知用户"可复用但未验证"。
- 变量与区域速查见 rdh-research-intake；不在表内时不要猜，调用工具或问用户。
- 只问会改变科学正确性的缺失项（数据集版本、时间范围、区域、变量、输出位置）。

C. 选源与拆分（硬规则，实测 2026-11-30）
- 小区域/单月/要立即开始 → NCAR；整年/多变量/可等待/要官方权威版本 → CDS。
- 禁止为选路跑 curl/cdsapi 测速或基准测试（ADR-0013）；复用 Route Registry 与
  历史执行证据。基准测试必须由用户显式要求，并与普通采集分开。
- NCAR NCSS：单请求 ≤6 小时 × 全层（约 222 场/8 MB），并发 ≤2，默认不 probe；
  HEAD 与 GET 成本相当。
- CDS：单请求 ≤5328 场（约 6 天 × 24 时次 × 37 层，约 0.19 GB），超过即 403
  cost limits；按变量 × ≤6 天块拆分，并发 ≤2。
- 以上由 Policy Engine 在确认/提交时强制；Agent 不得通过改源名、换端点、拆成多个
  小计划或并发会话绕过。

D. 计划与审批
- 流程：validate_request → estimate_acquisition → create_execution_plan（落库+令牌）
  → 用户确认 → submit_acquisition。令牌一次性、绑定计划指纹。
- 计划必须通过 Policy 校验；违规返回结构化 violations，修正后重试，不绕过。
- 用户确认必须是真实的 RDH 审批状态/令牌，不能由 Agent 自称"用户已同意"。

E. 派发与交接
- submit 成功后返回 plan_id、任务组、查看入口；立即结束，不轮询、不等待下载完成。
- 下载与 Agent 生命周期解耦：Agent 退出、MCP 断开、浏览器关闭都不影响任务。
- 失败任务处理：先看错误码与证据；用 retry / 新建计划，不通过改配置绕过状态机。

F. 证据纪律
- 结论只用 PASS / BLOCKED / NOT_VERIFIED / NOT_RUN；不把 UNKNOWN 说成 SUPPORTED。
- 失败归因必须引用实际错误（状态码、错误码、日志行）；没有证据就报 BLOCKED。
- 不输出凭据；不在 Skill、聊天或日志里放密钥。

G. 工作区记忆（每次任务强制）
- 开始任何多步任务前：recall_workspace_memory，检索同类数据源/变量/错误码的历史经验。
- 任务结束后：remember_workspace_memory。失败记录现象、原因与规避方式；成功记录
  达成结果的最短路径与验证证据（命令、参数、耗时、校验结论）。
- 记忆是历史主张：套用前必须用当前工具结果复核；禁止写入任何凭据。
- 运行汇总会自动复盘到 storage.root/agent/workspace-memory.jsonl；Agent 的显式记录
  用于补充"为什么/怎么绕开"，两者共同构成工作区经验。
"""


def instructions(level: str = "compact", *, policy_version: str | None = None) -> dict[str, Any]:
    """返回权威操作说明。

    Parameters
    ----------
    level:
        ``compact`` 或 ``detailed``；其它值报 ``ValueError``。
    policy_version:
        当前 Policy Registry 指纹（写入返回，便于审计）。
    """
    if level not in {"compact", "detailed"}:
        raise ValueError(f"unknown instructions level {level!r}")
    text = _COMPACT if level == "compact" else _DETAILED
    return {
        "version": INSTRUCTIONS_VERSION,
        "level": level,
        "text": text,
        "policy_version": policy_version,
        "skills_referenced": [record.name for record in list_skills()],
    }
