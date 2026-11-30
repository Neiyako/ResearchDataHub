# GEE Export 访问路径（`gee_export`）

## 为什么新增一条 route

RDH 的 `AccessRoute` 原本用 `cds_api` 表示"服务端按请求生成、不能当成静态文件"的访问方式。
Google Earth Engine 也是同一类：一次需求对应一个 **Export 任务**，产物在任务完成后才落到
Drive 或 Cloud Storage。把 GEE 硬塞进 `https` 会让计划器把"尚未生成的请求"误当成静态文件，
也会让 `origin_uri` 在任务完成前后失去含义。

因此新增：

```python
class AccessRoute(StrEnum):
    ...
    CDS_API = "cds_api"
    GEE_EXPORT = "gee_export"
```

`gee_export` 与 `cds_api` 共享"生成型路由"语义，但产物目的地与认证方式不同，不能合并。

## 数据流

```
DatasetRequest
  → GEEAdapter.translate_request()      # 纯函数：asset/bands/date/bbox/scale/destination
  → GeeExportSpec
  → GeeExportLifecycle.submit()         # ee.batch.Export.image.toDrive / toCloudStorage
  → GeeExportLifecycle.poll()           # ee.data.getTaskStatus
  → GeeExportLifecycle.results()        # destination_uris + artifact size
  → SourceAsset(access_route=gee_export)
       origin_uri: gs://bucket/key → https://storage.googleapis.com/bucket/key
                   Drive URL 原样保留
       size_bytes: 必须已知；未知时抛 artifact_size_unknown，不写 0
```

发现阶段**不下载字节**。Drive/GCS 的授权读取属于传输层；本适配器只负责"数据在哪、
产物是什么"。

## 计划器如何对待它

* `planner._GENERATED_ROUTES` 包含 `GEE_EXPORT`，因此：
  * 超过 366 天的需求按 `year` / `month` 拆分，而不是当成单个静态文件；
  * 尚未提交的模板资产会得到 `gee://` + `gee.request_lifecycle` 扩展；
  * 已完成的结果资产（`size_bytes > 0` 且 URI 可获取）**原样保留**，不会被改写。
* 资产元数据扩展携带 `gee.project` / `gee.asset_id` / `gee.task_id` /
  `gee.destination_uris` / `gee.export_spec`，供审计与重放。

## 证据分级

| 层次 | 本实现 |
| --- | --- |
| 连通性 | 数据源页对 `earthengine.googleapis.com` 发 GET（不代表认证） |
| 认证 | `ee.Initialize` + Service Account / authorized-user JSON；本工作区未执行（NOT_RUN） |
| 数据集权限 | `ee.data.getAsset` / Export 成功；未执行（NOT_RUN） |
| 产物 | `destination_uris` 与大小查询来自官方 API 文档；未由真实调用反证 |

`AdapterCapabilities.verified` 在无凭据时为空；所有远端行为列在 `unverified`，
reason 明确说明"configured; no real Earth Engine call has been made in this workspace"。

## 配置边界

* `sources.<id>.gee.project`：GCP / EE 项目 ID；
* `service_account_file`：本机 JSON 路径，配置里用 `env:` 展开；
* `service_account_env`：只保存环境变量名，适配器运行时读取 JSON 内容；
* `oauth_credentials_file`：authorized-user JSON 路径；
* `asset_ids`：逻辑数据集 → EE asset ID，**必须显式配置，不猜测**；
* `asset_kinds`：`image`（默认）/ `image_collection`；
* `collection_reducer`：`image_collection` 必填，避免替用户决定 median/mean 等科学含义；
* `export_destination`：`drive` / `gcs`；`gcs` 必须给 `gcs_bucket`。

凭据内容不会进入日志、`SourceMetadata` 或 API 响应；错误 detail 只出现变量名/字段名。
