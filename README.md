# CMIP6 海冰密集度（`siconc`）数据下载工具

从 Pangeo CMIP6 公共云端 Zarr 镜像（CMIP6-PDS，支持 GCS 与 AWS S3）下载 CMIP6 `historical` 试验的月平均海冰密集度（`SImon/siconc`）数据。

下载由本地冻结目录 `sic_catalog.json` 驱动，不执行实时线上检索，避免跨次运行出现版本漂移。目录收录 **57 个模式**（覆盖 **28 个独立模式家族**）、**554 个集合成员**、**20,312 个对象**（总计 **92.43 GiB**），每个对象均附带精确字节数与 32 位 MD5，支持断点续传、并发限速、幂等重跑与下载后 Zarr 质检。

## 文件清单

| 文件 | 用途 |
|---|---|
| `CMIP6Download.py` | 主下载脚本：内置多模式单成员预设、分辨率筛选、断点续传、长度与 MD5 校验、全局限速及可选质检 |
| `sic_catalog.json` | 冻结下载目录（`cmip6-sic-catalog/v2`）：57 模式 / 554 成员 / 20,312 对象 / 92.43 GiB |
| `CATALOG.md` | 模式与成员完整索引：28 家族推荐表、分辨率分布表、57 模式明细与 554 成员列表 |
| `build_catalog.py` | 目录重建脚本：从 Pangeo CSV 与 GCS 对象元数据重新生成 `sic_catalog.json` |
| `build_catalog_doc.py` | 文档渲染脚本：根据 `sic_catalog.json` 自动生成 `CATALOG.md` |
| `requirements.txt` | Python 依赖列表 |

## 数据口径

| 项目 | 规格 |
|---|---|
| 活动 / 试验 | `CMIP` / `historical` |
| 频率表 / 变量 | `SImon`（月平均，不含日平均 `SIday`）/ `siconc`（标准海冰密集度） |
| 时间跨度 | 1850-01 至 2014-12（常规 1,980 个月）；保持原始 Zarr 完整时间轴，不做时间切片 |
| 网格与分辨率 | 保留各模式原生网格（`gn`）或官方发布网格（`gr` / `gr1`），覆盖 25 km（0.25°）至 250 km（~1.5°–2°） |
| 数值单位 | 随模式而异，为分数 `1`（0–1）或百分比 `%`（0–100）；质检与读取时按文件 `units` 属性归一至 0–1 |
| 海冰范围参考阈值 | `0.15`（15% 海冰密集度） |
| 镜像来源 | Pangeo CMIP6-PDS Zarr（默认 GCS，可用 `--source s3` 切换至 AWS S3） |
| 收录边界 | 仅收录标准 `siconc`；仅提供 `siconca` 的模式（如 `AWI-CM-1-1-MR`）未纳入 |

## 空间分辨率分布

各模式海冰密集度数据运行在对应海洋/海冰网格上，体积与分辨率直接挂钩：

| 分辨率档位 | 对应经纬度 | 模式数 | 单成员合计 | 全成员数 | 代表模式 | 筛选参数 |
|---|---|---:|---:|---:|---|---|
| **25 km** | **0.25°** | 4 | 7.66 GiB | 7 | `GFDL-CM4`、`CMCC-CM2-HR4`、`HadGEM3-GC31-MM`、`CNRM-CM6-1-HR` | `--resolution 25km` |
| **40–50 km** | **~0.4°–0.5°** | 7 | 1.87 GiB | 28 | `GFDL-ESM4`（0.5°）、`MPI-ESM1-2-HR`（~0.4°）、`ICON-ESM-LR`（40 km 非结构）、`AWI-ESM-1-1-LR`（50 km 变分辨率）、`BCC-CSM2-MR`、`BCC-ESM1`、`CIESM` | `--resolution 50km` |
| **100 km** | **~1°** | 43 | 6.43 GiB | 505 | `CESM2`、`EC-Earth3`、`IPSL-CM6A-LR`、`UKESM1-0-LL`、`CNRM-CM6-1`、`NorESM2-MM`、`CanESM5` 等 | `--resolution 100km` |
| **200–250 km** | **~1.5°–2°** | 3 | 258.0 MiB | 14 | `MPI-ESM1-2-LR`（~1.5°）、`MPI-ESM-1-2-HAM`（~1.5°）、`IPSL-CM5A2-INCA`（~2°） | `--resolution 250km` |

`E3SM-1-*`、`GISS-E2-*-H`、`INM-CM4-8`、`INM-CM5-0` 与 `KIOST-ESM` 在镜像中以规则插值网格（`gr` / `gr1`，约 1°×1° / 100 km）发布，其发布分辨率与模式内部原生网格的对应关系列于 `CATALOG.md` 第 3 节。

## 下载推荐：多模式单成员方案

海冰气候态评估、时空演变分析及多模式对比的核心在于跨研发机构、跨海冰物理架构的样本覆盖，单模式堆叠大量集合成员会成倍放大磁盘开销而多样性增益有限。脚本内置四档预设（`--preset`），默认指向 `diverse`：

| 预设 | 模式数 | 成员数 | 对象数 | 总体积 | 空间分辨率覆盖 | 选取规则 |
|---|---:|---:|---:|---:|---|---|
| `diverse`（**默认推荐**） | 28 | 28 | 1,096 | **5.06 GiB** | 40–100 km (~0.4°–1°) | 全部 28 个独立模式家族各取 1 个代表模式主成员；排除同源重复变体、200–250 km 粗网格及单成员 >1.8 GiB 的 25 km（0.25°）高分辨率存储 |
| `one-per-model-std` | 52 | 52 | 1,918 | **7.88 GiB** | 40–250 km (~0.4°–2°) | 排除 5 个单成员 >500 MiB 的大体积存储（4 个 0.25° 模式与 `GFDL-ESM4` 0.5°），其余 52 个模式各取 1 个主成员 |
| `one-per-model` | 57 | 57 | 2,248 | **16.22 GiB** | 25–250 km (0.25°–2°) | 全部 57 个模式各取 1 个主成员，包含全部 4 个 25 km（0.25°）涡允许高分辨率模式 |
| `all` | 57 | 554 | 20,312 | **92.43 GiB** | 25–250 km (0.25°–2°) | 目录内全部模式与全部集合成员，适用于单模式内部变率与大集合离散度分析 |

完整 28 家族推荐名单与 57 模式明细见 [`CATALOG.md`](./CATALOG.md)。

## 环境准备

Python 3.9+。基础下载依赖 `requests`；启用 `--qc` 质检或本地读取 Zarr 时安装 `numpy`、`xarray`、`zarr<3`、`cftime`：

```bash
# 基础下载
pip install requests

# 可选：启用 --qc 质检及本地读取 Zarr
pip install numpy xarray "zarr<3" cftime
```

## 快速开始

### 1. 离线查看目录与下载计划

```bash
# 查看四档预设的规模与体积
python CMIP6Download.py --list-presets

# 查看全部 57 个模式的分辨率、主成员与体积
python CMIP6Download.py --list-models

# 预览默认推荐方案（28 家族单成员，5.06 GiB），不下载
python CMIP6Download.py --preset diverse --dry-run
```

### 2. 下载多模式单成员数据

```bash
# 默认推荐：28 独立家族单成员（5.06 GiB），开启限速与下载后质检
python CMIP6Download.py --preset diverse --out ./raw --workers 16 --rate-mib 8 --qc

# 52 个常规体积模式单成员（7.88 GiB）
python CMIP6Download.py --preset one-per-model-std --out ./raw --workers 16 --rate-mib 8 --qc

# 全部 57 个模式单成员（16.22 GiB，含 0.25° 高分辨率）
python CMIP6Download.py --preset one-per-model --out ./raw --workers 16 --rate-mib 8 --qc
```

### 3. 按分辨率、模式或成员精确筛选

```bash
# 仅下载 4 个 25 km (0.25°) 高分辨率模式的主成员（7.66 GiB）
python CMIP6Download.py --preset one-per-model --resolution 25km --out ./raw

# 下载全部 100 km (~1°) 档位模式的主成员（43 模式，6.43 GiB）
python CMIP6Download.py --preset one-per-model --resolution 100km --out ./raw

# 下载指定模式各自的主成员
python CMIP6Download.py --model CESM2,EC-Earth3,IPSL-CM6A-LR,NorESM2-MM --one-per-model --out ./raw

# 下载精确成员
python CMIP6Download.py --member AWI-ESM-1-1-LR/r1i1p1f1,GFDL-CM4/r1i1p1f1 --out ./raw

# 切换至 AWS S3 镜像，跳过单成员超过 300 MiB 的条目
python CMIP6Download.py --preset diverse --max-size-mib 300 --source s3 --out ./raw
```

## 命令行参数

| 参数 | 作用 | 默认值 |
|---|---|---|
| `--manifest PATH` | 目录 JSON 文件路径 | 同目录 `sic_catalog.json` |
| `--out DIR` | 下载根目录 | `./raw` |
| `--source {gcs,s3}` | 云端对象存储镜像 | `gcs` |
| `--preset {diverse,one-per-model-std,one-per-model,all}` | 内置下载方案 | 未指定 `--model`/`--member` 时默认 `diverse` |
| `--model MODEL,...` | 按 `source_id` 筛选（逗号分隔） | 空 |
| `--member MODEL/MEMBER,...` | 按 `模式/成员` 精确筛选（优先级最高） | 空 |
| `--one-per-model` | 每个命中模式仅保留主成员（单成员） | 关闭 |
| `--resolution TIER,...` | 按分辨率档位筛选，可选 `25km,50km,100km,250km` | 空 |
| `--max-size-mib N` | 过滤单成员体积超过 N MiB 的条目（`0` 不限制） | `0` |
| `--workers N` | 并发下载线程数 | `16` |
| `--rate-mib N` | 全局共享限速（MiB/s，`0` 不限速） | `6.0` |
| `--retries N` | 单对象失败重试次数（指数退避 2/4/8... 秒） | `3` |
| `--connect-timeout SEC` | HTTP 连接超时（秒） | `15` |
| `--read-timeout SEC` | HTTP 读取超时（秒） | `180` |
| `--no-verify-md5` | 仅校验字节长度，跳过 MD5 校验 | 关闭 |
| `--no-proxy` | 忽略系统环境变量代理 | 关闭 |
| `--max-objects N` | 仅处理前 N 个对象（连通性冒烟测试） | `0` |
| `--dry-run` | 仅输出下载计划，不执行下载 | 关闭 |
| `--qc` | 下载完成后逐成员执行 Zarr 质检并写入 `qc_report.json` | 关闭 |
| `--qc-block-months N` | 质检时每次读取的月份数，控制内存峰值 | 12 |
| `--list-presets` | 打印内置预设统计后退出 | 关闭 |
| `--list-models` | 打印 57 个模式分辨率与成员概览后退出 | 关闭 |

退出码：`0` 全部完成；`2` 存在失败对象（明细写入 `download_state.json`，重跑同一命令自动补齐）；`3` 缺少 `requests`。

## 输出结构与校验机制

```text
raw/
├── <MODEL>/<MEMBER>/SImon/siconc/<GRID>/v<VERSION>/   # 标准 Zarr 目录，直接供 xarray.open_zarr 读取
├── download_state.json                                # 最近一次运行统计与失败对象列表
└── qc_report.json                                     # 启用 --qc 时输出质检报告
```

* **断点续传**：单对象写入独立 `.part` 文件，续传发送 `Range: bytes=<n>-`；服务端返回 `200` 时重写，返回 `416` 时清理残片并重下；若 `.part` 已达目标字节数则直接校验并原子替换。
* **双重校验**：核对文件长度等于 `expected_bytes` 且 MD5 等于 32 位 `etag` 后执行 `os.replace` 落盘；校验未通过则删除残片后重试。
* **幂等重跑**：本地已通过校验的对象自动跳过，仅补齐缺失或上次失败的对象。
* **Zarr 质检（`--qc`）**：以 `use_cftime=True` 兼容不同模式日历（`noleap`、`360_day`、`proleptic_gregorian`）。按时间分块读取 `siconc`，内存峰值限制在单个 Zarr 压缩块，不随模式分辨率线性放大；`--qc-block-months` 可调每次读取的月份数。检查项：`siconc` 变量存在性、时间长度（完整历史期 ≥ 1,900 个月，1970–2014 短序列成员 ≥ 500 个月）、首末时间年份落在目录声明窗口内（完整期 1850–2014、短序列 1970–2014，首末年各允许 1 年容差）、按 `units` 归一后的取值范围 `[0, 1]`、有效像元占比 > `0.5` 及海冰存在性（> `0.15`）。时间窗校验结果写入 `qc_report.json` 的 `time_window_expected` / `time_window_ok` / `time_start_ok` / `time_end_ok` 字段。

## 数据特征与处理要点

本地读取示例（处理不同日历编码与单位归一化）：

```python
import xarray as xr

store = "raw/BCC-CSM2-MR/r1i1p1f1/SImon/siconc/gn/v20200218"
ds = xr.open_zarr(store, consolidated=True, use_cftime=True)
sic = ds["siconc"]
if str(sic.attrs.get("units", "")).strip().lower() in ("%", "percent"):
    sic = sic * 0.01  # 归一至 0-1 分数
```

* **单位归一化**：部分模式（如 `BCC-CSM2-MR`、`CESM2`）原始文件单位为百分比 `%`（0–100），其余为分数 `1`（0–1）。读取后按 `ds["siconc"].attrs["units"]` 判定，为 `%` 或 `percent` 时乘以 `0.01`。
* **网格统一**：`gn` 为各模式曲线或非结构原生网格（`AWI-ESM-1-1-LR` 为 FESOM 三角网格，`ICON-ESM-LR` 为二十面体三角网格），多模式合成前用 `xESMF` 或 `CDO` 统一重网格。
* **`EC-Earth3` 时间长度差异**：共 73 个成员，`r1`–`r25`（23 个，约 151 MiB）覆盖完整 1850–2014；`r101`–`r150`（50 个，约 41–42 MiB）为 SMHI 大集合，时间段为 1970–2014。单成员预设默认取 `r1i1p1f1`。
* **`MIROC6` 南极偏差**：该模式南极 9 月海冰范围偏低约 78%。`diverse` 推荐方案中 MIROC 家族选用 `MIROC-ES2L`。
* **`AWI` 家族覆盖**：`AWI-ESM-1-1-LR` 提供 1 个标准 `siconc` 历史成员（`r1i1p1f1`，346.15 MiB，已收录）；`AWI-CM-1-1-MR` 仅含 `siconca`，未纳入。

## 重建目录与文档

```bash
python build_catalog.py --out sic_catalog.json --workers 24
python build_catalog_doc.py --catalog sic_catalog.json --out CATALOG.md
```
