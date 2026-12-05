---
name: rdh-research-intake
description: 把用户的科研数据需求快速转成结构化参数：优先用变量别名表把“云水/温度/降水/风”等说法映射到 ERA5 变量短名，用区域表把“青藏高原/中国/东亚”等名称映射到经纬度包围盒；再复用 Profile Registry 的已验证配置。适用于用户说“下载某变量、某区域、某时段的数据”但还没有明确字段名或经纬度时。
metadata:
  type: workflow
  version: "1.0.0"
  stage: "1/4"
  requires:
    - rdh-core
  tools:
    - rdh_profile_search
    - rdh_profile_inspect
    - rdh_research_resolve
    - rdh_research_validate
---

# rdh-research-intake —— 变量与区域快速解析

> 速度来自**查表 + Profile 复用**，不是来自猜测。表里没有的，调用工具或问用户。

## 1. 先查 Profile（最高优先级）

```text
rdh_profile_search(query="ERA5 云水 青藏高原")
rdh_research_resolve(text="用户原话", variables=[...])
```

- 命中 Profile：直接继承变量、区域经纬度、垂直层、时间分辨率；
- 报告 `verification_status`：`draft` 表示“可复用但未验证”，必须告知用户；
- 多个 Profile 同分：`ambiguous=true` 时不自动择一，列出候选让用户选。

## 2. 变量别名表（ERA5，快速路径）

> 同一物理量在不同层级有**不同短名**。先判断单层（surface/single-level）还是压力层（pressure-level）。

| 用户说法 | ERA5 短名 | 单位 | 层级 | 备注 |
|---|---|---|---|---|
| 2 米温度 / 气温 / temperature | `t2m` | K | 单层 | 近地面气温 |
| 露点 / dewpoint | `d2m` | K | 单层 | 2 米露点 |
| 温度（压力层）/ 高空温度 | `t` | K | 压力层 | 需确认层 |
| 10 米风 / 风场 / wind | `u10`, `v10` | m/s | 单层 | 风速需自行合成 |
| 高空风 / 位势风 | `u`, `v` | m/s | 压力层 | 需确认层 |
| 降水 / precipitation / rain | `tp` | m（累计） | 单层 | 转 mm 需显式说明 |
| 海平面气压 / MSLP | `msl` | Pa | 单层 | |
| 地面气压 / surface pressure | `sp` | Pa | 单层 | |
| 位势 / geopotential | `z` | m²/s² | 压力层 | 位势高度 = z / 9.80665 |
| 相对湿度 / RH | `r` | % | 压力层 | |
| 比湿 / specific humidity | `q` | kg/kg | 压力层 | |
| 云水 / cloud water | `clwc`, `ciwc`, `crwc`, `cswc` | kg/kg | 压力层 | 液/冰/雨/雪四种 |
| 液水 / liquid cloud water | `clwc` | kg/kg | 压力层 | |
| 冰水 / ice cloud water | `ciwc` | kg/kg | 压力层 | |
| 雨水 / rain water | `crwc` | kg/kg | 压力层 | |
| 雪水 / snow water | `cswc` | kg/kg | 压力层 | |
| 总云量 / total cloud cover | `tcc` | 0–1 | 单层 | 低/中/高：`lcc`/`mcc`/`hcc` |
| 大气可降水量 / TCWV | `tcwv` | kg/m² | 单层 | 液/冰柱：`tclw`/`tciw` |
| 边界层高度 / PBLH | `blh` | m | 单层 | |
| 海表温度 / SST | `sst` | K | 单层 | |
| 雪深 / snow depth | `sd` | m（水当量） | 单层 | |
| 辐射 / radiation | `ssrd`, `ssr`, `strd`, `tsr` | J/m²（累计） | 单层 | 需说明累计口径 |
| 土壤温度 / soil temperature | `stl1`–`stl4` | K | 单层 | 层号对应深度 |
| 土壤湿度 / soil moisture | `swvl1`–`swvl4` | m³/m³ | 单层 | |

**规则**

1. “云水”默认返回四个变量；用户明确说“液水/冰水/雨水/雪水”时才只取一个。
2. 用户只说“温度/风”时，先问**单层还是压力层**；不要默认压力层。
3. 单位不静默转换；`tp` 是米制累计，转 mm 必须在结果里写出换算。
4. 表里没有的变量：调用 `rdh_research_resolve` / `rdh_profile_search`；仍无结果就问用户，禁止猜一个短名。

## 3. 区域经纬度表（快速路径）

> 经度用东经为正、−180..180。表中标“常用近似”的边界**不是官方数据边界**，涉及科研结论时必须让用户确认或改用 Profile。

| 区域名称 | 纬度（N） | 经度（E） | 来源/说明 |
|---|---|---|---|
| 青藏高原研究区域（本项目） | 25–40 | 70–105 | `USER_CONFIRMED`，Profile `era5-cloud-water` |
| 青藏高原主体 | 26–40 | 73–104 | 常用近似，需用户确认 |
| 中国 | 18–54 | 73–135 | 常用近似（不含海域） |
| 东亚 | 20–50 | 100–150 | 常用近似 |
| 南亚 | 5–40 | 60–100 | 常用近似 |
| 华北平原 | 32–40 | 114–121 | 常用近似 |
| 长江流域 | 24–35 | 90–122 | 常用近似 |
| 珠三角 | 21.5–23.5 | 112.5–114.5 | 常用近似 |
| 北极 | 66.5–90 | 全球经度 | 常用近似 |
| 南极 | −90–−60 | 全球经度 | 常用近似 |
| 全球 | −90–90 | −180–180 | 全球 |

**规则**

1. 命中 Profile 的区域时，以 Profile 的 bbox 为准，并保留其 provenance。
2. 命中“常用近似”时，回答里写明“按常用近似”，并问用户是否需要精确边界。
3. 表中没有的区域：让用户给出纬度/经度范围，或给出可引用的定义；**不要自己画一个框**。
4. 跨日界线的区域：拆成两段或明确说明经度约定，不要静默取一个错误包围盒。

## 4. 输出结构

解析完成后输出（或交给 `rdh_research_resolve`）：

```json
{
  "dataset": {"dataset_id": "...", "dataset_version": "..."},
  "variables": [{"name": "clwc", "units": "kg kg**-1", "provenance": "AGENT_PROPOSED"}],
  "temporal": {"years": [2010], "months": [5, 6, 7, 8, 9], "resolution": "hourly"},
  "spatial": {"region": "...", "latitude": {"min": 25, "max": 40}, "longitude": {"min": 70, "max": 105}},
  "vertical": {"kind": "pressure_levels", "levels": 37},
  "missing": ["dataset.dataset_version", "output.path"],
  "warnings": ["profile is draft; not verified against current metadata"]
}
```

**只问 `missing` 中会改变科学正确性的项**；不要重复问 Profile 已覆盖的变量、区域、分辨率或层。
