#!/usr/bin/env python3
"""Download CMIP6 historical monthly sea ice concentration (SImon/siconc) Zarr stores.

Catalog-driven downloader backed by ``sic_catalog.json`` (57 models / 554 members /
20,312 objects / 92.43 GiB). Versions are frozen in the local catalog with exact
byte counts and 32-char MD5 ETags for every object.

Built-in presets (multi-model single-member recommended for ensemble diversity):
    diverse             28 independent model families x 1 primary member (5.06 GiB)
    one-per-model-std   52 models x 1 primary member, excluding >500 MiB stores (7.88 GiB)
    one-per-model       all 57 models x 1 primary member (16.22 GiB)
    all                 all 57 models x 554 members (92.43 GiB)

Usage:
    python CMIP6Download.py --list-presets
    python CMIP6Download.py --list-models
    python CMIP6Download.py --preset diverse --dry-run
    python CMIP6Download.py --preset diverse --out ./raw --workers 16 --rate-mib 8 --qc
    python CMIP6Download.py --preset one-per-model --resolution 25km --dry-run
    python CMIP6Download.py --model CESM2,EC-Earth3,IPSL-CM6A-LR --one-per-model --out ./raw
    python CMIP6Download.py --member AWI-ESM-1-1-LR/r1i1p1f1 --out ./raw

Dependencies: ``requests`` (required for download); ``numpy``, ``xarray``, ``zarr``,
``cftime`` (only required when ``--qc`` is enabled).
Exit codes: 0 success, 2 partial failure, 3 missing requests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import string
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASES = {
    "gcs": "https://storage.googleapis.com/cmip6/",
    "s3": "https://cmip6-pds.s3.amazonaws.com/",
}
KEY_PREFIXES = ("cmip6-pds/", "cmip6/")
HERE = Path(__file__).resolve().parent
DEFAULT_CATALOG = HERE / "sic_catalog.json"
DEFAULT_OUT = HERE / "raw"
STATE_FILE = "download_state.json"
QC_FILE = "qc_report.json"
PROGRESS_EVERY = 25

PRESET_CHOICES = ("diverse", "one-per-model-std", "one-per-model", "all")
RES_TIER_CHOICES = ("25km", "50km", "100km", "250km")

SEEK = "already_verified"
DONE = "downloaded_verified"
FAIL = "failed"

_session_local = threading.local()


class MissingDependencyError(RuntimeError):
    """Raised when ``requests`` is not installed."""


class RateLimiter:
    """Reservation-based shared token bucket across worker threads. rate<=0 disables it."""

    def __init__(self, rate_bps: float):
        self.rate_bps = rate_bps
        self._next = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_mib(cls, rate_mib: float) -> RateLimiter:
        return cls(rate_bps=rate_mib * 2**20 if rate_mib > 0 else 0.0)

    def acquire(self, nbytes: int) -> None:
        if self.rate_bps <= 0:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + nbytes / self.rate_bps
        delay = start - now
        if delay > 0:
            time.sleep(delay)


@dataclass(frozen=True)
class FetchConfig:
    out_root: Path
    source: str
    verify_md5: bool
    no_proxy: bool
    retries: int
    connect_timeout: int
    read_timeout: int
    chunk: int
    limiter: RateLimiter


@dataclass(frozen=True)
class Selection:
    members: list[dict[str, Any]]
    objects: list[dict[str, Any]]
    mode: str

    @property
    def n_models(self) -> int:
        return len({m["model"] for m in self.members})

    @property
    def n_members(self) -> int:
        return len(self.members)

    @property
    def nbytes(self) -> int:
        return sum(int(o["expected_bytes"]) for o in self.objects)


@dataclass
class FetchResult:
    object_key: str
    relative_path: str
    expected_bytes: int
    etag: str
    status: str
    actual_bytes: int = 0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


def log(tag: str, msg: str) -> None:
    print(f"[{tag}] {msg}", flush=True)


def session(no_proxy: bool):
    """One requests.Session per thread; imported lazily so dry-run/list need no deps."""
    s = getattr(_session_local, "session", None)
    if s is None:
        try:
            import requests
        except ImportError as exc:
            raise MissingDependencyError(
                "未检测到 requests，请先执行: pip install requests"
            ) from exc
        s = requests.Session()
        s.trust_env = not no_proxy
        s.headers.update({"User-Agent": "cmip6-sic-downloader/2.0"})
        s.mount(
            "https://",
            requests.adapters.HTTPAdapter(
                pool_connections=8, pool_maxsize=16, max_retries=0
            ),
        )
        _session_local.session = s
    return s


def url_for(source: str, object_key: str) -> str:
    key = object_key
    for prefix in KEY_PREFIXES:
        if key.startswith(prefix):
            key = key[len(prefix):]
            break
    return BASES[source] + key


def md5_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.md5()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def is_md5(etag: str) -> bool:
    return len(etag) == 32 and all(c in string.hexdigits for c in etag)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def member_of(obj: dict[str, Any]) -> tuple[str, str]:
    parts = obj["relative_path"].split("/")
    return parts[0], parts[1]


def parse_csv_arg(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


# ---------------------------------------------------------------- Inspection


def print_presets(catalog: dict[str, Any]) -> None:
    presets = catalog["totals"]["presets"]
    desc = {
        "diverse": "28 个独立家族各取 1 个代表模式主成员（40–100 km / ~0.4°–1°）",
        "one-per-model-std": "52 个常规体积模式各取 1 个主成员（排除 >500 MiB 高分辨率存储）",
        "one-per-model": "全部 57 个模式各取 1 个主成员（含 25 km / 0.25° 高分辨率）",
        "all": "全部 57 个模式的全部 554 个集合成员",
    }
    print(f"{'Preset':<20} {'Models':>6} {'Members':>8} {'Objects':>8} {'Size':>10}  说明")
    print("-" * 96)
    for name in PRESET_CHOICES:
        st = presets[name]
        print(
            f"{name:<20} {st['models']:>6d} {st['members']:>8d} {st['objects']:>8d} "
            f"{st['bytes'] / 2**30:>7.2f} GiB  {desc[name]}"
        )


def print_models(catalog: dict[str, Any]) -> None:
    by_model: dict[str, list[dict[str, Any]]] = {}
    for m in catalog["members"]:
        by_model.setdefault(m["model"], []).append(m)
    print(
        f"{'Model':<20} {'Primary':<10} {'Grid':<4} {'Resolution':<24} "
        f"{'1-Mem MiB':>10} {'Pool':>5} {'Diverse':<7} Institution"
    )
    print("-" * 116)
    for model in sorted(by_model):
        ms = by_model[model]
        prim = next((x for x in ms if x.get("is_primary")), ms[0])
        div = "yes" if prim.get("is_diverse_core") else "-"
        print(
            f"{model:<20} {prim['member']:<10} {prim['grid']:<4} {prim['res_label']:<24} "
            f"{prim['bytes'] / 2**20:>10.2f} {len(ms):>5d} {div:<7} {prim['institution']}"
        )


# ---------------------------------------------------------------- Selection


def select_objects(catalog: dict[str, Any], args: argparse.Namespace) -> Selection:
    all_members = catalog["members"]
    known_models = {m["model"] for m in all_members}
    known_labels = {f"{m['model']}/{m['member']}" for m in all_members}

    req_members = parse_csv_arg(args.member)
    req_models = parse_csv_arg(args.model)
    req_res = parse_csv_arg(args.resolution)

    unknown_members = [x for x in req_members if x not in known_labels]
    unknown_models = [x for x in req_models if x not in known_models]
    unknown_res = [x for x in req_res if x not in RES_TIER_CHOICES]
    if unknown_res:
        raise SystemExit(
            f"无效的 --resolution 档位: {', '.join(unknown_res)}；可选: {', '.join(RES_TIER_CHOICES)}"
        )
    if unknown_members:
        log("WARN", f"目录中不存在以下成员，已忽略: {', '.join(unknown_members)}")
    if unknown_models:
        log("WARN", f"目录中不存在以下模式，已忽略: {', '.join(unknown_models)}")

    if req_members:
        wanted = set(req_members)
        picked_members = [m for m in all_members if f"{m['model']}/{m['member']}" in wanted]
        mode = "member"
    elif req_models:
        wanted = set(req_models)
        picked_members = [m for m in all_members if m["model"] in wanted]
        mode = "model"
    else:
        preset = args.preset or "diverse"
        if preset == "diverse":
            picked_members = [m for m in all_members if m.get("is_diverse_core")]
        elif preset == "one-per-model-std":
            picked_members = [
                m for m in all_members if m.get("is_primary") and not m.get("is_high_res")
            ]
        elif preset == "one-per-model":
            picked_members = [m for m in all_members if m.get("is_primary")]
        else:
            picked_members = list(all_members)
        mode = f"preset:{preset}"

    if args.one_per_model and not req_members:
        seen_models: set[str] = set()
        deduped = []
        for m in picked_members:
            if m["model"] not in seen_models:
                seen_models.add(m["model"])
                deduped.append(m)
        picked_members = deduped

    if req_res:
        res_set = set(req_res)
        picked_members = [m for m in picked_members if m.get("res_tier") in res_set]

    if args.max_size_mib > 0:
        limit_bytes = int(args.max_size_mib * 2**20)
        picked_members = [m for m in picked_members if int(m["bytes"]) <= limit_bytes]

    picked_keys = {(m["model"], m["member"]) for m in picked_members}
    objects = [o for o in catalog["objects"] if member_of(o) in picked_keys]
    if args.max_objects > 0:
        objects = objects[: args.max_objects]
    return Selection(picked_members, objects, mode)


# ---------------------------------------------------------------- Download


def verified(path: Path, expect: int, cfg: FetchConfig, etag: str) -> bool:
    if not path.is_file() or path.stat().st_size != expect:
        return False
    return not (cfg.verify_md5 and is_md5(etag)) or md5_of(path, cfg.chunk) == etag


def fetch_one(obj: dict[str, Any], cfg: FetchConfig) -> FetchResult:
    sess = session(cfg.no_proxy)
    tgt = cfg.out_root / obj["relative_path"]
    part = tgt.with_name(tgt.name + ".part")
    expect = int(obj["expected_bytes"])
    etag = str(obj.get("etag", "")).strip('"')
    result = FetchResult(obj["object_key"], obj["relative_path"], expect, etag, SEEK, expect)

    tgt.parent.mkdir(parents=True, exist_ok=True)
    if verified(tgt, expect, cfg, etag):
        return result
    tgt.unlink(missing_ok=True)

    url = url_for(cfg.source, obj["object_key"])
    timeout = (cfg.connect_timeout, cfg.read_timeout)
    error = ""

    for attempt in range(1, cfg.retries + 1):
        have = part.stat().st_size if part.is_file() else 0
        if have == expect:
            if verified(part, expect, cfg, etag):
                os.replace(part, tgt)
                result.status = DONE
                return result
            part.unlink(missing_ok=True)
            have = 0
        elif have > expect:
            part.unlink(missing_ok=True)
            have = 0

        try:
            headers = {"Range": f"bytes={have}-"} if have else None
            with sess.get(url, headers=headers, stream=True, timeout=timeout) as resp:
                if resp.status_code == 416:
                    part.unlink(missing_ok=True)
                    raise OSError("HTTP 416 Range Not Satisfiable (已清理残片)")
                if resp.status_code not in (200, 206):
                    raise OSError(f"HTTP {resp.status_code}")
                if have and resp.status_code == 200:
                    have = 0
                with part.open("wb" if have == 0 else "ab") as fh:
                    for block in resp.iter_content(cfg.chunk):
                        if block:
                            cfg.limiter.acquire(len(block))
                            fh.write(block)

            actual = part.stat().st_size
            if actual != expect:
                part.unlink(missing_ok=True)
                raise OSError(f"length {actual} != {expect}")
            if cfg.verify_md5 and is_md5(etag) and md5_of(part, cfg.chunk) != etag:
                part.unlink(missing_ok=True)
                raise OSError("ETag/MD5 mismatch")

            os.replace(part, tgt)
            result.status = DONE
            return result
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"[:300]
            if attempt < cfg.retries:
                time.sleep(min(30, 2**attempt))

    result.status = FAIL
    result.actual_bytes = part.stat().st_size if part.is_file() else 0
    result.error = error
    return result


# ---------------------------------------------------------------- QC


def open_zarr_compat(xr, root: Path):
    consolidated = (root / ".zmetadata").is_file()
    try:
        return xr.open_zarr(str(root), consolidated=consolidated, use_cftime=True)
    except TypeError:
        return xr.open_zarr(str(root), consolidated=consolidated)


def year_of(value: Any) -> int | None:
    """Extract a year from datetime64 / cftime / string time coordinates."""
    text = str(value)
    match = re.match(r"(\d{4})", text)
    return int(match.group(1)) if match else None


def scan_siconc(da, threshold_raw: float, block_months: int) -> dict[str, Any]:
    """Scan siconc in time blocks using the native dtype; no full-array materialization.

    Statistics are accumulated on raw values, so peak memory stays at one
    decompressed Zarr chunk instead of the entire 1980-month cube. Unit scaling
    is applied to the scalar extrema afterwards.
    """
    import numpy as np

    n = int(da.shape[0])
    total = 0
    finite_count = 0
    raw_min: float | None = None
    raw_max: float | None = None
    ice_found = False
    for start in range(0, n, block_months):
        block = da.isel(time=slice(start, start + block_months)).values
        finite = np.isfinite(block)
        count = int(finite.sum())
        total += finite.size
        finite_count += count
        if count:
            block_min = float(block[finite].min())
            block_max = float(block[finite].max())
            raw_min = block_min if raw_min is None else min(raw_min, block_min)
            raw_max = block_max if raw_max is None else max(raw_max, block_max)
            if np.any(block[finite] > threshold_raw):
                ice_found = True

    return {
        "finite_fraction": round(finite_count / total, 6) if total else 0.0,
        "raw_min": raw_min,
        "raw_max": raw_max,
        "has_ice": ice_found,
    }


def qc_members(
    catalog: dict[str, Any],
    out_root: Path,
    selected: set[tuple[str, str]],
    block_months: int = 12,
) -> dict[str, Any]:
    """Validate downloaded Zarr stores against the catalog's time windows and value range."""
    try:
        import xarray as xr
    except ImportError:
        return {
            "status": "skipped",
            "reason": "未安装 numpy / xarray，跳过 Zarr 质检",
            "members": {},
            "n_pass": 0,
            "n_fail": 0,
        }

    cal = catalog["caliber"]
    period_full = [int(x) for x in cal.get("period", [1850, 2014])]
    period_partial = [int(x) for x in cal.get("period_partial", [1970, 2014])]
    tol_start = int(cal.get("period_start_tolerance_years", 1))
    tol_end = int(cal.get("period_end_tolerance_years", 1))
    min_full = int(cal.get("qc_min_months", 1900))
    min_partial = int(cal.get("qc_min_months_partial", 500))
    sie_thr = float(cal.get("sie_threshold", 0.15))
    expected_months = int(cal.get("expected_months", 1980))

    report: dict[str, Any] = {
        "status": "ok",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(),
        "criteria": {
            "period_full": period_full,
            "period_partial": period_partial,
            "time_tolerance_years": {"start": tol_start, "end": tol_end},
            "n_months_min_full": min_full,
            "n_months_min_partial": min_partial,
            "n_months_nominal": expected_months,
            "finite_fraction_min": 0.5,
            "fraction_range": [0.0, 1.01],
            "ice_threshold": sie_thr,
            "qc_block_months": block_months,
        },
        "members": {},
    }

    for m in catalog["members"]:
        key = (m["model"], m["member"])
        if key not in selected:
            continue
        root = out_root / m["zarr_root"]
        if not root.is_dir():
            continue

        label = f"{m['model']}/{m['member']}"
        is_partial = bool(m.get("is_partial_period"))
        window = period_partial if is_partial else period_full
        min_months = min_partial if is_partial else min_full
        ds = None
        try:
            ds = open_zarr_compat(xr, root)
            if "siconc" not in ds:
                raise ValueError("siconc 变量缺失")
            da = ds["siconc"]
            time_vals = ds["time"].values
            n = int(da.shape[0])
            units = str(da.attrs.get("units", ""))
            scale = 0.01 if units.strip().lower() in ("%", "percent") else 1.0

            first_year = year_of(time_vals[0]) if n else None
            last_year = year_of(time_vals[-1]) if n else None
            start_ok = first_year is not None and abs(first_year - window[0]) <= tol_start
            end_ok = last_year is not None and abs(last_year - window[1]) <= tol_end
            time_ok = start_ok and end_ok

            stats = scan_siconc(da, sie_thr / scale, block_months)
            min_fraction = None if stats["raw_min"] is None else stats["raw_min"] * scale
            max_fraction = None if stats["raw_max"] is None else stats["raw_max"] * scale
            item: dict[str, Any] = {
                "shape": list(da.shape),
                "res_label": m.get("res_label", ""),
                "n_months": n,
                "time_first": str(time_vals[0])[:10] if n else None,
                "time_last": str(time_vals[-1])[:10] if n else None,
                "time_window_expected": window,
                "time_window_ok": time_ok,
                "time_start_ok": start_ok,
                "time_end_ok": end_ok,
                "is_partial_period": is_partial,
                "units_raw": units,
                "scale_to_fraction": scale,
                "finite_fraction": stats["finite_fraction"],
                "min_fraction": min_fraction,
                "max_fraction": max_fraction,
                "has_ice": stats["has_ice"],
            }
            item["pass"] = (
                n >= min_months
                and time_ok
                and item["finite_fraction"] > 0.5
                and item["has_ice"]
                and min_fraction is not None
                and min_fraction >= -1e-3
                and max_fraction is not None
                and max_fraction <= 1.01
            )
        except Exception as exc:  # noqa: BLE001
            item = {"pass": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        finally:
            if ds is not None:
                ds.close()
        report["members"][label] = item

    report["n_pass"] = sum(1 for v in report["members"].values() if v.get("pass"))
    report["n_fail"] = sum(1 for v in report["members"].values() if not v.get("pass"))
    return report


# ---------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Download CMIP6 historical SImon/siconc Zarr stores",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--manifest", type=Path, default=DEFAULT_CATALOG, help="catalog JSON path")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="download root directory")
    p.add_argument("--source", choices=list(BASES), default="gcs", help="cloud mirror")
    p.add_argument(
        "--preset",
        choices=PRESET_CHOICES,
        default=None,
        help="built-in selection preset (defaults to diverse if --model/--member omitted)",
    )
    p.add_argument("--model", default="", metavar="MODEL,...", help="filter by source_id")
    p.add_argument(
        "--member",
        default="",
        metavar="MODEL/MEMBER,...",
        help="comma-separated MODEL/MEMBER list (highest priority)",
    )
    p.add_argument(
        "--one-per-model",
        action="store_true",
        help="keep only the primary member per selected model",
    )
    p.add_argument(
        "--resolution",
        default="",
        metavar="TIER,...",
        help="filter by resolution tier: 25km,50km,100km,250km",
    )
    p.add_argument(
        "--max-size-mib",
        type=float,
        default=0.0,
        help="skip members larger than N MiB (0 = no limit)",
    )
    p.add_argument("--workers", type=int, default=16, help="concurrent download threads")
    p.add_argument("--rate-mib", type=float, default=6.0, help="shared rate limit MiB/s (0 = unlimited)")
    p.add_argument("--retries", type=int, default=3, help="retry attempts per object")
    p.add_argument("--connect-timeout", type=int, default=15, help="HTTP connect timeout (s)")
    p.add_argument("--read-timeout", type=int, default=180, help="HTTP read timeout (s)")
    p.add_argument("--chunk", type=int, default=1 << 20, help="stream chunk size in bytes")
    p.add_argument("--no-verify-md5", action="store_true", help="check byte length only")
    p.add_argument("--no-proxy", action="store_true", help="ignore environment proxy settings")
    p.add_argument("--max-objects", type=int, default=0, help="process first N objects only")
    p.add_argument("--dry-run", action="store_true", help="print plan without downloading")
    p.add_argument("--qc", action="store_true", help="validate Zarr stores after download")
    p.add_argument(
        "--qc-block-months",
        type=int,
        default=12,
        help="time block size for memory-bounded QC",
    )
    p.add_argument("--list-presets", action="store_true", help="show built-in presets and exit")
    p.add_argument("--list-models", action="store_true", help="show all 57 models and exit")
    return p


def validate(args: argparse.Namespace) -> None:
    for name in ("workers", "retries", "connect_timeout", "read_timeout", "chunk"):
        if getattr(args, name) < 1:
            raise SystemExit(f"--{name.replace('_', '-')} 必须 >= 1")
    if args.rate_mib < 0:
        raise SystemExit("--rate-mib 必须 >= 0")
    if args.max_size_mib < 0:
        raise SystemExit("--max-size-mib 必须 >= 0")
    if args.qc_block_months < 1:
        raise SystemExit("--qc-block-months 必须 >= 1")
    if not args.manifest.is_file():
        raise SystemExit(f"目录文件不存在: {args.manifest}")


def main() -> None:
    args = build_parser().parse_args()
    validate(args)
    catalog = json.loads(args.manifest.read_text(encoding="utf-8"))

    if args.list_presets:
        print_presets(catalog)
        return
    if args.list_models:
        print_models(catalog)
        return

    selection = select_objects(catalog, args)
    log(
        "PLAN",
        f"source={args.source} mode={selection.mode} "
        f"models={selection.n_models} members={selection.n_members} "
        f"objects={len(selection.objects)} size={selection.nbytes / 2**30:.2f} GiB",
    )
    if args.dry_run:
        for m in selection.members[:35]:
            print(
                f"  {m['model']:<20} {m['member']:<10} {m['grid']:<4} "
                f"{m['res_label']:<24} {m['bytes'] / 2**20:>8.2f} MiB  ({m['n_objects']} objs)"
            )
        if len(selection.members) > 35:
            print(f"  ... 其余 {len(selection.members) - 35} 个成员")
        return
    if not selection.objects:
        log("DONE", "无匹配下载对象")
        return

    cfg = FetchConfig(
        out_root=args.out,
        source=args.source,
        verify_md5=not args.no_verify_md5,
        no_proxy=args.no_proxy,
        retries=args.retries,
        connect_timeout=args.connect_timeout,
        read_timeout=args.read_timeout,
        chunk=args.chunk,
        limiter=RateLimiter.from_mib(args.rate_mib),
    )
    try:
        session(args.no_proxy)
    except MissingDependencyError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(3)

    started = time.time()
    results: list[FetchResult] = []
    counts = {SEEK: 0, DONE: 0, FAIL: 0}
    fresh_bytes = 0
    lock = threading.Lock()

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(fetch_one, o, cfg) for o in selection.objects]
        for future in as_completed(futures):
            res = future.result()
            with lock:
                results.append(res)
                counts[res.status] += 1
                if res.status == DONE:
                    fresh_bytes += res.actual_bytes
                total = sum(counts.values())
                if total % PROGRESS_EVERY == 0 or total == len(selection.objects):
                    rate = fresh_bytes / max(1e-6, time.time() - started) / 2**20
                    log(
                        "DL",
                        f"{total}/{len(selection.objects)} ok={counts[DONE]} "
                        f"skip={counts[SEEK]} fail={counts[FAIL]} "
                        f"{fresh_bytes / 2**30:.2f} GiB {rate:.2f} MiB/s",
                    )

    elapsed = round(time.time() - started, 1)
    args.out.mkdir(parents=True, exist_ok=True)
    state = {
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
        "manifest": str(args.manifest),
        "source": args.source,
        "mode": selection.mode,
        "models_selected": selection.n_models,
        "members_selected": selection.n_members,
        "objects_selected": len(selection.objects),
        "downloaded": counts[DONE],
        "already_verified": counts[SEEK],
        "failed": counts[FAIL],
        "failures": [r.as_dict() for r in results if r.status == FAIL][:200],
        "elapsed_sec": elapsed,
    }
    write_json(args.out / STATE_FILE, state)

    if args.qc:
        report = qc_members(
            catalog,
            args.out,
            {member_of(o) for o in selection.objects},
            args.qc_block_months,
        )
        write_json(args.out / QC_FILE, report)
        log("QC", f"pass={report['n_pass']} fail={report['n_fail']} status={report['status']}")

    rate = fresh_bytes / max(1e-6, elapsed) / 2**20
    log(
        "DONE",
        f"ok={counts[DONE]} skip={counts[SEEK]} fail={counts[FAIL]} "
        f"{fresh_bytes / 2**30:.2f} GiB {rate:.2f} MiB/s state={args.out / STATE_FILE}",
    )
    if counts[FAIL]:
        sys.exit(2)


if __name__ == "__main__":
    main()
