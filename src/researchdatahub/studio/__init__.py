"""RDH 2.0 Planning Studio：AI 只产出**计划**，执行永远由本地确定性引擎完成。

本包与既有 ``planner``（把需求拆成可执行任务）的分层关系：

```
自然语言需求
   │  studio.conversation   多轮澄清（可选调用 AI Provider）
   ▼
DownloadPlan（studio.models）        ← 人类可审阅、可修改、可版本化
   │  studio.validator                本地 schema + 能力 + 存储校验
   ▼
PlanVersion（不可变快照）             ← 人工确认闸门
   │  studio.service.confirm
   ▼
AcquisitionPlan（core.models）        ← 既有 planner 产出的执行计划
   │  scheduler
   ▼
下载 / 校验 / 交付
```

关键不变量：

* AI 只写 :class:`~researchdatahub.studio.models.DownloadPlan`，不接触 schedsuler、传输或文件系统。
* 未通过 :func:`~researchdatahub.studio.validator.validate_plan` 的计划不得确认。
* API Key 只以引用形式出现，绝不进入计划、日志或前端响应。

实现状态见 ``docs/rdh2/`` 下的交付说明。
"""

from __future__ import annotations

__all__ = ["STUDIO_CONTRACT_VERSION"]

STUDIO_CONTRACT_VERSION = "1.0"
"""计划契约版本；与 ``core.models.MODELS_VERSION`` 独立演进。"""
