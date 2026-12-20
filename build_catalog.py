#!/usr/bin/env python3
"""Rebuild ``sic_catalog.json`` (v2) from Pangeo CMIP6 CSV + GCS object metadata.

Discovers every ``CMIP/historical/SImon/siconc`` Zarr store in the Pangeo CMIP6
mirror, selects one primary grid/version per ``(source_id, member_id)``, and lists
all objects directly from GCS so every entry carries exact ``expected_bytes`` and
32-char MD5 ``etag``.

Usage:
    python build_catalog.py --out sic_catalog.json --workers 24
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import re
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CATALOG_URL = "https://storage.googleapis.com/cmip6/pangeo-cmip6.csv"
GCS_LIST = "https://storage.googleapis.com/storage/v1/b/cmip6/o"
HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "sic_catalog.json"

MODEL_META: dict[str, tuple[str, str, int, str, str, str]] = {
    "ACCESS-CM2":        ("CSIRO / BoM (Australia)",        "ACCESS",           100, "100km", "100 km (~1°)",             "MOM5/CICE5 三极网格 (~1°)"),
    "ACCESS-ESM1-5":     ("CSIRO / BoM (Australia)",        "ACCESS",           100, "100km", "100 km (~1°)",             "MOM5/CICE4 三极网格 (~1°)"),
    "AWI-ESM-1-1-LR":    ("AWI (Germany)",                  "AWI",               50, "50km",  "50 km (变分辨率, 非结构)", "FESOM 1.4 非结构网格 (高纬约 24–50 km)"),
    "BCC-CSM2-MR":       ("BCC (China)",                    "BCC",               50, "50km",  "50 km (~0.5°–1°)",         "MOM4/SIS 三极网格 (360×232, 低纬加密)"),
    "BCC-ESM1":          ("BCC (China)",                    "BCC",               50, "50km",  "50 km (~0.5°–1°)",         "MOM4/SIS 三极网格 (360×232, 低纬加密)"),
    "CAMS-CSM1-0":       ("CAMS (China)",                   "CAMS",             100, "100km", "100 km (~1°)",             "MOM4/SIS 网格 (360×200)"),
    "CAS-ESM2-0":        ("CAS (China)",                    "CAS-ESM",          100, "100km", "100 km (~1°)",             "LICOM2.0/CICE4 网格 (~1°)"),
    "CESM2":             ("NCAR (USA)",                     "CESM2",            100, "100km", "100 km (~1°)",             "POP2/CICE5 gx1v7 (320×384)"),
    "CESM2-FV2":         ("NCAR (USA)",                     "CESM2",            100, "100km", "100 km (~1°)",             "POP2/CICE5 gx1v7 (320×384)"),
    "CESM2-WACCM":       ("NCAR (USA)",                     "CESM2",            100, "100km", "100 km (~1°)",             "POP2/CICE5 gx1v7 (320×384)"),
    "CESM2-WACCM-FV2":   ("NCAR (USA)",                     "CESM2",            100, "100km", "100 km (~1°)",             "POP2/CICE5 gx1v7 (320×384)"),
    "CIESM":             ("THU (China)",                    "CIESM",             50, "50km",  "50 km (~0.5°–1°)",         "POP2/CICE4 移极网格 (320×384)"),
    "CMCC-CM2-HR4":      ("CMCC (Italy)",                   "CMCC",              25, "25km",  "25 km (0.25°)",            "NEMO ORCA025/CICE4 涡允许高分辨率"),
    "CMCC-CM2-SR5":      ("CMCC (Italy)",                   "CMCC",             100, "100km", "100 km (~1°)",             "NEMO ORCA1/CICE4 三极网格 (~1°)"),
    "CMCC-ESM2":         ("CMCC (Italy)",                   "CMCC",             100, "100km", "100 km (~1°)",             "NEMO ORCA1/CICE4 三极网格 (~1°)"),
    "CNRM-CM6-1":        ("CNRM-CERFACS (France)",          "CNRM",             100, "100km", "100 km (~1°)",             "NEMO eORCA1/Gelato6 (~1°)"),
    "CNRM-CM6-1-HR":     ("CNRM-CERFACS (France)",          "CNRM",              25, "25km",  "25 km (0.25°)",            "NEMO eORCA025/Gelato6 涡允许高分辨率"),
    "CNRM-ESM2-1":       ("CNRM-CERFACS (France)",          "CNRM",             100, "100km", "100 km (~1°)",             "NEMO eORCA1/Gelato6 (~1°)"),
    "CanESM5":           ("CCCma / ECCC (Canada)",          "CanESM5",          100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM2 三极网格 (~1°)"),
    "CanESM5-CanOE":     ("CCCma / ECCC (Canada)",          "CanESM5",          100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM2 三极网格 (~1°)"),
    "E3SM-1-0":          ("DOE E3SM-Project (USA)",         "E3SM",             100, "100km", "100 km (1°×1° gr)",        "发布 gr 规则 1° 网格 (原生 MPAS 30–60 km)"),
    "E3SM-1-1":          ("DOE E3SM-Project (USA)",         "E3SM",             100, "100km", "100 km (1°×1° gr)",        "发布 gr 规则 1° 网格 (原生 MPAS 30–60 km)"),
    "E3SM-1-1-ECA":      ("DOE E3SM-Project (USA)",         "E3SM",             100, "100km", "100 km (1°×1° gr)",        "发布 gr 规则 1° 网格 (原生 MPAS 30–60 km)"),
    "EC-Earth3":         ("EC-Earth-Consortium (Europe)",   "EC-Earth3",        100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM3 三极网格 (~1°)"),
    "EC-Earth3-AerChem": ("EC-Earth-Consortium (Europe)",   "EC-Earth3",        100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM3 三极网格 (~1°)"),
    "EC-Earth3-CC":      ("EC-Earth-Consortium (Europe)",   "EC-Earth3",        100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM3 三极网格 (~1°)"),
    "EC-Earth3-Veg":     ("EC-Earth-Consortium (Europe)",   "EC-Earth3",        100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM3 三极网格 (~1°)"),
    "EC-Earth3-Veg-LR":  ("EC-Earth-Consortium (Europe)",   "EC-Earth3",        100, "100km", "100 km (~1°)",             "NEMO ORCA1/LIM3 三极网格 (~1°)"),
    "FGOALS-f3-L":       ("CAS (China)",                    "FGOALS",           100, "100km", "100 km (~1°)",             "LICOM3.0/CICE4 三极网格 (360×218)"),
    "FGOALS-g3":         ("CAS (China)",                    "FGOALS",           100, "100km", "100 km (~1°)",             "LICOM3.0/CICE4 三极网格 (360×218)"),
    "FIO-ESM-2-0":       ("FIO-QLNM (China)",               "FIO-ESM",          100, "100km", "100 km (~1°)",             "POP2/CICE4 移极网格 (320×384)"),
    "GFDL-CM4":          ("NOAA-GFDL (USA)",                "GFDL",              25, "25km",  "25 km (0.25°)",            "MOM6 OM4p25/SIS2 涡允许高分辨率 (1440×1080)"),
    "GFDL-ESM4":         ("NOAA-GFDL (USA)",                "GFDL",              50, "50km",  "50 km (0.5°)",             "MOM6 OM4p5/SIS2 中高分辨率 (720×576)"),
    "GISS-E2-1-H":       ("NASA-GISS (USA)",                "GISS",             100, "100km", "100 km (1°×1° gr)",        "发布 gr 1° 网格 (原生海冰 250 km / 2°×2.5°)"),
    "GISS-E2-2-H":       ("NASA-GISS (USA)",                "GISS",             100, "100km", "100 km (1°×1° gr)",        "发布 gr 1° 网格 (原生海冰 250 km / 2°×2.5°)"),
    "HadGEM3-GC31-LL":   ("MOHC / Met Office (UK)",         "HadGEM3 / UKESM1", 100, "100km", "100 km (~1°)",             "NEMO eORCA1/CICE5 三极网格 (~1°)"),
    "HadGEM3-GC31-MM":   ("MOHC / Met Office (UK)",         "HadGEM3 / UKESM1",  25, "25km",  "25 km (0.25°)",            "NEMO eORCA025/CICE5 涡允许高分辨率"),
    "ICON-ESM-LR":       ("MPI-M (Germany)",                "ICON-ESM",          40, "50km",  "40 km (~0.4°, 非结构)",    "ICON-O 二十面体非结构三角网格 (~40 km)"),
    "INM-CM4-8":         ("INM (Russia)",                   "INM-CM",           100, "100km", "100 km (1°×1° gr1)",       "发布 gr1 规则 1° 网格 (原生海洋 1°)"),
    "INM-CM5-0":         ("INM (Russia)",                   "INM-CM",           100, "100km", "100 km (1°×1° gr1)",       "发布 gr1 规则 1° 网格 (原生海洋 50 km / 0.5°×0.25°)"),
    "IPSL-CM5A2-INCA":   ("IPSL (France)",                  "IPSL",             200, "250km", "200 km (~2°)",             "NEMO ORCA2/LIM2 粗分辨率网格 (182×149)"),
    "IPSL-CM6A-LR":      ("IPSL (France)",                  "IPSL",             100, "100km", "100 km (~1°)",             "NEMO eORCA1/LIM3 三极网格 (~1°)"),
    "IPSL-CM6A-LR-INCA": ("IPSL (France)",                  "IPSL",             100, "100km", "100 km (~1°)",             "NEMO eORCA1/LIM3 三极网格 (~1°)"),
    "KIOST-ESM":         ("KIOST (South Korea)",            "KIOST",            100, "100km", "100 km (~1° gr1)",         "发布 gr1 网格 (~1°)"),
    "MIROC-ES2L":        ("MIROC / JAMSTEC (Japan)",        "MIROC",            100, "100km", "100 km (~1°)",             "COCO4.9 三极网格 (360×256)"),
    "MIROC6":            ("MIROC / JAMSTEC (Japan)",        "MIROC",            100, "100km", "100 km (~1°)",             "COCO4.9 三极网格 (360×256)"),
    "MPI-ESM-1-2-HAM":   ("HAMMOZ-Consortium (Europe)",     "MPI-ESM1.2",       250, "250km", "250 km (~1.5°)",           "MPIOM GR15 粗分辨率网格 (256×220)"),
    "MPI-ESM1-2-HR":     ("MPI-M (Germany)",                "MPI-ESM1.2",        50, "50km",  "50 km (~0.4°)",            "MPIOM TP04 三极网格 (802×404)"),
    "MPI-ESM1-2-LR":     ("MPI-M (Germany)",                "MPI-ESM1.2",       250, "250km", "250 km (~1.5°)",           "MPIOM GR15 粗分辨率网格 (256×220)"),
    "MRI-ESM2-0":        ("MRI (Japan)",                    "MRI",              100, "100km", "100 km (~1°×0.5°)",        "MRI.COM4.4 三极网格 (360×364)"),
    "NESM3":             ("NUIST (China)",                  "NESM",             100, "100km", "100 km (~1°)",             "NEMO ORCA1/CICE4 网格 (~1°)"),
    "NorCPM1":           ("NCC (Norway)",                   "NorESM",           100, "100km", "100 km (~1°)",             "MICOM/CICE4 三极网格 (~1°)"),
    "NorESM2-LM":        ("NCC (Norway)",                   "NorESM",           100, "100km", "100 km (~1°)",             "BLOM/CICE5 三极网格 (~1°)"),
    "NorESM2-MM":        ("NCC (Norway)",                   "NorESM",           100, "100km", "100 km (~1°)",             "BLOM/CICE5 三极网格 (~1°)"),
    "SAM0-UNICON":       ("SNU (South Korea)",              "SAM0",             100, "100km", "100 km (~1°)",             "POP2/CICE4 移极网格 (320×384)"),
    "TaiESM1":           ("AS-RCEC (Taiwan, China)",        "TaiESM",           100, "100km", "100 km (~1°)",             "POP2/CICE4 移极网格 (320×384)"),
    "UKESM1-0-LL":       ("MOHC / NERC (UK)",               "HadGEM3 / UKESM1", 100, "100km", "100 km (~1°)",             "NEMO eORCA1/CICE5 三极网格 (~1°)"),
}

DIVERSE_CORE_MODELS = {
    "ACCESS-CM2", "AWI-ESM-1-1-LR", "BCC-CSM2-MR", "CAMS-CSM1-0", "CAS-ESM2-0",
    "CESM2", "CIESM", "CMCC-CM2-SR5", "CNRM-CM6-1", "CanESM5",
    "E3SM-1-0", "EC-Earth3", "FGOALS-g3", "FIO-ESM-2-0", "GFDL-ESM4",
    "GISS-E2-1-H", "ICON-ESM-LR", "INM-CM5-0", "IPSL-CM6A-LR", "KIOST-ESM",
    "MIROC-ES2L", "MPI-ESM1-2-HR", "MRI-ESM2-0", "NESM3", "NorESM2-MM",
    "SAM0-UNICON", "TaiESM1", "UKESM1-0-LL",
}

HIGH_RES_LARGE_STORE = {
    "CMCC-CM2-HR4", "CNRM-CM6-1-HR", "GFDL-CM4", "GFDL-ESM4", "HadGEM3-GC31-MM",
}

MODEL_NOTES = {
    "MIROC6": "南极 9 月海冰范围偏低约 78%（模式系统偏差）",
}

_tls = threading.local()


def session():
    s = getattr(_tls, "s", None)
    if s is None:
        import requests
        s = requests.Session()
        s.headers.update({"User-Agent": "cmip6-sic-catalog/2.0"})
        _tls.s = s
    return s


def ripf_sort_key(member_id: str) -> tuple[int, int, int, int, str]:
    m = re.fullmatch(r"r(\d+)i(\d+)p(\d+)f(\d+)", member_id)
    if m:
        r, i, p, f = (int(x) for x in m.groups())
        return (r, i, p, f, member_id)
    return (999999, 999999, 999999, 999999, member_id)


def list_objects(prefix: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    token = None
    while True:
        params: dict[str, Any] = {"prefix": prefix, "maxResults": 1000}
        if token:
            params["pageToken"] = token
        r = session().get(GCS_LIST, params=params, timeout=(20, 120))
        r.raise_for_status()
        payload = r.json()
        items.extend(payload.get("items", []))
        token = payload.get("nextPageToken")
        if not token:
            break
    return items


def prefix_of(zstore: str) -> str:
    return zstore.replace("gs://cmip6/", "").strip("/") + "/"


def fetch_catalog() -> list[dict[str, str]]:
    r = session().get(CATALOG_URL, timeout=(20, 180))
    r.raise_for_status()
    return [
        x for x in csv.DictReader(io.StringIO(r.text))
        if x["activity_id"] == "CMIP"
        and x["experiment_id"] == "historical"
        and x["table_id"] == "SImon"
        and x["variable_id"] == "siconc"
    ]


def choose_store(rows: list[dict[str, str]]) -> tuple[dict[str, str], list[str]]:
    """Prefer native grid ``gn``, then the newest numeric version."""
    ordered = sorted(
        rows,
        key=lambda r: (r["grid_label"] != "gn", -int(str(r["version"]).lstrip("v") or 0)),
    )
    return ordered[0], [r["zstore"] for r in rows if r["zstore"] != ordered[0]["zstore"]]


def build(out_path: Path, workers: int = 24) -> dict[str, Any]:
    print("[1/4] 拉取 Pangeo CMIP6 清单", flush=True)
    rows = fetch_catalog()
    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        grouped[(r["source_id"], r["member_id"])].append(r)
    print(f"      {len(rows)} 个存储 / {len(grouped)} 个唯一成员", flush=True)

    selected = {key: choose_store(group) for key, group in grouped.items()}

    print(f"[2/4] 枚举 GCS 对象元数据 ({len(selected)} 个存储)", flush=True)
    objects_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(list_objects, prefix_of(row["zstore"])): key
            for key, (row, _) in selected.items()
        }
        for n, fut in enumerate(as_completed(futures), 1):
            objects_by_key[futures[fut]] = fut.result()
            if n % 100 == 0 or n == len(futures):
                print(f"      {n}/{len(futures)}", flush=True)

    print("[3/4] 组装成员与对象目录", flush=True)
    by_model: dict[str, list[str]] = defaultdict(list)
    for model, member in selected:
        by_model[model].append(member)

    members: list[dict[str, Any]] = []
    objects: list[dict[str, Any]] = []

    for model in sorted(by_model):
        ordered_mems = sorted(by_model[model], key=ripf_sort_key)
        primary_mem = ordered_mems[0]
        for member in ordered_mems:
            row, alternates = selected[(model, member)]
            ver = str(row["version"]).lstrip("v")
            vdir = f"v{ver}"
            grid = row["grid_label"]
            zarr_root = f"{model}/{member}/SImon/siconc/{grid}/{vdir}"

            raw = objects_by_key[(model, member)]
            pref = prefix_of(row["zstore"])
            model_objs = []
            for obj in raw:
                name = obj["name"]
                tail = name[len(pref):]
                digest = obj.get("md5Hash")
                etag = base64.b64decode(digest).hex() if digest else ""
                model_objs.append({
                    "object_key": "cmip6-pds/" + name,
                    "relative_path": f"{zarr_root}/{tail}",
                    "expected_bytes": int(obj["size"]),
                    "etag": etag,
                })
            objects.extend(model_objs)

            nbytes = sum(o["expected_bytes"] for o in model_objs)
            meta = MODEL_META.get(
                model,
                (row["institution_id"], model, 100, "100km", "100 km (~1°)", f"{grid} 网格"),
            )
            inst, fam, res_km, res_tier, res_label, grid_detail = meta

            is_high_res = model in HIGH_RES_LARGE_STORE or nbytes > 500 * 2**20
            is_partial = model == "EC-Earth3" and nbytes < 100 * 2**20
            notes = []
            if is_partial:
                notes.append("SMHI 大集合子成员，时间段为 1970–2014（非完整 1850–2014）")
            if res_tier == "25km":
                notes.append("0.25° (25 km) 涡允许高分辨率网格，单成员 1.8–2.2 GiB")
            elif model == "GFDL-ESM4":
                notes.append("0.5° (50 km) 中高分辨率网格，单成员约 690 MiB")
            if model in MODEL_NOTES:
                notes.append(MODEL_NOTES[model])
            if alternates:
                notes.append(f"上游存在 {len(alternates)} 个备选网格/版本，目录仅保留主版本")

            is_primary = member == primary_mem
            members.append({
                "model": model,
                "member": member,
                "institution": inst,
                "family": fam,
                "res_km": res_km,
                "res_tier": res_tier,
                "res_label": res_label,
                "grid_detail": grid_detail,
                "is_primary": is_primary,
                "is_diverse_core": is_primary and model in DIVERSE_CORE_MODELS,
                "is_high_res": is_high_res,
                "is_partial_period": is_partial,
                "table": "SImon",
                "variable": "siconc",
                "grid": grid,
                "version": ver,
                "n_objects": len(model_objs),
                "bytes": nbytes,
                "zarr_root": zarr_root,
                "note": "；".join(notes),
            })

    def preset_stats(pred):
        ms = [m for m in members if pred(m)]
        return {
            "models": len({m["model"] for m in ms}),
            "members": len(ms),
            "objects": sum(m["n_objects"] for m in ms),
            "bytes": sum(m["bytes"] for m in ms),
        }

    by_res_tier = {}
    for tier in ("25km", "50km", "100km", "250km"):
        ms_p = [m for m in members if m["is_primary"] and m["res_tier"] == tier]
        by_res_tier[tier] = {
            "models": len(ms_p),
            "single_member_bytes": sum(m["bytes"] for m in ms_p),
            "total_members": sum(1 for m in members if m["res_tier"] == tier),
        }

    catalog = {
        "schema": "cmip6-sic-catalog/v2",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "description": "CMIP6 historical 月平均海冰密集度（SImon/siconc）冻结下载目录",
        "caliber": {
            "activity": "CMIP",
            "experiment": "historical",
            "table": "SImon",
            "table_note": "月平均海冰变量（不含日平均 SIday）",
            "variable": "siconc",
            "variable_note": "标准海冰密集度变量；仅含 siconca 的模式（如 AWI-CM-1-1-MR）未收录",
            "units": "原始文件为 0–1 分数（1）或 0–100 百分比（%），读取与质检时按文件 units 属性归一至 0–1",
            "period": [1850, 2014],
            "period_partial": [1970, 2014],
            "period_start_tolerance_years": 1,
            "period_end_tolerance_years": 1,
            "expected_months": 1980,
            "qc_min_months": 1900,
            "qc_min_months_partial": 500,
            "sie_threshold": 0.15,
            "grid": "保留各模式原生或官方发布网格（gn / gr / gr1），分辨率覆盖 25 km (0.25°) 至 250 km (~1.5°–2°)",
        },
        "source": {
            "provider": "Pangeo CMIP6 公共云端 Zarr 镜像（CMIP6-PDS）",
            "bases": {
                "gcs": "https://storage.googleapis.com/cmip6/",
                "s3": "https://cmip6-pds.s3.amazonaws.com/",
            },
            "key_rule": "object_key 以 cmip6-pds/ 开头，拼接下载 URL 时去除该前缀",
            "derived_from": "Pangeo pangeo-cmip6.csv 与 GCS 对象元数据（size, md5Hash）",
            "verification": "全部对象均附带精确字节数（expected_bytes）与 32 位 MD5（etag）",
        },
        "totals": {
            "models": len({m["model"] for m in members}),
            "families": len({m["family"] for m in members}),
            "members": len(members),
            "objects": len(objects),
            "bytes": sum(o["expected_bytes"] for o in objects),
            "by_res_tier": by_res_tier,
            "presets": {
                "diverse": preset_stats(lambda m: m["is_diverse_core"]),
                "one-per-model-std": preset_stats(lambda m: m["is_primary"] and not m["is_high_res"]),
                "one-per-model": preset_stats(lambda m: m["is_primary"]),
                "all": preset_stats(lambda m: True),
            },
        },
        "members": members,
        "objects": objects,
    }

    print(f"[4/4] 写入 {out_path.name}", flush=True)
    out_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    t = catalog["totals"]
    print(
        f"[OK] {t['models']} 模式 / {t['members']} 成员 / {t['objects']} 对象 / "
        f"{t['bytes'] / 2**30:.2f} GiB",
        flush=True,
    )
    return catalog


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--workers", type=int, default=24)
    a = ap.parse_args()
    build(a.out, a.workers)


if __name__ == "__main__":
    main()
