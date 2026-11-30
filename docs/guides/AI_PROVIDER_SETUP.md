# AI 服务商配置指南（新手向）

你只需要三样东西：**服务商名称**、**一个 API Key**、**网络能访问该服务**。
Base URL、协议、超时这些默认不用管；只有用中转站或自建兼容服务时才需要打开「高级设置」。

> 入口：侧栏「凭据与连接」→ 1 · AI 服务 → 开始配置。
> 也可以在首次启动向导的「配置 AI」一步里完成。

## 1. 通用流程

1. 选择服务商；
2. 点开官方控制台链接，登录并创建 API Key；
3. 复制 Key，粘贴到 RDH；
4. 点「测试连接并获取模型」；
5. 从返回的模型列表里选一个默认模型；
6. 保存。密钥只写入本机后端。

测试连接做的是：用你的 Key 调用服务商的模型列表接口。它验证 **Key 有效、端点可达**；
是否能对话、是否支持工具调用属于能力验证，见第 4 节。

## 2. 各服务商入口

以下地址在 `studio/ai_providers.yaml` 中维护，目录记录的核对日期为 2026-11-29。

| 服务商 | 获取 Key | 官方文档 | 默认协议 |
| --- | --- | --- | --- |
| DeepSeek | <https://platform.deepseek.com/api_keys> | <https://api-docs.deepseek.com/> | OpenAI 兼容 |
| OpenAI | <https://platform.openai.com/api-keys> | <https://platform.openai.com/docs/api-reference> | OpenAI 兼容 |
| Anthropic | <https://console.anthropic.com/settings/keys> | <https://docs.anthropic.com/en/api/models-list> | Anthropic 兼容 |
| 智谱 GLM | <https://bigmodel.cn/usercenter/proj-mgmt/apikeys> | <https://docs.bigmodel.cn/cn/guide/start/model-overview> | OpenAI 兼容 |
| Moonshot Kimi | <https://platform.moonshot.cn/console/api-keys> | <https://platform.moonshot.cn/docs/api/chat> | OpenAI 兼容 |
| 阿里云百炼 | <https://bailian.console.aliyun.com/model/settings/api-key> | <https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope> | OpenAI 兼容 |
| SiliconFlow | <https://cloud.siliconflow.cn/account/ak> | <https://docs.siliconflow.cn/> | OpenAI 兼容 |

RDH **不预置模型 ID**：模型列表在测试连接时实时获取，避免把过期的模型名当成推荐。
如果服务商不返回模型列表，界面会让你按官方文档手填。

## 3. 安全边界

* Key 保存在系统钥匙串（可用时）或 `<ai_home>/secrets.json`（0600）；
* 浏览器只收到 `has_secret: true`，永远拿不到明文；
* 聊天记录、下载计划、日志与错误信息都不包含 Key；
* 删除或替换 Key 会同时删除旧凭据，不留残留。

详见 `docs/security/CREDENTIAL_SECURITY.md`。

## 4. 能力验证与可选功能

测试连接成功 ≠ 所有功能可用。RDH 会按能力表显示控件：

| 能力 | 支持时显示 | 不支持/未验证时 |
| --- | --- | --- |
| 工具调用 | agent 可查数据源、任务、存储 | 降级为纯对话，并在日志记录 |
| 深度思考 | 「深度思考」开关 + 思考块 | 隐藏开关；若模型仍返回推理增量，照常展示 |
| 联网搜索 / 引用 | 官方 demo 的搜索开关 | 隐藏（RDH 不代理厂商搜索接口） |
| 语音输入 / 朗读 | 麦克风与朗读按钮 | 隐藏 |
| 图片理解 | 附件内容进入上下文 | 只传文件名与文本摘录 |

## 5. 常见问题

| 提示 | 含义 | 怎么办 |
| --- | --- | --- |
| API Key 无法通过认证 | 401/403 | 确认复制完整、未被撤销、服务商选对 |
| 服务地址或模型不可用 | 404 | 检查网络与代理；换一个已验证模型 |
| 请求过于频繁 | 429 | 等一分钟，或换额度更充足的 Key |
| 账户额度不足 | 402 或余额文案 | 到服务商控制台充值 / 提高限额 |
| 请求被服务商拒绝 | 400 | 多半是模型不支持当前参数，换模型 |
| 服务商暂时不可用 | 5xx | 稍后重试或换服务商 |

## 6. 高级设置

需要时才用：自定义 Base URL（中转站）、自定义模型 ID、协议、超时、最大输出、
temperature。中转站必须兼容所选协议；RDH 只把请求转发到你填的地址，不替你验证其安全性。
