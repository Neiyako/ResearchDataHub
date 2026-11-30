# 科研数据源配置指南

数据源凭据与 AI Key 是两类东西：前者用于**访问数据平台**，后者用于**调用模型**。
RDH 不把它们合成一个输入框，也不假设所有平台都用同一种认证。

> 入口：侧栏「数据源」，或「凭据与连接」→ 2 · 科研数据源。

## 1. 三个状态，别混为一谈

| 层次 | 回答的问题 | RDH 怎么显示 |
| --- | --- | --- |
| 配置存在性 | `configs/sources.yaml` 里有没有这个源、凭据引用是否完整 | 未配置 / 未配置（缺少凭据） / 已配置（未测试） |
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

* 状态：**适配器已实现**，访问路径为 `gee_export`。没有配置 project / Service Account 时，
  数据源页显示「未配置（缺少凭据）」，不会显示"已连接"。
* 官方要求：Google Cloud 项目 + 启用 Earth Engine API + 把项目注册到 Earth Engine +
  Service Account（或 OAuth 用户授权）+ 数据集权限。产物是 **Export 任务**，
  落到 Google Drive 或 Cloud Storage，不是普通 HTTP 文件。
* 安装可选依赖：`pip install "researchdatahub[gee]"`。

### 4.1 配置 Service Account（推荐）

1. 在 Google Cloud Console 创建项目，启用 Earth Engine API，并在
   <https://code.earthengine.google.com/register> 把项目注册到 Earth Engine。
2. 创建 Service Account，生成 JSON key，保存到**本机**受控目录（例如
   `~/.config/rdh/gee-service-account.json`），不要提交到仓库。
3. 把密钥路径通过环境变量暴露给 RDH：

```bash
export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/rdh/gee-service-account.json"
```

4. 在 `configs/sources.yaml` 中只写 `env:` 引用：

```yaml
sources:
  gee:
    provider: Google Earth Engine
    display_name: Google Earth Engine
    adapter: gee
    implemented: true
    datasets:
      - gee-sst
    transports:
      - route: gee_export
        adapter: gee_export
        implemented: true
        options:
          gee_export.request_timeout_seconds: 3600
    gee:
      project: your-gcp-project
      # 路径引用；loader 展开为本机路径，密钥内容不进入配置文件
      service_account_file: env:GOOGLE_APPLICATION_CREDENTIALS
      # 也可以只写变量名，由适配器在运行时读取 JSON 内容：
      # export GEE_SA_JSON="$(cat "$HOME/.config/rdh/gee-service-account.json")"
      # service_account_env: GEE_SA_JSON
      export_destination: gcs          # drive 或 gcs
      gcs_bucket: your-export-bucket   # export_destination=gcs 时必填
      # drive_folder: rdh-exports      # export_destination=drive 时可选
      scale_meters: 1000
      file_format: GeoTIFF
      asset_ids:
        gee-sst: ECMWF/ERA5_LAND/HOURLY
      asset_kinds:
        gee-sst: image                 # image 或 image_collection
      # image_collection 必须显式选择归约方式（不替用户决定科学含义）：
      # collection_reducer: median
      # band_names:
      #   temperature_2m: temperature_2m
```

### 4.2 OAuth 用户授权（可选）

如果不想用 Service Account，可以把 `gcloud auth application-default login` 生成的
authorized-user JSON 放到本机，然后配置：

```yaml
    gee:
      project: your-gcp-project
      oauth_credentials_file: env:GEE_OAUTH_CREDENTIALS
```

RDH 只读取文件内容用于 `ee.Initialize`，不提供浏览器内 OAuth 授权流程。

### 4.3 生命周期与产物

`discover_assets` 的行为与 CDS 一致：

1. 把 `DatasetRequest` 翻译成 `GeeExportSpec`（asset ID、波段、日期、bbox、
   分辨率、目的地）；
2. 提交 Export 任务；
3. 轮询到 `COMPLETED` / 失败终态，默认最长等待
   `gee_export.request_timeout_seconds`（3600 秒）；
4. 取得产物 URI 与字节数，产出 `access_route=gee_export` 的资产。

`gs://bucket/key` 会转换成 `https://storage.googleapis.com/bucket/key` 供传输层使用；
Drive 产物保留远端返回的 URL。**字节数未知时返回结构化错误，不会把未知写成 0。**

### 4.4 错误分类

失败统一返回 `detail["gee.classification"]`：

`missing_dependency`（未安装 `earthengine-api`）、`missing_credentials`、
`missing_project`、`authentication`、`permission`、`dataset_not_found`、
`export_failed`、`timeout`、`artifact_size_unknown`、`unsupported_asset_kind`、
`invalid_response`。

### 4.5 证据边界

* 「测试连通性」只请求 `earthengine.googleapis.com`，不代表认证或数据集权限；
* 适配器能力表把真实认证、Export 状态字段、Drive/GCS 产物大小查询列为未验证；
* 在本工作区没有凭据的情况下，真实调用一律标 **NOT_RUN**，不得写成 PASS。

## 5. 每次改动的验证清单

1. 「凭据与连接」页刷新，确认目标源显示为「已配置（未测试）」；
2. 点「测试连通性」，记录状态与延迟；
3. 用真实数据集做一次小请求（例如 ERA5 单变量单时次），确认认证通过；
4. 在下载中心观察任务是否进入进度流；
5. 失败时先看错误分类（认证 / 网络 / 权限 / 数据集能力），不要一律当网络问题。

## 6. 尚未实现的部分（如实说明）

* 在界面里直接录入数据源凭据并加密保存——目前凭据仍通过 `configs/sources.yaml`
  的 `env:` 引用，由操作系统环境提供；
* GEE 的浏览器内 OAuth 授权流程（当前只支持 Service Account / authorized-user JSON）；
* GEE 的 Drive/GCS 产物传输与完整性校验（适配器已给出产物 URI 与大小，传输层按
  HTTPS 处理；真实调用未验证）；
* 单个数据集的权限探测 UI（当前由路线资格验证在计划阶段完成）。
