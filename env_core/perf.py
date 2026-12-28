"""Lightweight Performance Telemetry & Regression Benchmark Suite (`env_core.perf`).

Provides:
  1. Ultra-low-overhead JSONL stage telemetry (`record_perf`, `timed_stage`) targeting
     `< 0.05 ms` overhead per record (disabled cleanly via `VERIMENT_PERF_DISABLE=1`).
  2. Bottleneck leaderboard aggregator (`summarize_telemetry`) reporting p50 / p95 / max /
     total_ms per stage from `<veriment_home>/perf_telemetry.jsonl`.
  3. Fast deterministic synthetic regression benchmarks (`run_benchmarks` / `env-bench`, <= 5 s):
       - 20-body CAD assembly XY spatial grid + Tier-A fast assembleability audit
       - 16-tool Tier-B cold + 1-body incremental edit (`IncrementalAssembleabilitySession`)
       - Zero-crater Garland-Heckbert QEM `decimate_cad_for_viewer` + cached-gzip `build_cad_scene`
       - `build_review_app_html` bundle size check (`< 1,048,576` bytes = 1 MiB)
"""

from __future__ import annotations

import argparse
import atexit
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Sequence


REVIEW_APP_BUDGET_BYTES = 1_048_576  # 1 MiB strict MCP App budget
TELEMETRY_MAX_BYTES = 5 * 1024 * 1024  # Rotate perf_telemetry.jsonl at 5 MiB

_CREATED_DIRS: set[str] = set()
_HANDLE_LOCK = threading.Lock()
_OPEN_HANDLES: Dict[str, Any] = {}
_WRITE_COUNTS: Dict[str, int] = {}
_CACHED_DEFAULT_ENV: Optional[str] = None
_CACHED_DEFAULT_PATH: Optional[Path] = None


def _perf_disabled() -> bool:
    return os.environ.get("VERIMENT_PERF_DISABLE", "").strip().lower() in ("1", "true", "yes", "on")


def default_telemetry_path() -> Path:
    global _CACHED_DEFAULT_ENV, _CACHED_DEFAULT_PATH
    override = os.environ.get("VERIMENT_HOME", "").strip()
    if _CACHED_DEFAULT_PATH is not None and _CACHED_DEFAULT_ENV == override:
        return _CACHED_DEFAULT_PATH
    _CACHED_DEFAULT_ENV = override
    if override:
        _CACHED_DEFAULT_PATH = Path(override).expanduser() / "perf_telemetry.jsonl"
    else:
        _CACHED_DEFAULT_PATH = Path.home() / ".veriment" / "perf_telemetry.jsonl"
    return _CACHED_DEFAULT_PATH


def close_telemetry(telemetry_path: Optional[str | Path] = None) -> None:
    """Flush and close cached telemetry file handle(s) cleanly (safe before unlink/cleanup on Windows)."""
    with _HANDLE_LOCK:
        if telemetry_path is not None:
            key = str(Path(telemetry_path))
            fh = _OPEN_HANDLES.pop(key, None)
            if fh is not None:
                try:
                    fh.flush()
                    fh.close()
                except Exception:
                    pass
            return
        for key in list(_OPEN_HANDLES.keys()):
            fh = _OPEN_HANDLES.pop(key, None)
            if fh is not None:
                try:
                    fh.flush()
                    fh.close()
                except Exception:
                    pass


atexit.register(close_telemetry)


def _rotate_if_oversized(path: Path) -> None:
    """Rotate telemetry JSONL to `.1.jsonl` when it exceeds `TELEMETRY_MAX_BYTES`."""
    try:
        if not path.is_file() or path.stat().st_size < TELEMETRY_MAX_BYTES:
            return
    except OSError:
        return
    key = str(path)
    fh = _OPEN_HANDLES.pop(key, None)
    if fh is not None:
        try:
            fh.flush()
            fh.close()
        except Exception:
            pass
    backup = path.with_name(f"{path.stem}.1{path.suffix}")
    try:
        os.replace(path, backup)
    except OSError:
        pass


def _get_open_handle(path: Path) -> Any:
    key = str(path)
    fh = _OPEN_HANDLES.get(key)
    if fh is not None and not fh.closed:
        return fh
    parent_str = str(path.parent)
    if parent_str not in _CREATED_DIRS:
        path.parent.mkdir(parents=True, exist_ok=True)
        _CREATED_DIRS.add(parent_str)
    _rotate_if_oversized(path)
    fh = open(path, "a", encoding="utf-8", buffering=1)
    _OPEN_HANDLES[key] = fh
    return fh


def record_perf(
    stage: str,
    elapsed_ms: float,
    *,
    telemetry_path: Optional[str | Path] = None,
    **meta: Any,
) -> bool:
    """Append one compact JSONL performance telemetry line (<0.05 ms hot path).

    Uses a thread-safe line-buffered handle so every record is immediately visible on disk
    without per-call open/close syscall overhead. Disabled cleanly when `VERIMENT_PERF_DISABLE=1`.
    Never raises into caller code.
    """
    if _perf_disabled():
        return False

    try:
        p = Path(telemetry_path) if telemetry_path is not None else default_telemetry_path()
        rec: Dict[str, Any] = {
            "ts": round(time.time(), 3),
            "stage": str(stage),
            "elapsed_ms": round(float(elapsed_ms), 4),
        }
        if meta:
            rec["meta"] = meta
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        with _HANDLE_LOCK:
            key = str(p)
            cnt = _WRITE_COUNTS.get(key, 0) + 1
            _WRITE_COUNTS[key] = cnt
            if cnt % 256 == 0:
                _rotate_if_oversized(p)
            fh = _get_open_handle(p)
            try:
                fh.write(line)
            except Exception:
                # Close and discard stale handle before reopening once
                stale = _OPEN_HANDLES.pop(key, None)
                if stale is not None:
                    try:
                        stale.close()
                    except Exception:
                        pass
                fh = _get_open_handle(p)
                fh.write(line)
        return True
    except Exception:
        return False


@contextmanager
def timed_stage(
    stage: str,
    *,
    telemetry_path: Optional[str | Path] = None,
    **meta: Any,
) -> Iterator[Dict[str, Any]]:
    """Context manager measuring wall time of `stage` and logging it via `record_perf`."""
    info: Dict[str, Any] = {"stage": str(stage), "elapsed_ms": 0.0, "meta": dict(meta)}
    t0 = time.perf_counter()
    try:
        yield info
    finally:
        dt_ms = (time.perf_counter() - t0) * 1000.0
        info["elapsed_ms"] = round(dt_ms, 4)
        record_perf(stage, dt_ms, telemetry_path=telemetry_path, **info["meta"])


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(k))
    hi = min(len(sorted_vals) - 1, int(math.ceil(k)))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = k - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def summarize_telemetry(
    telemetry_path: Optional[str | Path] = None,
    top_n: int = 8,
) -> Dict[str, Any]:
    """Compute per-stage p50 / p95 / max / total_ms bottleneck leaderboard from JSONL telemetry."""
    p = Path(telemetry_path) if telemetry_path is not None else default_telemetry_path()
    by_stage: Dict[str, List[float]] = {}
    total_records = 0

    if p.is_file():
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as fh:
                for raw in fh:
                    s = raw.strip()
                    if not s:
                        continue
                    try:
                        obj = json.loads(s)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    st = obj.get("stage")
                    ms = obj.get("elapsed_ms")
                    if st is None or ms is None:
                        continue
                    try:
                        val = float(ms)
                    except (TypeError, ValueError):
                        continue
                    by_stage.setdefault(str(st), []).append(val)
                    total_records += 1
        except OSError:
            pass

    rows: List[Dict[str, Any]] = []
    for st, vals in by_stage.items():
        vals_sorted = sorted(vals)
        tot = sum(vals_sorted)
        rows.append(
            {
                "stage": st,
                "count": len(vals_sorted),
                "p50_ms": round(_percentile(vals_sorted, 50.0), 3),
                "p95_ms": round(_percentile(vals_sorted, 95.0), 3),
                "max_ms": round(vals_sorted[-1], 3),
                "mean_ms": round(tot / len(vals_sorted), 3),
                "total_ms": round(tot, 3),
            }
        )

    rows.sort(key=lambda r: r["total_ms"], reverse=True)
    return {
        "telemetry_path": str(p),
        "total_records": total_records,
        "unique_stages": len(rows),
        "leaderboard": rows[: max(1, int(top_n))] if rows else [],
    }


# ---------------------------------------------------------------------------
# Fast Deterministic Synthetic Regression Benchmarks (`run_benchmarks`)
# ---------------------------------------------------------------------------

def _build_synthetic_20body_assembly():
    """Build a deterministic 20-body synthetic 650x500 mm mechanical frame assembly + 8 fasteners."""
    import trimesh

    bodies: Dict[str, trimesh.Trimesh] = {}

    # Base chassis plate (650 x 500 x 8 mm)
    base = trimesh.creation.box(extents=[650.0, 500.0, 8.0])
    base.apply_translation([0.0, 0.0, 4.0])
    bodies["Chassis_Base"] = base

    # Perimeter frame rails (4 bodies)
    wall_specs = [
        ("Wall_North", [650.0, 12.0, 55.0], [0.0, 244.0, 35.5]),
        ("Wall_South", [650.0, 12.0, 55.0], [0.0, -244.0, 35.5]),
        ("Wall_East", [12.0, 476.0, 55.0], [319.0, 0.0, 35.5]),
        ("Wall_West", [12.0, 476.0, 55.0], [-319.0, 0.0, 35.5]),
    ]
    for name, ext, pos in wall_specs:
        m = trimesh.creation.box(extents=ext)
        m.apply_translation(pos)
        bodies[name] = m

    # 12 localized corner/internal mounting brackets arranged across the 650x500 frame
    idx = 0
    for gx in (-260.0, -90.0, 90.0, 260.0):
        for gy in (-170.0, 0.0, 170.0):
            idx += 1
            b = trimesh.creation.box(extents=[28.0, 22.0, 26.0])
            b.apply_translation([gx, gy, 21.0])
            bodies[f"Bracket_{idx:02d}"] = b

    # 3 overhead gantry bridges (creating realistic partial headroom obstructions)
    for k, rx in enumerate((-180.0, 0.0, 180.0), start=1):
        rib = trimesh.creation.box(extents=[24.0, 460.0, 10.0])
        rib.apply_translation([rx, 0.0, 68.0])
        bodies[f"Gantry_Rib_{k:02d}"] = rib

    assert len(bodies) == 20

    fasteners: List[Dict[str, Any]] = [
        {"name": "M3_Open_NE", "origin_xyz": [280.0, 210.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M3_Open_NW", "origin_xyz": [-280.0, 210.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M3_Open_SE", "origin_xyz": [280.0, -210.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M3_Open_SW", "origin_xyz": [-280.0, -210.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M3_UnderRib_C", "origin_xyz": [0.0, 90.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M3_UnderRib_E", "origin_xyz": [180.0, -90.0, 8.2], "axis_dir": [0.0, 0.0, 1.0], "size": "M3", "ignore_bodies": ["Chassis_Base"]},
        {"name": "M4_Side_E", "origin_xyz": [326.0, 80.0, 32.0], "axis_dir": [1.0, 0.0, 0.0], "size": "M4", "ignore_bodies": ["Wall_East"]},
        {"name": "M4_Side_W", "origin_xyz": [-326.0, 80.0, 32.0], "axis_dir": [-1.0, 0.0, 0.0], "size": "M4", "ignore_bodies": ["Wall_West"]},
    ]
    return bodies, fasteners


def _build_highpoly_cad_mesh():
    """Build a deterministic ~16k-face watertight smooth CAD mesh for QEM decimation."""
    import trimesh

    # Watertight subdivided icosphere-flange (20,480 faces) so QEM cleanly reduces to target_count
    dome = trimesh.creation.icosphere(subdivisions=5, radius=42.0)
    dome.vertices[:, 2] *= 0.45
    return dome


def run_benchmarks(
    enforce_budgets: bool = True,
    *,
    print_report: bool = True,
    telemetry_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Run all 4 fast deterministic synthetic regression benchmarks (<= 5 s total)."""
    from env_core.assembleability import (
        IncrementalAssembleabilitySession,
        _prepare_obstacles,
        audit_assembleability_fast,
    )
    from env_core.live_viewer import build_cad_scene, decimate_cad_for_viewer
    from env_core.review_widget import build_review_app_html

    t_suite0 = time.perf_counter()
    results: List[Dict[str, Any]] = []

    bodies, fasteners = _build_synthetic_20body_assembly()

    # 1. 20-body synthetic CAD assembly XY spatial grid + Tier-A fast audit
    with timed_stage("bench.tier_a_20body", telemetry_path=telemetry_path) as t1:
        _prepare_obstacles(bodies)
        fast_rep = audit_assembleability_fast(fasteners, bodies)
    budget_1 = 250.0
    results.append(
        {
            "id": "tier_a_20body",
            "label": "20-body XY grid + Tier-A fast audit",
            "metric_value": round(t1["elapsed_ms"], 2),
            "unit": "ms",
            "budget": budget_1,
            "passed": t1["elapsed_ms"] <= budget_1,
            "detail": f"status={fast_rep['status']} fasteners={len(fasteners)} bodies={len(bodies)}",
        }
    )

    # 2. 16-tool Tier-B cold + 1-body incremental edit
    sess = IncrementalAssembleabilitySession(shop_tier="maker")
    with timed_stage("bench.tier_b_cold", telemetry_path=telemetry_path) as t2_cold:
        cold_rep = sess.audit_iteration(fasteners, bodies, label="Cold")

    # Mutate 1 localized bracket far from most fasteners
    bodies_edit = dict(bodies)
    moved = bodies["Bracket_01"].copy()
    moved.apply_translation([0.0, 0.0, 4.0])
    bodies_edit["Bracket_01"] = moved

    with timed_stage("bench.tier_b_incremental", telemetry_path=telemetry_path) as t2_inc:
        inc_rep = sess.audit_iteration(fasteners, bodies_edit, label="Edit_1Body")

    budget_2_cold = 3000.0
    budget_2_inc = 350.0
    results.append(
        {
            "id": "tier_b_cold",
            "label": "16-tool Tier-B cold audit (20 bodies)",
            "metric_value": round(t2_cold["elapsed_ms"], 2),
            "unit": "ms",
            "budget": budget_2_cold,
            "passed": t2_cold["elapsed_ms"] <= budget_2_cold,
            "detail": f"recomputed={len(cold_rep['recomputed_fasteners'])}/{len(fasteners)}",
        }
    )
    results.append(
        {
            "id": "tier_b_incremental",
            "label": "16-tool Tier-B 1-body incremental edit",
            "metric_value": round(t2_inc["elapsed_ms"], 2),
            "unit": "ms",
            "budget": budget_2_inc,
            "passed": (t2_inc["elapsed_ms"] <= budget_2_inc) and (inc_rep["cached_fasteners"] > 0),
            "detail": f"cached={inc_rep['cached_fasteners']}/{len(fasteners)} changed={inc_rep['changed_bodies']}",
        }
    )

    # 3. Garland-Heckbert QEM decimate_cad_for_viewer + cached-gzip build_cad_scene
    hi_mesh = _build_highpoly_cad_mesh()
    orig_faces = len(hi_mesh.faces)
    with timed_stage("bench.qem_decimate", telemetry_path=telemetry_path) as t3_qem:
        lod_mesh = decimate_cad_for_viewer(hi_mesh, max_faces=4500, agg=5)

    pack_cache: Dict[str, Any] = {}
    scene_meshes = {"Flange_HiPoly": lod_mesh, "Chassis_Base": bodies["Chassis_Base"], "Wall_North": bodies["Wall_North"]}
    with timed_stage("bench.scene_pack_cold", telemetry_path=telemetry_path) as t3_cold:
        sc_cold = build_cad_scene(scene_meshes, fast_indexed=True, body_pack_cache=pack_cache)
    with timed_stage("bench.scene_pack_warm", telemetry_path=telemetry_path) as t3_warm:
        sc_warm = build_cad_scene(scene_meshes, fast_indexed=True, body_pack_cache=pack_cache)

    budget_3_qem = 1500.0
    budget_3_warm = 60.0
    results.append(
        {
            "id": "qem_decimate",
            "label": "QEM decimate_cad_for_viewer",
            "metric_value": round(t3_qem["elapsed_ms"], 2),
            "unit": "ms",
            "budget": budget_3_qem,
            "passed": t3_qem["elapsed_ms"] <= budget_3_qem,
            "detail": f"faces {orig_faces} -> {len(lod_mesh.faces)}",
        }
    )
    results.append(
        {
            "id": "scene_pack_cached_gzip",
            "label": "Cached-gzip build_cad_scene (warm)",
            "metric_value": round(t3_warm["elapsed_ms"], 2),
            "unit": "ms",
            "budget": budget_3_warm,
            "passed": (t3_warm["elapsed_ms"] <= budget_3_warm) and (len(sc_warm["bodies"]) == len(sc_cold["bodies"])),
            "detail": f"cold={t3_cold['elapsed_ms']:.1f}ms warm={t3_warm['elapsed_ms']:.1f}ms bodies={len(sc_warm['bodies'])}",
        }
    )

    # 4. build_review_app_html bundle size check (< 1,048,576 bytes)
    with timed_stage("bench.review_app_html", telemetry_path=telemetry_path) as t4:
        html_str = build_review_app_html(standalone_payload=None)
        html_bytes = len(html_str.encode("utf-8"))
    results.append(
        {
            "id": "review_app_html_size",
            "label": "build_review_app_html bundle size",
            "metric_value": html_bytes,
            "unit": "bytes",
            "budget": REVIEW_APP_BUDGET_BYTES,
            "passed": html_bytes < REVIEW_APP_BUDGET_BYTES,
            "detail": f"{html_bytes / 1024.0:.1f} KiB / {REVIEW_APP_BUDGET_BYTES / 1024.0:.0f} KiB ({t4['elapsed_ms']:.1f}ms)",
        }
    )

    # 5. Lifecycle hook PostToolUse read-only fast-path latency regression gate (<= 50 ms)
    import tempfile as _tf
    from env_core import agent_hooks as _ah

    with _tf.TemporaryDirectory(prefix="veriment_bench_hook_") as td:
        td_p = Path(td)
        (td_p / "system.yaml").write_text("project:\n  id: bench\n  name: Bench\n", encoding="utf-8")
        (td_p / ".git").mkdir()
        payload = {"cwd": str(td_p), "conversationId": "bench", "toolCall": {"name": "read_file", "args": {"Path": "system.yaml"}}}
        # Warm one call then measure 20-call average
        _ah.run_hook_event("post-tool", "antigravity", payload)
        with timed_stage("bench.hook_post_tool_read", telemetry_path=telemetry_path) as t5:
            for _ in range(20):
                _ah.run_hook_event("post-tool", "antigravity", payload)
        avg_hook_ms = t5["elapsed_ms"] / 20.0
    budget_5 = 50.0
    results.append(
        {
            "id": "hook_post_tool_read",
            "label": "agent_hooks post-tool fast path (avg)",
            "metric_value": round(avg_hook_ms, 3),
            "unit": "ms",
            "budget": budget_5,
            "passed": avg_hook_ms <= budget_5,
            "detail": f"20x avg={avg_hook_ms:.3f}ms total={t5['elapsed_ms']:.2f}ms",
        }
    )

    total_ms = round((time.perf_counter() - t_suite0) * 1000.0, 2)
    all_passed = all(r["passed"] for r in results)
    report: Dict[str, Any] = {
        "passed": all_passed if enforce_budgets else True,
        "raw_all_passed": all_passed,
        "enforce_budgets": bool(enforce_budgets),
        "total_elapsed_ms": total_ms,
        "benchmarks": results,
    }

    if print_report:
        _print_benchmark_table(report)
    return report


def _print_benchmark_table(report: Dict[str, Any]) -> None:
    print("\n=== Veriment Performance Benchmarks (`env-bench`) ===")
    print(f"  {'Benchmark':40s} | {'Measured':>12s} | {'Budget':>12s} | {'Status':6s} | Detail")
    print("  " + "-" * 104)
    for r in report["benchmarks"]:
        meas = f"{r['metric_value']:,} {r['unit']}" if r["unit"] == "bytes" else f"{r['metric_value']:.2f} {r['unit']}"
        budg = f"<{r['budget']:,} B" if r["unit"] == "bytes" else f"<={r['budget']:.0f} ms"
        st = "PASS" if r["passed"] else "FAIL"
        print(f"  {r['label']:40s} | {meas:>12s} | {budg:>12s} | {st:6s} | {r['detail']}")
    print("  " + "-" * 104)
    verdict = "PASS" if report["raw_all_passed"] else "FAIL"
    print(f"  Total elapsed: {report['total_elapsed_ms']:.1f} ms | Overall: {verdict}\n")


def _print_telemetry_table(summary: Dict[str, Any]) -> None:
    print(f"\n=== Veriment Perf Telemetry Leaderboard ({summary['total_records']} records) ===")
    print(f"  Source: {summary['telemetry_path']}")
    if not summary["leaderboard"]:
        print("  (no telemetry records yet)\n")
        return
    print(f"  {'Stage':32s} | {'Count':>6s} | {'p50 ms':>9s} | {'p95 ms':>9s} | {'max ms':>9s} | {'total ms':>10s}")
    print("  " + "-" * 88)
    for row in summary["leaderboard"]:
        print(
            f"  {row['stage']:32s} | {row['count']:6d} | {row['p50_ms']:9.2f} | "
            f"{row['p95_ms']:9.2f} | {row['max_ms']:9.2f} | {row['total_ms']:10.2f}"
        )
    print()


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="env-bench",
        description="Run Veriment regression benchmarks or summarize perf telemetry.",
    )
    ap.add_argument("--no-budgets", action="store_true", help="Report timings without failing exit code on budget breach.")
    ap.add_argument("--telemetry", action="store_true", help="Summarize perf_telemetry.jsonl bottleneck leaderboard instead of running benchmarks.")
    ap.add_argument("--top", type=int, default=8, help="Top N stages for --telemetry leaderboard.")
    ap.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = ap.parse_args(list(argv) if argv is not None else None)

    if args.telemetry:
        summary = summarize_telemetry(top_n=args.top)
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            _print_telemetry_table(summary)
        return 0

    rep = run_benchmarks(enforce_budgets=not args.no_budgets, print_report=not args.json)
    if args.json:
        print(json.dumps(rep, indent=2))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
