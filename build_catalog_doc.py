#!/usr/bin/env python3
"""Render CATALOG.md directly from sic_catalog.json (schema cmip6-sic-catalog/v2)."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CATALOG = HERE / "sic_catalog.json"
DEFAULT_OUT = HERE / "CATALOG.md"

RES_TIER_DESC = {
    "25km": ("25 km (0.25°)", "涡允许高分辨率海洋/海冰网格（ORCA025 / OM4p25），单成员 1.8–2.2 GiB"),
    "50km": ("40–50 km (~0.4°–0.5°)", "中高分辨率及极区加密网格（OM4p5 / TP04 / ICON-O / FESOM 等），单成员 108–690 MiB"),
    "100km": ("100 km (~1°)", "CMIP6 主流标准分辨率网格（ORCA1 / gx1v7 / LICOM3 / 规则 1° 等），单成员 66–212 MiB"),
    "250km": ("200–250 km (~1.5°–2°)", "粗分辨率海洋/海冰网格（MPIOM GR15 / NEMO ORCA2），单成员 52–105 MiB"),
}


def render(catalog: dict) -> str:
    t = catalog["totals"]
    members = catalog["members"]
    by_model: dict[str, list[dict]] = defaultdict(list)
    for m in members:
        by_model[m["model"]].append(m)

    diverse_members = [m for m in members if m.get("is_diverse_core")]
    p = t["presets"]

    out = [
        "# CMIP6 海冰密集度（`siconc`）完整目录索引",
        "",
        f"> 由 `sic_catalog.json`（`{catalog['schema']}`）自动生成。收录范围：`CMIP / historical / SImon / siconc`，共 **{t['models']} 个模式**（覆盖 **{t['families']} 个独立模式家族**）、**{t['members']} 个成员**、**{t['objects']:,} 个对象**（总计 **{t['bytes'] / 2**30:.2f} GiB**）。每个对象均附带 GCS 精确字节数与 32 位 MD5。",
        "",
        "## 1 分辨率档位分布",
        "",
        "空间分辨率按各模式海冰/海洋输出网格（`SImon/siconc`）的实际网格间距归档，同时列出公里（km）与经纬度（°）口径：",
        "",
        "| 分辨率档位 | 模式数 | 单成员合计体积 | 全成员总数 | 典型网格与说明 | 筛选参数 |",
        "|---|---:|---:|---:|---|---|",
    ]
    for tier in ("25km", "50km", "100km", "250km"):
        st = t["by_res_tier"][tier]
        label, desc = RES_TIER_DESC[tier]
        size_str = (
            f"{st['single_member_bytes'] / 2**30:.2f} GiB"
            if st["single_member_bytes"] >= 2**30
            else f"{st['single_member_bytes'] / 2**20:.1f} MiB"
        )
        out.append(
            f"| {label} | {st['models']} | {size_str} | {st['total_members']} | {desc} | `--resolution {tier}` |"
        )

    out += [
        "",
        "## 2 推荐方案：`diverse`（28 独立家族 × 单成员）",
        "",
        f"共 **{p['diverse']['models']} 个模式 / {p['diverse']['members']} 个成员 / {p['diverse']['objects']:,} 个对象 / {p['diverse']['bytes'] / 2**30:.2f} GiB**。选取规则：每个独立模式家族取 1 个代表模式的首个完整 1850–2014 成员，分辨率覆盖 40–100 km（约 0.4°–1°），避开同源重复变体、200–250 km 粗网格以及单成员 >1.8 GiB 的 25 km（0.25°）大体积存储。",
        "",
        "| 模式家族 | 推荐模式 | 研发机构 | 主成员 | 网格 | 空间分辨率 | 体积 (MiB) | 同模式总成员数 |",
        "|---|---|---|---|:---:|---|---:|---:|",
    ]
    for m in sorted(diverse_members, key=lambda x: (x["family"].lower(), x["model"])):
        out.append(
            f"| {m['family']} | `{m['model']}` | {m['institution']} | `{m['member']}` | "
            f"{m['grid']} | {m['res_label']} | {m['bytes'] / 2**20:.2f} | {len(by_model[m['model']])} |"
        )
    out.append(
        f"| **合计** | **{len(diverse_members)} 模式** | — | **{len(diverse_members)} 成员** | — | "
        f"40–100 km (~0.4°–1°) | **{p['diverse']['bytes'] / 2**20:.2f} ({p['diverse']['bytes'] / 2**30:.2f} GiB)** | — |"
    )

    out += [
        "",
        "## 3 全部 57 个模式汇总",
        "",
        "| 模式 | 研发机构 | 家族 | 主成员 | 网格 | 空间分辨率 | 网格说明 | 主成员 (MiB) | 总成员数 | 总体积 (MiB) | `diverse` |",
        "|---|---|---|---|:---:|---|---|---:|---:|---:|:---:|",
    ]
    for model in sorted(by_model):
        ms = by_model[model]
        prim = next((x for x in ms if x.get("is_primary")), ms[0])
        div_flag = "是" if prim.get("is_diverse_core") else "—"
        out.append(
            f"| `{model}` | {prim['institution']} | {prim['family']} | `{prim['member']}` | "
            f"{prim['grid']} | {prim['res_label']} | {prim['grid_detail']} | "
            f"{prim['bytes'] / 2**20:.2f} | {len(ms)} | "
            f"{sum(x['bytes'] for x in ms) / 2**20:.1f} | {div_flag} |"
        )

    out += [
        "",
        "## 4 特殊条目与数据核查记录",
        "",
        "| 模式 / 条目 | 实测情况 | 处理方式 |",
        "|---|---|---|",
        "| `CMCC-CM2-HR4` / `CNRM-CM6-1-HR` / `GFDL-CM4` / `HadGEM3-GC31-MM` | 25 km（0.25°）涡允许高分辨率网格，单成员 1,822–2,199 MiB | 纳入 `one-per-model` 与 `--resolution 25km`，不进入 `diverse` / `one-per-model-std` |",
        "| `GFDL-ESM4` | 50 km（0.5°）中高分辨率网格（720×576），单成员 689.81 MiB | 作为 GFDL 家族代表纳入 `diverse`；`one-per-model-std` 按 >500 MiB 阈值排除 |",
        "| `AWI-ESM-1-1-LR` / `AWI-CM-1-1-MR` | `AWI-ESM-1-1-LR` 含 1 个标准 `siconc` 成员（`r1i1p1f1`，50 km 变分辨率非结构网格，346.15 MiB）；`AWI-CM-1-1-MR` 仅有 `siconca` | 收录 `AWI-ESM-1-1-LR`，排除 `AWI-CM-1-1-MR` |",
        "| `EC-Earth3` | 共 73 个成员：`r1`–`r25`（23 个，约 151 MiB）覆盖 1850–2014；`r101`–`r150`（50 个，约 41–42 MiB）为 SMHI 大集合，仅覆盖 1970–2014 | 单成员预设取 `r1i1p1f1`；短序列成员在目录中标记 `is_partial_period: true` |",
        "| `EC-Earth3-Veg` | 上游目录无 `r1` 成员，起始为 `r2i1p1f1` | 主成员自动设为 `r2i1p1f1` |",
        "| `E3SM-1-*` / `GISS-E2-*-H` / `INM-CM*` / `KIOST-ESM` | 镜像中以 `gr` / `gr1` 规则插值网格发布（约 1°×1° / 100 km），与模式内部原生网格分辨率不同 | 在 `网格说明` 中同时标明发布网格与原生分辨率 |",
        "| `MIROC6` | 南极 9 月海冰范围存在约 -78% 系统负偏差 | `diverse` 方案中 MIROC 家族选用 `MIROC-ES2L`；`MIROC6` 成员均保留备注标记 |",
        "",
        "## 5 全部 554 个成员明细",
        "",
        "> 成员按 `(r, i, p, f)` 数值自然排序；`主成员` 标记单成员预设选用的代表实现。",
        "",
        "| 模式 | 成员 | 主成员 | 网格 | 分辨率 | 版本 | 对象数 | 体积 (MiB) | 备注 |",
        "|---|---|:---:|:---:|---|:---:|---:|---:|---|",
    ]
    for m in members:
        pflag = "★" if m.get("is_primary") else ""
        out.append(
            f"| `{m['model']}` | `{m['member']}` | {pflag} | {m['grid']} | "
            f"{m['res_label']} | `v{m['version']}` | {m['n_objects']} | "
            f"{m['bytes'] / 2**20:.2f} | {m['note'] or '—'} |"
        )
    out.append("")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    a = ap.parse_args()
    cat = json.loads(a.catalog.read_text(encoding="utf-8"))
    a.out.write_text(render(cat), encoding="utf-8")
    print(f"[OK] {a.out.name}: {cat['totals']['models']} models / {cat['totals']['members']} members")


if __name__ == "__main__":
    main()
