# 科研数据源配置指南

数据源凭据与 AI Key 是两类东西：前者用于**访问数据平台**，后者用于**调用模型**。
RDH 不把它们合成一个输入框，也不假设所有平台都用同一种认证。

> 入口：侧栏「数据源」，或「凭据与连接」→ 2 · 科研数据源。

## 1. 三个状态，别混为一谈

| 层次 | 回答的问题 | RDH 怎么显示 |
| --- | --- | --- |
| 配置存在性 | `configs/sources.yaml` 里有没有这个源 | 未配置 / 已配置（未测试） |
| 连通性 | 本机能不能到达官方端点 | 连接正常 / 缓慢 / 无法连接 |
| 认证与权限 | 凭据是否有效、能否访问某个数据集 | 由真实请求与资格验证决定，**不从连通性推断** |

一句话：**能 ping 通不代表能下载**。RDH 不会因为端点可达就把数据源标成"已连接"。

## 2. NCAR RDA

* 用途：大气再分析、观测、模式输出（DS 系列数据集）。
* 认证：公开数据集无需账号；受限数据集需要注册 <https://rda.ucar.edu/> 并生成个人 API key。
* 配置：

```yaml
# configs/sources.yaml（片段）
sources:
  ncar:
    enabled: true
    credentials:
      key: env:NCAR_API_KEY   # 受限数据集才需要
```

  环境变量写在本机 shell 或 `.env`，不要提交到仓库。
* 测试：数据源页点「测试连通性」——只验证 HTTPS 可达。
* 边界：S3 / Globus / Zarr 路线尚未验证，当前只启用 HTTPS。

## 3. Copernicus CDS（ERA5 等）

* 用途：ERA5、CAMS、季节预报等哥白尼数据。
* 认证：注册 <https://cds.climate.copernicus.eu/>，接受数据集许可，在个人页生成
  `<uid>:<key>` 形式的凭据。
* 配置：

```yaml
sources:
  cds:
    enabled: true
    credentials:
      key: env:CDSAPI_KEY
      url: env:CDSAPI_URL   # 可选，缺省用官方地址
```

  同时安装可选依赖：`pip install "researchdatahub[cds]"`。
* 测试：先看配置状态，再用真实请求验证认证；是否作为首选路线由资格验证决定。
* 常见错误：只填 key 没填 uid、未接受数据集许可、账户未完成邮箱验证。

## 4. Google Earth Engine

* 状态：**本轮未接入适配器**（`NOT_IMPLEMENTED`）。RDH 不会发请求，也不会显示"已连接"。
* 官方要求：Google Cloud 项目 + 启用 Earth Engine API + Service Account / OAuth 授权 +
  EE 权限。产物是 **Export 任务**，不是普通 HTTP 文件。
* RDH 能做的：说明步骤、显示"未实现"状态；不能替用户创建 Google 账号或授予权限。
* 后续接入需要：OAuth/Service Account 流程、Export 任务轮询、产物落盘与校验。

## 5. 每次改动的验证清单

1. 「凭据与连接」页刷新，确认目标源显示为「已配置（未测试）」；
2. 点「测试连通性」，记录状态与延迟；
3. 用真实数据集做一次小请求（例如 ERA5 单变量单时次），确认认证通过；
4. 在下载中心观察任务是否进入进度流；
5. 失败时先看错误分类（认证 / 网络 / 权限 / 数据集能力），不要一律当网络问题。

## 6. 尚未实现的部分（如实说明）

* 在界面里直接录入数据源凭据并加密保存——目前凭据仍通过 `configs/sources.yaml`
  的 `env:` 引用，由操作系统环境提供；
* GEE 授权流程与适配器；
* 单个数据集的权限探测 UI（当前由路线资格验证在计划阶段完成）。
