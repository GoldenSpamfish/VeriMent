"""Project-agnostic SolidCraft 0.49.1+ CLI & live bridge + native parametric CAD builders.

Configure the SolidCraft CLI binary via the `SOLIDCRAFT_EXE` environment variable, PATH lookup
(`solidcraft-cli`), or the default Windows install path `C:\\Program Files\\SolidCraft\\solidcraft-cli.exe`.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


def resolve_solidcraft_exe() -> str:
    """Resolve the `solidcraft-cli` executable path across environments."""
    env_exe = os.environ.get("SOLIDCRAFT_EXE")
    if env_exe:
        return env_exe
    found = shutil.which("solidcraft-cli")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        user_win = Path(local_app) / "Programs" / "SolidCraft" / "solidcraft-cli.exe"
        if user_win.exists():
            return str(user_win)
    default_win = r"C:\Program Files\SolidCraft\solidcraft-cli.exe"
    return default_win


SC_EXE = resolve_solidcraft_exe()

# Generic realistic material palette (RGB 0..255)
COLOR_ENAMEL_WHITE = [236, 233, 225]
COLOR_MATTE_BLACK = [34, 37, 42]
COLOR_DARK_RUBBER = [26, 28, 31]
COLOR_CHROME_SILVER = [204, 209, 215]
COLOR_RED_ACCENT = [205, 42, 36]
COLOR_SLATE_BLUE = [58, 92, 134]
COLOR_AMBER_ORANGE = [224, 132, 34]
COLOR_TEAL_CYAN = [36, 152, 162]
COLOR_DARK_CHARCOAL = [48, 52, 58]
COLOR_ANODIZED_ALUM = [182, 188, 196]
COLOR_BRASS_GOLD = [196, 162, 74]

Cmd = Dict[str, Any]
Coord = Union[float, int, str]


def cmd(command: str, /, **params: Any) -> Cmd:
    """Create a single SolidCraft script command dict (omitting None values)."""
    clean = {k: v for k, v in params.items() if v is not None}
    return {"command": command, "params": clean}


# ------------------------------------------------------------------------------
# Execution Runners (Headless `run` / `eval` AND Live `exec` on port 27878)
# ------------------------------------------------------------------------------

def run_script(
    commands: Sequence[Cmd],
    *,
    in_file: Optional[Union[str, Path]] = None,
    save_file: Optional[Union[str, Path]] = None,
    out_files: Optional[Sequence[Union[str, Path]]] = None,
    params: Optional[Dict[str, str]] = None,
    param_check: str = "strict",
    results: bool = False,
    allow_errors: bool = False,
    timeout: int = 300,
    sc_exe: Optional[str] = None,
    backup: bool = True,
    force_overwrite: bool = False,
    track_baseline: bool = True,
) -> Dict[str, Any]:
    """Run a list of SolidCraft commands headlessly via `solidcraft-cli run` and return parsed JSON output.

    Collaborative Safety (enabled by default whenever `save_file` is provided):
      - Automatically snapshots any existing `save_file` to `<dir>/.sc_backups/` BEFORE writing (`backup=True`).
      - Raises `HumanEditConflictError` if `in_file is None` (from-scratch overwrite) and `save_file`
        contains un-ingested human edits since the last agent write (unless `force_overwrite=True`).
      - Records the saved file as the new agent baseline (`track_baseline=True`) so future human edits
        can be diffed and ingested via `antigravity_cad.collab`.
    """
    exe = sc_exe or SC_EXE
    save_path = Path(save_file).resolve() if save_file is not None else None
    if save_path is not None:
        from antigravity_cad import collab

        collab.guard_before_save(
            save_path,
            is_from_scratch=(in_file is None),
            force_overwrite=force_overwrite,
            backup=backup,
        )

    with tempfile.TemporaryDirectory(prefix="agcad_run_") as td:
        script_path = Path(td) / "script.json"
        json_out = Path(td) / "out.json"
        script_path.write_text(json.dumps({"commands": list(commands)}, indent=2), encoding="utf-8")

        args = [exe, "run", str(script_path), "--param-check", param_check, "--json-out", str(json_out)]
        if in_file is not None:
            args.extend(["--in", str(in_file)])
        if save_path is not None:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            args.extend(["--save", str(save_path)])
        for of in (out_files or []):
            Path(of).parent.mkdir(parents=True, exist_ok=True)
            args.extend(["--out", str(of)])
        for k, v in (params or {}).items():
            args.extend(["--param", f"{k}={v}"])
        if results:
            args.append("--results")
        if allow_errors:
            args.append("--allow-errors")

        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        out_data: Dict[str, Any] = {}
        if json_out.exists():
            try:
                out_data = json.loads(json_out.read_text(encoding="utf-8"))
            except Exception:
                out_data = {"raw_out": json_out.read_text(encoding="utf-8", errors="replace")}
        if proc.returncode != 0:
            raise RuntimeError(
                f"solidcraft-cli run failed (rc={proc.returncode})\n"
                f"STDERR: {proc.stderr.strip()}\n"
                f"STDOUT: {proc.stdout.strip()[:1000]}\n"
                f"JSON_OUT: {json.dumps(out_data)[:1000]}"
            )
        if save_path is not None and track_baseline:
            from antigravity_cad import collab, history

            collab.record_agent_save(
                save_path,
                tag="agent_incremental" if in_file is not None else "agent_build",
                backup_baseline=backup,
            )
            try:
                history.commit_design(save_path, author="agent", auto_init=True)
            except Exception:
                pass
        return out_data


def eval_design(
    target: Union[str, Path],
    *,
    commands: Optional[Sequence[Cmd]] = None,
    params: Optional[Dict[str, str]] = None,
    timeout: int = 300,
    sc_exe: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate a `.sc` design (optionally with `--param` overrides) via `solidcraft-cli eval`.

    FAIL-CLOSED GUARD: Passing `commands` (e.g., `inspect.interference`, `inspect.measure`)
    raises `ValueError` because `solidcraft-cli eval` NEVER returns `command_results` in its
    JSON output — silently dropping inspection hits and failing open with 0 collisions!
    Use `run_script(commands, in_file=target, results=True)` or `check_interference(target)` instead.
    """
    if commands:
        cmd_names = [str(c.get("command", "?")) if isinstance(c, dict) else str(c) for c in commands[:4]]
        raise ValueError(
            f"eval_design() does NOT return `command_results` from `solidcraft-cli eval` "
            f"(passing commands={cmd_names} silently fails open with 0 inspection hits!). "
            f"Use `sc_client.run_script(commands, in_file=target, results=True)` or "
            f"`sc_client.check_interference(target)` instead."
        )
    exe = sc_exe or SC_EXE
    with tempfile.TemporaryDirectory(prefix="agcad_eval_") as td:
        json_out = Path(td) / "eval.json"
        args = [exe, "eval", str(target), "--json-out", str(json_out)]
        for k, v in (params or {}).items():
            args.extend(["--param", f"{k}={v}"])

        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(
                f"solidcraft-cli eval failed (rc={proc.returncode}): "
                f"{proc.stderr.strip()} | {proc.stdout.strip()[:800]}"
            )
        return json.loads(json_out.read_text(encoding="utf-8"))


_INTERFERENCE_CANARY_CACHE: Dict[str, bool] = {}


def _validate_interference_payload(res: Any) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Fail-closed validation of `run_script([cmd('inspect.interference')], ..., results=True)` payload."""
    if not isinstance(res, list) or len(res) == 0 or not isinstance(res[0], dict):
        raise RuntimeError(
            f"inspect.interference returned unexpected payload type ({type(res).__name__}); "
            f"expected non-empty list[dict] (fail-closed)!"
        )
    item = res[0]
    if "interferences" in item and isinstance(item["interferences"], list):
        raw_hits = item["interferences"]
    elif "overlaps" in item and isinstance(item["overlaps"], list):
        raw_hits = item["overlaps"]
    else:
        raise RuntimeError(
            f"inspect.interference response missing 'interferences'/'overlaps' key "
            f"(keys={sorted(item.keys())}) — rejecting fail-open result!"
        )
    if bool(item.get("budget_exceeded", False)):
        raise RuntimeError(
            "inspect.interference hit SolidCraft solver `budget_exceeded=True` — "
            "partial collision sweep rejected (fail-closed)!"
        )
    return raw_hits, item


def verify_interference_canary(*, sc_exe: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """Positive-control canary proving `inspect.interference` detects a known 500 mm³ overlap.

    Prevents silent fail-open harness regressions where a broken CLI flag or response schema
    reports 0 interferences on every assembly.
    """
    exe = sc_exe or SC_EXE
    if not force and _INTERFERENCE_CANARY_CACHE.get(exe):
        return {"passed": True, "cached": True, "overlap_mm3": 500.0}

    with tempfile.TemporaryDirectory(prefix="agcad_canary_") as td:
        canary_sc = Path(td) / "interference_canary.sc"
        cmds = [
            new_component("Canary", grounded=True),
            cmd("sketch.create", plane="XY", name="BoxA_Sk"),
            cmd("sketch.rectangle.two_point", p0=[0.0, 0.0], p1=[10.0, 10.0]),
            cmd("sketch.finish"),
            cmd("solid.extrude", distance="10 mm", operation="new", body_name="Canary_BoxA", name="BoxA_Ext"),
            cmd("sketch.create", plane="XY", name="BoxB_Sk"),
            cmd("sketch.rectangle.two_point", p0=[5.0, 0.0], p1=[15.0, 10.0]),
            cmd("sketch.finish"),
            cmd("solid.extrude", distance="10 mm", operation="new", body_name="Canary_BoxB", name="BoxB_Ext"),
        ]
        run_script(cmds, save_file=canary_sc, backup=False, track_baseline=False, sc_exe=exe, timeout=120)
        res = run_script([cmd("inspect.interference")], in_file=canary_sc, results=True, sc_exe=exe, timeout=120)
        hits, _ = _validate_interference_payload(res)
        max_vol = max((float(h.get("volume_mm3", h.get("volume", 0.0))) for h in hits), default=0.0)
        if len(hits) < 1 or max_vol < 400.0:
            raise RuntimeError(
                f"POSITIVE-CONTROL INTERFERENCE CANARY FAILED: expected >=1 hit (~500 mm³), "
                f"got {len(hits)} hit(s) (max_vol={max_vol:.1f} mm³) — interference engine is failing open!"
            )
        _INTERFERENCE_CANARY_CACHE[exe] = True
        return {"passed": True, "cached": False, "hits": len(hits), "overlap_mm3": round(max_vol, 2)}


def check_interference(
    sc_path: Union[str, Path],
    *,
    bodies: Optional[Sequence[str]] = None,
    thresh_mm3: float = 0.05,
    ignore_pairs: Optional[Sequence[Tuple[str, str]]] = None,
    params: Optional[Dict[str, str]] = None,
    timeout: int = 300,
    sc_exe: Optional[str] = None,
    run_canary: bool = False,
) -> Dict[str, Any]:
    """Fail-closed B-Rep solid interference check via `solidcraft-cli run --in <file> --results`.

    Asserts `isinstance(res, list)`, `"interferences"` (or `"overlaps"`) present in `res[0]`,
    and `not budget_exceeded`. Optionally executes the positive-control 500 mm³ overlap canary.
    """
    canary_info: Optional[Dict[str, Any]] = None
    if run_canary:
        canary_info = verify_interference_canary(sc_exe=sc_exe)

    icmd = cmd("inspect.interference", bodies=list(bodies) if bodies else None)
    res = run_script(
        [icmd],
        in_file=sc_path,
        params=params,
        results=True,
        timeout=timeout,
        sc_exe=sc_exe,
    )
    raw_hits, raw_meta = _validate_interference_payload(res)

    ign = {tuple(sorted((str(a), str(b)))) for a, b in (ignore_pairs or ())}
    filtered: List[Dict[str, Any]] = []
    for h in raw_hits:
        vol = float(h.get("volume_mm3", h.get("volume", 0.0)))
        if vol < float(thresh_mm3):
            continue
        ba = str(h.get("body_a", h.get("bodyA", h.get("a", ""))))
        bb = str(h.get("body_b", h.get("bodyB", h.get("b", ""))))
        if tuple(sorted((ba, bb))) in ign:
            continue
        filtered.append(h)

    return {
        "sc_path": str(sc_path),
        "pass": len(filtered) == 0,
        "total_raw_hits": len(raw_hits),
        "filtered_hits": len(filtered),
        "thresh_mm3": float(thresh_mm3),
        "budget_exceeded": False,
        "canary_verified": bool(canary_info and canary_info.get("passed")),
        "interferences": filtered,
        "meta": {k: v for k, v in raw_meta.items() if k not in ("interferences", "overlaps")},
    }


run_interference = check_interference


def exec_live(
    command: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    timeout: int = 120,
    sc_exe: Optional[str] = None,
) -> Any:
    """Execute a single command against the live SolidCraft desktop window (default port 27878)."""
    exe = sc_exe or SC_EXE
    args = [exe, "exec", command]
    if params is not None:
        args.append(json.dumps(params))
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(
            f"solidcraft-cli exec {command!r} failed (rc={proc.returncode}): "
            f"{proc.stderr.strip()} | {proc.stdout.strip()[:600]}"
        )
    text = proc.stdout.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}


def replay_live(commands: Sequence[Cmd], *, verbose: bool = True, sc_exe: Optional[str] = None) -> List[Any]:
    """Replay a command list sequentially against the live SolidCraft desktop app."""
    results: List[Any] = []
    for i, c in enumerate(commands):
        name = c["command"]
        params = c.get("params", {})
        res = exec_live(name, params, sc_exe=sc_exe)
        if verbose:
            print(f"[LIVE {i+1:3d}/{len(commands):3d}] {name}")
        results.append(res)
    return results


def snapshot_cad(
    target: Union[str, Path],
    out_png: Union[str, Path],
    *,
    commands: Optional[Sequence[Cmd]] = None,
    view: Optional[str] = "iso",
    camera: Optional[Dict[str, Any]] = None,
    width: int = 1600,
    height: int = 1050,
    quality: str = "ultra",
    bodies: Optional[Sequence[str]] = None,
    section: Optional[str] = None,
    no_grid: bool = True,
    no_axes: bool = True,
    transparent: bool = False,
    params: Optional[Dict[str, str]] = None,
    timeout: int = 180,
    sc_exe: Optional[str] = None,
) -> Path:
    """Render a native GPU-accelerated SolidCraft viewport PNG via `solidcraft-cli snapshot`.

    Produces crisp anti-aliased B-rep edges, smooth fillets, translucent bodies, and true hatched
    CAD section cuts — always prefer this over matplotlib 3D mesh plots for user-facing visuals.
    """
    exe = sc_exe or SC_EXE
    out_path = Path(out_png).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="agcad_snap_") as td:
        args = [exe, "snapshot"]
        if commands:
            script_path = Path(td) / "snap_script.json"
            script_path.write_text(json.dumps({"commands": list(commands)}, indent=2), encoding="utf-8")
            args.extend([str(script_path), "--in", str(target)])
        else:
            args.extend(["--in", str(target)])

        args.extend([
            "--out", str(out_path),
            "--width", str(width),
            "--height", str(height),
            "--quality", quality,
        ])
        if no_grid:
            args.append("--no-grid")
        if no_axes:
            args.append("--no-axes")
        if transparent:
            args.append("--transparent")
        if camera is not None:
            args.extend(["--camera", json.dumps(camera)])
        elif view is not None:
            args.extend(["--view", view])
        for b in (bodies or []):
            args.extend(["--body", b])
        if section:
            args.extend(["--section", section])
        for k, v in (params or {}).items():
            args.extend(["--param", f"{k}={v}"])

        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(
                f"solidcraft-cli snapshot failed (rc={proc.returncode}): "
                f"{proc.stderr.strip()} | {proc.stdout.strip()[:600]}"
            )
    return out_path


# ------------------------------------------------------------------------------
# Core Command Builders
# ------------------------------------------------------------------------------

def add_param(
    name: str,
    expression: Union[str, float, int],
    unit: Optional[str] = None,
    comment: Optional[str] = None,
) -> Cmd:
    return cmd("parameters.add", name=name, expression=str(expression), unit=unit, comment=comment)


def new_component(
    name: str,
    *,
    parent: Optional[Union[str, int]] = None,
    activate: bool = True,
    grounded: Optional[bool] = None,
) -> Cmd:
    return cmd("component.create", name=name, parent=parent, activate=activate, grounded=grounded)


def activate_component(component: Union[str, int]) -> Cmd:
    return cmd("component.activate", component=component)


def insert_step(
    path: Union[str, Path],
    *,
    name: Optional[str] = None,
    flatten: bool = True,
    link: bool = False,
    matrix: Optional[List[Coord]] = None,
    up: str = "z",
) -> Cmd:
    return cmd(
        "file.insert_step",
        path=str(Path(path).resolve()),
        name=name,
        flatten=flatten,
        link=link,
        matrix=matrix,
        up=up,
    )


def translation_matrix(dx: Coord = 0, dy: Coord = 0, dz: Coord = 0) -> List[Coord]:
    """Row-major 3x4 rigid translation matrix accepted by file.insert_step & occurrence.move."""
    return [1, 0, 0, dx, 0, 1, 0, dy, 0, 0, 1, dz]


def move_occurrence(
    occurrence: str,
    *,
    translate: Optional[List[Coord]] = None,
    matrix: Optional[List[Coord]] = None,
    space: str = "world",
    move_grounded: bool = True,
) -> Cmd:
    return cmd(
        "occurrence.move",
        occurrence=occurrence,
        translate=translate,
        matrix=matrix,
        space=space,
        move_grounded=move_grounded,
    )


def offset_plane(base: Any, offset: Coord, name: Optional[str] = None) -> Cmd:
    """Create a named offset construction plane (prefer over floating inline `custom` planes)."""
    return cmd("construct.plane.offset", base=base, offset=str(offset), name=name)


def assign_appearance(
    *,
    color: Optional[List[int]] = None,
    appearance: Optional[str] = None,
    bodies: Optional[List[str]] = None,
    components: Optional[List[str]] = None,
    opacity: Optional[float] = None,
    pbr: Optional[Dict[str, float]] = None,
) -> Cmd:
    return cmd(
        "appearance.assign",
        color=color,
        appearance=appearance,
        bodies=bodies,
        components=components,
        opacity=opacity,
        pbr=pbr,
    )


def group_timeline(
    name: str,
    *,
    features: Optional[Sequence[Union[str, int]]] = None,
    joints: Optional[Sequence[Union[str, int]]] = None,
    groups: Optional[Sequence[int]] = None,
    parent: Optional[int] = None,
) -> Cmd:
    """Group a contiguous run of timeline features/joints/folders into a collapsible folder (`timeline.group`)."""
    return cmd(
        "timeline.group",
        name=name,
        features=list(features) if features is not None else None,
        joints=list(joints) if joints is not None else None,
        groups=list(groups) if groups is not None else None,
        parent=parent,
    )


def group_browser(
    name: str,
    *,
    items: Sequence[str],
    folder: Optional[str] = "bodies",
    component: Optional[int] = None,
    parent: Optional[int] = None,
) -> Cmd:
    """Group browser bodies/sketches/construction items into a named folder (`browser.group`).

    Note: `component` must be an integer component ID (default `0` = root) or omitted;
    when `parent` (an integer group ID) is passed, `folder` is omitted automatically.
    """
    return cmd(
        "browser.group",
        name=name,
        items=list(items),
        folder=None if parent is not None else folder,
        component=component,
        parent=parent,
    )


# ------------------------------------------------------------------------------
# Bottom-Up Linked Design Helpers (skills/solidcraft-bottom-up/SKILL.md)
# ------------------------------------------------------------------------------

def insert_design(
    path: Union[str, Path],
    *,
    name: Optional[str] = None,
    parent: Optional[Union[str, int]] = None,
    translate: Optional[Sequence[Coord]] = None,
    axis: Optional[Sequence[float]] = None,
    angle: Optional[Union[float, str]] = None,
    origin: Optional[Sequence[float]] = None,
    matrix: Optional[Sequence[Coord]] = None,
    reuse: Optional[bool] = None,
) -> Cmd:
    """Insert a linked `.sc` design via `component.insert_design` (bottom-up static context)."""
    return cmd(
        "component.insert_design",
        path=str(Path(path).resolve()),
        name=name,
        parent=parent,
        translate=list(translate) if translate is not None else None,
        axis=list(axis) if axis is not None else None,
        angle=angle,
        origin=list(origin) if origin is not None else None,
        matrix=list(matrix) if matrix is not None else None,
        reuse=reuse,
    )


def remove_bodies(bodies: Sequence[str]) -> Cmd:
    """Remove reference bodies at the end of a part timeline (`solid.remove`) so zero `Ref_*` bodies leak."""
    return cmd("solid.remove", bodies=list(bodies))


def update_links() -> Cmd:
    """Pull updated geometry from linked upstream `.sc` files (`component.update_links`)."""
    return cmd("component.update_links")


# ------------------------------------------------------------------------------
# Smooth-Part & Clean Visible-Dimension Sketch Helpers
# ------------------------------------------------------------------------------

def dim_circle(
    center: Sequence[Coord],
    diameter: Union[float, int, str],
    *,
    construction: bool = False,
    locate: bool = True,
) -> Cmd:
    """Create a fully-constrained 0-DOF circle via `sketch.draw.dimensioned`.

    Tip: For sketches on a parent face, prefer projecting parent edges (`sketch.project(..., construction=True,
    projection_link=True)`) and placing explicit `sketch.dimension` callouts from those projected edges
    rather than `locate=True` (which dimensions to the world origin).
    """
    d_val = diameter if isinstance(diameter, str) else f"{float(diameter):.4f} mm"
    p: Dict[str, Any] = {"center": list(center), "diameter": diameter}
    if construction:
        p["construction"] = True
    return cmd(
        "sketch.draw.dimensioned",
        command="sketch.circle.center",
        params=p,
        dimensions={"diameter": d_val},
        locate=locate,
    )


def dim_rect_center(
    center: Sequence[Coord],
    corner: Sequence[Coord],
    *,
    construction: bool = False,
    locate: bool = True,
) -> Cmd:
    """Create a fully-constrained 0-DOF centered rectangle via `sketch.draw.dimensioned`."""
    p: Dict[str, Any] = {"center": list(center), "corner": list(corner)}
    if construction:
        p["construction"] = True
    return cmd(
        "sketch.draw.dimensioned",
        command="sketch.rectangle.center",
        params=p,
        as_drawn=True,
        locate=locate,
    )


def fillet_edges(
    edges: Sequence[Any],
    radius: Union[float, str],
    *,
    body: Optional[str] = None,
    tangent_chain: bool = True,
    corner: Optional[str] = None,
    fit: str = "exact",
    name: Optional[str] = None,
) -> Cmd:
    """Apply a constant-radius solid fillet (`solid.fillet`).

    Tip: Pass `corner="rolling"` on intersecting interior fillets to prevent pinched concave junctions!
    """
    r_expr = radius if isinstance(radius, str) else f"{float(radius):.4f} mm"
    return cmd(
        "solid.fillet",
        edges=list(edges),
        radius=r_expr,
        body=body,
        tangent_chain=tangent_chain,
        corner=corner,
        fit=fit,
        name=name,
    )


def chamfer_edges(
    edges: Sequence[Any],
    distance: Union[float, str],
    *,
    body: Optional[str] = None,
    tangent_chain: bool = True,
    name: Optional[str] = None,
) -> Cmd:
    """Apply an equal-distance solid chamfer (`solid.chamfer`).

    Tip: Always keep `tangent_chain=True` on perimeter edges so chamfers flow smoothly around
    adjacent filleted corners with zero `CHAMFER_CHAIN_BREAK` artifacts!
    """
    d_expr = distance if isinstance(distance, str) else f"{float(distance):.4f} mm"
    return cmd(
        "solid.chamfer",
        edges=list(edges),
        distance=d_expr,
        body=body,
        tangent_chain=tangent_chain,
        name=name,
    )


def _signed_dim_cmds(pt_ref: str, x: float, y: float, *, need_x: bool = True, need_y: bool = True) -> List[Cmd]:
    """Return non-redundant origin-anchored horizontal/vertical dimension or axis-coincident constraints."""
    out: List[Cmd] = []
    if need_x:
        if abs(x) < 1e-6:
            out.append(cmd("sketch.constraint.coincident", a=pt_ref, b="y"))
        else:
            out.append(cmd("sketch.dimension", entities=["origin", pt_ref], type="horizontal", value=f"{abs(x):.4f} mm"))
    if need_y:
        if abs(y) < 1e-6:
            out.append(cmd("sketch.constraint.coincident", a=pt_ref, b="x"))
        else:
            out.append(cmd("sketch.dimension", entities=["origin", pt_ref], type="vertical", value=f"{abs(y):.4f} mm"))
    return out


def rounded_polygon_cmds(
    pts: Sequence[Sequence[float]],
    radii: Union[float, Sequence[float]] = 0.0,
    *,
    constrain: bool = True,
    ids: Optional[Sequence[str]] = None,
    start_line_idx: int = 1,
    construction: bool = False,
) -> List[Cmd]:
    """Draw a closed 2D polygon (`sketch.line`, `infer=False`) with exact 0-DOF dimensions & `sketch.fillet` corners.

    Args:
        pts: Ordered 2D polygon vertices `[(x0, y0), ...]`.
        radii: Single uniform corner radius (mm) or per-vertex list `[r0, r1, ...]` where `radii[i]`
            rounds vertex `pts[i]`.
        constrain: If True (default), pins every vertex to the sketch origin with non-redundant
            horizontal/vertical dimensions (or axis coincidence when 0). Set `constrain=False` when
            adding projected-edge dimensions manually afterward.
        ids: Optional explicit line IDs `["e0", "e1", ...]`.
        start_line_idx: First monotonic line index (`1` for empty sketch; `1 + n_projected_lines`
            when `sketch.project` already added lines in the same sketch).
    """
    n = len(pts)
    if n < 3:
        raise ValueError("rounded_polygon_cmds requires at least 3 vertices")
    line_ids = list(ids) if ids is not None else [f"l{start_line_idx + i}" for i in range(n)]
    cmds: List[Cmd] = [
        cmd(
            "sketch.line",
            points=[[round(float(p[0]), 6), round(float(p[1]), 6)] for p in pts],
            closed=True,
            infer=False,
            construction=construction if construction else None,
            ids=list(ids) if ids is not None else None,
        )
    ]
    if constrain:
        for i, (px, py) in enumerate(pts):
            if abs(px) < 1e-6 and abs(py) < 1e-6:
                continue
            cmds.extend(_signed_dim_cmds(f"{line_ids[i]}.start", float(px), float(py)))

    if isinstance(radii, (int, float)):
        r_val = float(radii)
        if r_val > 0.0:
            for i in range(n):
                cmds.append(
                    cmd("sketch.fillet", a=line_ids[(i - 1) % n], b=line_ids[i], radius=f"{r_val:.4f} mm")
                )
    else:
        r_list = [float(r) for r in radii]
        if len(r_list) != n:
            raise ValueError(f"radii length ({len(r_list)}) must match pts length ({n})")
        for i, rv in enumerate(r_list):
            if rv > 0.0:
                cmds.append(
                    cmd("sketch.fillet", a=line_ids[(i - 1) % n], b=line_ids[i], radius=f"{rv:.4f} mm")
                )
    return cmds


# ------------------------------------------------------------------------------
# Zero-Origin-Dim Associative Sketch Helpers (100% Live Projection-Linked)
# ------------------------------------------------------------------------------

def face_ref(
    face_dict: Dict[str, Any],
    *,
    body: Optional[str] = None,
    include_index: bool = False,
) -> Dict[str, Any]:
    """Build a safe SolidCraft face reference using `face['point']` (guaranteed on solid metal,
    unlike `face['centroid']` which can fall inside holes on annular rings).

    Pass `body=...` and `include_index=True` when attaching to flush/coplanar mating faces
    shared by two bodies to prevent ambiguous-pick errors.
    """
    pt = face_dict.get("point") or face_dict["centroid"]
    ref: Dict[str, Any] = {"face": [round(float(x), 4) for x in pt]}
    if include_index:
        if not body or "index" not in face_dict:
            raise ValueError("face_ref(include_index=True) requires both `body` and `face_dict['index']`")
        ref["body"] = body
        ref["index"] = int(face_dict["index"])
    return ref


def project_refs(
    refs: Sequence[Dict[str, Any]],
    *,
    construction: bool = True,
    projection_link: bool = True,
) -> Cmd:
    """Project live upstream edges, faces, or sketch curves as associative construction geometry."""
    return cmd("sketch.project", refs=list(refs), construction=construction, projection_link=projection_link)


def concentric_circle_cmds(
    center: Sequence[float],
    diameter: Union[float, str],
    ref_circle: str,
    *,
    circle_id: str,
    construction: bool = False,
) -> List[Cmd]:
    """Create a 0-DOF, 0-origin-dim circle concentric with a live projected `ref_circle`."""
    d_expr = diameter if isinstance(diameter, str) else f"{float(diameter):.4f} mm"
    d_num = float(diameter) if not isinstance(diameter, str) else float(str(diameter).split()[0])
    return [
        cmd(
            "sketch.circle.center",
            center=[round(float(center[0]), 4), round(float(center[1]), 4)],
            diameter=d_num,
            construction=construction if construction else None,
        ),
        cmd("sketch.constraint.concentric", a=circle_id, b=ref_circle),
        cmd("sketch.dimension", entities=[circle_id], type="diameter", value=d_expr),
    ]


def hex_pocket_on_circle_cmds(
    center: Sequence[float],
    flats: Union[float, str],
    ref_circle: str,
    *,
    support_circle_id: str,
    first_line_id: str,
    angle_deg: float = 30.0,
    orient: Optional[str] = "horizontal",
    parallel_line: Optional[str] = None,
) -> List[Cmd]:
    """Create a 0-DOF, 0-origin-dim captive hex nut pocket (`sketch.polygon.circumscribed`)
    concentric with a live projected bolt circle `ref_circle`.

    Note: Each `sketch.polygon.circumscribed` call emits 6 lines (`l{k}..l{k+5}`) and 2 circles
    (`c{m}` = flat-to-flat support circle, `c{m+1}` = circumscribed vertex circle).
    """
    f_expr = flats if isinstance(flats, str) else f"{float(flats):.4f} mm"
    out: List[Cmd] = [
        cmd(
            "sketch.polygon.circumscribed",
            center=[round(float(center[0]), 4), round(float(center[1]), 4)],
            diameter=f_expr,
            sides=6,
            angle=float(angle_deg),
            connect=False,
        ),
        cmd("sketch.constraint.concentric", a=support_circle_id, b=ref_circle),
        cmd("sketch.dimension", entities=[support_circle_id], type="diameter", value=f_expr),
    ]
    if parallel_line is not None:
        out.append(cmd("sketch.constraint.parallel", a=first_line_id, b=parallel_line))
    elif orient == "horizontal":
        out.append(cmd("sketch.constraint.horizontal", line=first_line_id))
    elif orient == "vertical":
        out.append(cmd("sketch.constraint.vertical", line=first_line_id))
    return out


def slot_on_circle_cmds(
    p0: Sequence[float],
    p1: Sequence[float],
    width: Union[float, str],
    ref_circle: str,
    *,
    center_line_id: str,
    arc_id: str,
    length: Union[float, str],
    orient: Optional[str] = None,
    parallel_line: Optional[str] = None,
) -> List[Cmd]:
    """Create a 0-DOF, 0-origin-dim center-to-center mounting slot whose midpoint is locked to
    a live projected bolt circle `ref_circle.center` and aligned to `parallel_line` or H/V.

    Note: Each `sketch.slot.center_to_center` call emits 3 lines (`l_s1, l_s2, l_ctr`) and 2 arcs (`a1, a2`).
    """
    w_num = float(width) if not isinstance(width, str) else float(str(width).split()[0])
    w_expr = width if isinstance(width, str) else f"{w_num:.4f} mm"
    l_expr = length if isinstance(length, str) else f"{float(length):.4f} mm"
    out: List[Cmd] = [
        cmd(
            "sketch.slot.center_to_center",
            p0=[round(float(p0[0]), 4), round(float(p0[1]), 4)],
            p1=[round(float(p1[0]), 4), round(float(p1[1]), 4)],
            width=w_expr,
            connect=False,
        ),
        cmd("sketch.constraint.midpoint", line=center_line_id, point=f"{ref_circle}.center"),
        cmd("sketch.dimension", entities=[center_line_id], type="length", value=l_expr),
        cmd("sketch.dimension", entities=[arc_id], type="radius", value=f"{0.5 * w_num:.4f} mm"),
    ]
    if parallel_line is not None:
        out.append(cmd("sketch.constraint.parallel", a=center_line_id, b=parallel_line))
    elif orient == "horizontal":
        out.append(cmd("sketch.constraint.horizontal", line=center_line_id))
    elif orient == "vertical":
        out.append(cmd("sketch.constraint.vertical", line=center_line_id))
    return out


def _plane_to_world(plane: Dict[str, Any], u: float, v: float, w: float = 0.0) -> List[float]:
    """Map sketch-local `(u, v, w)` to 3D world `[x, y, z]` for an explicit `{origin, x_dir, y_dir}` plane."""
    ox, oy, oz = [float(c) for c in plane["origin"]]
    xx, xy, xz = [float(c) for c in plane["x_dir"]]
    yx, yy, yz = [float(c) for c in plane["y_dir"]]
    nx = xy * yz - xz * yy
    ny = xz * yx - xx * yz
    nz = xx * yy - xy * yx
    return [
        round(ox + u * xx + v * yx + w * nx, 5),
        round(oy + u * xy + v * yy + w * ny, 5),
        round(oz + u * xz + v * yz + w * nz, 5),
    ]


def truss_pocket_cmds(
    plane: Dict[str, Any],
    name: str,
    pts: Sequence[Sequence[float]],
    depth: float,
    *,
    target_body: str,
    corner_r: Union[float, Sequence[float]] = 3.5,
    floor_r: float = 1.5,
    rim_chamfer: float = 0.8,
    rim_fillet: float = 0.0,
    direction: str = "negative",
) -> List[Cmd]:
    """Cut a recessed CNC-style triangular/trapezoidal truss pocket with rounded corners & floor fillet."""
    n = len(pts)
    best_i = 0
    best_len = -1.0
    for i in range(n):
        p0, p1 = pts[i], pts[(i + 1) % n]
        L = math.hypot(float(p1[0]) - float(p0[0]), float(p1[1]) - float(p0[1]))
        if L > best_len:
            best_len = L
            best_i = i
    p0, p1 = pts[best_i], pts[(best_i + 1) % n]
    mu = 0.5 * (float(p0[0]) + float(p1[0]))
    mv = 0.5 * (float(p0[1]) + float(p1[1]))
    w_sign = -1.0 if direction == "negative" else 1.0
    floor_pt = _plane_to_world(plane, mu, mv, w_sign * float(depth))
    rim_pt = _plane_to_world(plane, mu, mv, 0.0)

    cmds: List[Cmd] = [
        cmd("sketch.create", plane=plane, name=f"{name}_Sk"),
        *rounded_polygon_cmds(pts, radii=corner_r, constrain=True),
        cmd("sketch.finish"),
        cmd(
            "solid.extrude",
            distance=f"{float(depth):.4f} mm",
            direction=direction,
            operation="cut",
            targets=[target_body],
            name=f"{name}_Cut",
        ),
    ]
    if floor_r > 0.0:
        cmds.append(
            fillet_edges([floor_pt], floor_r, body=target_body, tangent_chain=True, corner="rolling", name=f"{name}_FloorFillet")
        )
    if rim_fillet > 0.0:
        cmds.append(fillet_edges([rim_pt], rim_fillet, body=target_body, tangent_chain=True, name=f"{name}_RimFillet"))
    elif rim_chamfer > 0.0:
        cmds.append(chamfer_edges([rim_pt], rim_chamfer, body=target_body, tangent_chain=True, name=f"{name}_RimChamfer"))
    return cmds


def scalloped_knob_sketch_cmds(
    r_outer: float,
    r_slot: float,
    num_ribs: int,
    rib_fraction: float,
    *,
    center: Tuple[float, float] = (0.0, 0.0),
) -> List[Cmd]:
    """Build a 0-DOF scalloped knob cross-section using true outer circular-arc ribs + concave flute arcs."""
    cx0, cy0 = float(center[0]), float(center[1])
    step = 2.0 * math.pi / num_ribs
    rib_half = 0.5 * step * rib_fraction
    flute_half = 0.5 * step * (1.0 - rib_fraction)

    h = r_outer * math.sin(flute_half)
    r_chord = r_outer * math.cos(flute_half)
    sagitta = r_chord - r_slot
    r_flute = (h * h + sagitta * sagitta) / (2.0 * sagitta)
    r_center = r_slot + r_flute

    cmds: List[Cmd] = [
        dim_circle([cx0, cy0], 2.0 * r_outer, construction=True, locate=True),
        dim_circle([cx0, cy0], 2.0 * r_slot, construction=True, locate=True),
    ]
    for k in range(num_ribs):
        c_ang = k * step
        a0 = c_ang - rib_half
        a1 = c_ang + rib_half
        p0 = [round(cx0 + r_outer * math.cos(a0), 6), round(cy0 + r_outer * math.sin(a0), 6)]
        p1 = [round(cx0 + r_outer * math.cos(a1), 6), round(cy0 + r_outer * math.sin(a1), 6)]
        cmds.append(cmd("sketch.arc.center_point", center=[round(cx0, 6), round(cy0, 6)], start=p0, end=p1, connect=True))

        a_mid = c_ang + 0.5 * step
        fcx = cx0 + r_center * math.cos(a_mid)
        fcy = cy0 + r_center * math.sin(a_mid)
        a_next = (k + 1) * step - rib_half
        p_next = [round(cx0 + r_outer * math.cos(a_next), 6), round(cy0 + r_outer * math.sin(a_next), 6)]
        cmds.append(cmd(
            "sketch.arc.center_point",
            center=[round(fcx, 6), round(fcy, 6)],
            start=p1,
            end=p_next,
            clockwise=True,
            connect=True,
        ))
    cmds.append(cmd("sketch.constraint.fix", entities=[f"a{i}" for i in range(1, 2 * num_ribs + 1)]))
    return cmds


# ------------------------------------------------------------------------------
# Parametric ISO 53 / DIN 867 Involute Spur Gear Builder (100% Native Timeline)
# ------------------------------------------------------------------------------

def _plane_frame(axis: str) -> Tuple[List[float], List[float], List[float]]:
    """Return (x_dir, y_dir, normal) unit vectors for gear extrusion along X, -X, Y, -Y, Z, or -Z."""
    ax = axis.strip().upper()
    if ax == "Z" or ax == "+Z":
        return [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
    if ax == "-Z":
        return [1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]
    if ax == "X" or ax == "+X":
        return [0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]
    if ax == "-X":
        return [0.0, -1.0, 0.0], [0.0, 0.0, 1.0], [-1.0, 0.0, 0.0]
    if ax == "Y" or ax == "+Y":
        return [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
    if ax == "-Y":
        return [0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]
    raise ValueError(f"Unsupported gear axis: {axis!r}")


def _std_plane_for_axis(axis: str) -> Tuple[str, float]:
    """Return `(standard_plane_name, sign)` whose normal matches `axis` (`+Z`/`-Z` -> `XY`, etc.)."""
    ax = axis.strip().upper()
    if ax in ("Z", "+Z"):
        return "XY", 1.0
    if ax == "-Z":
        return "XY", -1.0
    if ax in ("X", "+X"):
        return "YZ", 1.0
    if ax == "-X":
        return "YZ", -1.0
    if ax in ("Y", "+Y"):
        return "XZ", 1.0
    if ax == "-Y":
        return "XZ", -1.0
    raise ValueError(f"Unsupported gear axis: {axis!r}")


def build_spur_gear_cmds(
    name: str,
    *,
    module_expr: str = "1.0 mm",
    teeth_expr: str = "24",
    face_width_expr: str = "8.0 mm",
    backlash_expr: str = "0.18 mm",
    center: Sequence[Coord] = (0, 0, 0),
    axis: str = "+Z",
    rotation_deg_expr: str = "0",
    bore_dia_expr: Optional[str] = None,
    operation: str = "new",
    target_body: Optional[str] = None,
    body_name: Optional[str] = None,
) -> List[Cmd]:
    """Generate native SolidCraft timeline commands for a parametric ISO 53 (20 deg PA) involute spur gear."""
    x_dir, y_dir, normal = _plane_frame(axis)
    origin = [str(c) if isinstance(c, str) else float(c) for c in center]
    plane_spec = {"origin": origin, "x_dir": x_dir, "y_dir": y_dir}

    M = f"({module_expr})"
    Z = f"({teeth_expr})"
    W = f"({face_width_expr})"
    B = f"({backlash_expr})"
    ROT = f"(({rotation_deg_expr}) * pi / 180)"

    COS_A = "0.93969262"
    INV_A = "0.01490438"
    BETA = f"(pi / (2 * {Z}) - ({B} / ({M} * {Z})) + {INV_A})"
    T_TIP = f"sqrt((({Z} + 2) / ({Z} * {COS_A}))^2 - 1)"

    def _inv_pt(frac: float, side: int) -> List[str]:
        if frac <= 0.0:
            r_expr = f"(({Z} / 2) * {M} * {COS_A})"
            ang_expr = f"({ROT} + ({side}) * {BETA})"
        else:
            t_e = f"({frac:.4f} * {T_TIP})"
            r_expr = f"(({Z} / 2) * {M} * {COS_A} * sqrt(1 + ({t_e})^2))"
            phi_e = f"(({t_e}) - atan({t_e}) / 1 rad)"
            ang_expr = f"({ROT} + ({side}) * ({BETA} - ({phi_e})))"
        return [f"{r_expr} * cos(({ang_expr}) * 1 rad)", f"{r_expr} * sin(({ang_expr}) * 1 rad)"]

    r_in_expr = f"(({Z} / 2 - 1.55) * {M})"
    p_in_r = [f"{r_in_expr} * cos(({ROT} - {BETA}) * 1 rad)", f"{r_in_expr} * sin(({ROT} - {BETA}) * 1 rad)"]
    p_in_l = [f"{r_in_expr} * cos(({ROT} + {BETA}) * 1 rad)", f"{r_in_expr} * sin(({ROT} + {BETA}) * 1 rad)"]
    p_tip_mid = [f"(({Z} / 2 + 1) * {M}) * cos(({ROT}) * 1 rad)", f"(({Z} / 2 + 1) * {M}) * sin(({ROT}) * 1 rad)"]

    tooth_pts = [
        p_in_r,
        _inv_pt(0.0, -1),
        _inv_pt(0.35, -1),
        _inv_pt(0.70, -1),
        _inv_pt(1.0, -1),
        p_tip_mid,
        _inv_pt(1.0, +1),
        _inv_pt(0.70, +1),
        _inv_pt(0.35, +1),
        _inv_pt(0.0, +1),
        p_in_l,
    ]

    bname = target_body if operation == "join" and target_body else (body_name or name)
    cmds: List[Cmd] = [
        cmd("sketch.create", plane=plane_spec, name=f"{name}_RootSk"),
        cmd("sketch.circle.center", center=[0, 0], diameter=f"({Z} - 2.5) * {M}"),
        cmd("sketch.finish"),
        cmd(
            "solid.extrude",
            distance=W,
            operation=operation,
            targets=[target_body] if operation == "join" and target_body else None,
            name=f"{name}_RootCyl",
            body_name=bname if operation == "new" else None,
        ),
        cmd("sketch.create", plane=plane_spec, name=f"{name}_ToothSk"),
        cmd("sketch.line", points=tooth_pts, closed=True),
        cmd("sketch.finish"),
        cmd("solid.extrude", distance=W, operation="join", targets=[bname], name=f"{name}_SeedTooth"),
        cmd(
            "solid.pattern.circular",
            features=[f"{name}_SeedTooth"],
            axis={"origin": origin, "dir": normal},
            count=teeth_expr,
        ),
    ]

    if bore_dia_expr:
        cmds.extend([
            cmd("sketch.create", plane=plane_spec, name=f"{name}_BoreSk"),
            cmd("sketch.circle.center", center=[0, 0], diameter=bore_dia_expr),
            cmd("sketch.finish"),
            cmd("solid.extrude", distance=W, operation="cut", targets=[bname], name=f"{name}_BoreCut"),
        ])

    return cmds


# ------------------------------------------------------------------------------
# Native Parametric ISO 53 Herringbone (Double-Helical) Gear Builder
# ------------------------------------------------------------------------------

def _involute_gear_outline_pts(
    teeth: int,
    module_mm: float,
    backlash_mm: float,
    rot_rad: float,
    *,
    pressure_angle_deg: float = 20.0,
    addendum_factor: float = 0.95,
    dedendum_factor: float = 1.25,
    center_2d: Tuple[float, float] = (0.0, 0.0),
) -> List[List[float]]:
    """Compute exact closed CCW 2D involute gear outline polygon (7 pts/tooth, backlash-thinned)."""
    pa = math.radians(pressure_angle_deg)
    cos_a = math.cos(pa)
    inv_a = math.tan(pa) - pa
    rb = 0.5 * teeth * module_mm * cos_a
    ra = (0.5 * teeth + addendum_factor) * module_mm
    rr = (0.5 * teeth - dedendum_factor) * module_mm
    beta = math.pi / (2.0 * teeth) - backlash_mm / (module_mm * teeth) + inv_a
    t_tip = math.sqrt(max((ra / rb) ** 2 - 1.0, 1e-9))
    cx0, cy0 = float(center_2d[0]), float(center_2d[1])

    pts: List[List[float]] = []
    for k in range(teeth):
        c = rot_rad + 2.0 * math.pi * k / teeth
        a_val = c - math.pi / teeth
        pts.append([round(cx0 + rr * math.cos(a_val), 5), round(cy0 + rr * math.sin(a_val), 5)])
        for frac in (0.0, 0.5, 1.0):
            if frac == 0.0:
                r = max(rb, rr + 0.05)
                a = c - beta
            else:
                t = frac * t_tip
                r = rb * math.sqrt(1.0 + t * t)
                a = c - (beta - (t - math.atan(t)))
            pts.append([round(cx0 + r * math.cos(a), 5), round(cy0 + r * math.sin(a), 5)])
        for frac in (1.0, 0.5, 0.0):
            if frac == 0.0:
                r = max(rb, rr + 0.05)
                a = c + beta
            else:
                t = frac * t_tip
                r = rb * math.sqrt(1.0 + t * t)
                a = c + (beta - (t - math.atan(t)))
            pts.append([round(cx0 + r * math.cos(a), 5), round(cy0 + r * math.sin(a), 5)])
    return pts


def build_herringbone_gear_cmds(
    name: str,
    *,
    module_mm: float = 1.0,
    teeth: int = 32,
    face_width_mm: float = 8.0,
    helix_angle_deg: float = 25.0,
    hand: int = 1,
    backlash_mm: float = 0.18,
    addendum_factor: float = 0.95,
    dedendum_factor: float = 1.25,
    center: Sequence[float] = (0.0, 0.0, 0.0),
    axis: str = "+Z",
    rotation_deg: float = 0.0,
    bore_dia_mm: Optional[float] = None,
    mode: str = "arcuate_3sec",
    use_offset_planes: bool = True,
    operation: str = "new",
    target_body: Optional[str] = None,
    body_name: Optional[str] = None,
) -> List[Cmd]:
    """Generate fast watertight native SolidCraft timeline commands for an ISO 53 herringbone gear.

    Uses equal-and-opposite pitch tangential shift `ds = (W/2) * tan(helix_angle_deg)` ->
    `twist_rad = hand * ds / R_pitch` so meshing pairs with opposite `hand` (+1 vs -1) and
    `180 + 180/Z_driven` phase alignment lock cleanly with 0 B-Rep interference across 360 deg.

    Modes:
      - `arcuate_3sec` (default, ~1.8s/gear): single 3-section `solid.loft` (bot -> mid -> top)
        creating a seamless arcuate herringbone chevron with zero midplane boolean seam.
      - `ruled_v` (~7.5s/gear): two 2-section ruled lofts (bot->mid, mid->top) joined for a sharp linear V.

    When `use_offset_planes=True` (default), creates named `construct.plane.offset` planes from
    the canonical `XY` / `YZ` / `XZ` origin plane so the resulting `.sc` file has **zero** floating
    unnamed `type: "custom"` planes!
    """
    x_dir, y_dir, normal = _plane_frame(axis)
    ox, oy, oz = [float(c) for c in center]
    nx, ny, nz = normal

    r_pitch = 0.5 * teeth * module_mm
    ds = (0.5 * face_width_mm) * math.tan(math.radians(helix_angle_deg))
    twist_rad = float(hand) * (ds / r_pitch)
    rot_rad = math.radians(rotation_deg)

    bname = target_body if operation == "join" and target_body else (body_name or name)
    sk_bot = f"{name}_HB_BotSk"
    sk_mid = f"{name}_HB_MidSk"
    sk_top = f"{name}_HB_TopSk"

    cmds: List[Cmd] = []

    if use_offset_planes:
        std_plane, sign = _std_plane_for_axis(axis)
        # Map 3D center into standard-plane (u, v) + normal offset w0
        # SolidCraft standard plane frames: XY=(+X,+Y,+Z), YZ=(+Y,+Z,+X), XZ=(+X,+Z,-Y)
        if std_plane == "XY":
            u0, v0, w0 = ox, oy, oz
            # For -Z, the gear advances in -Z so effective twist sign on XY is unchanged if we map w0 + sign*w
            # Note: XY plane always has x=+X, y=+Y; normal=+Z.
            extrude_dir = "positive" if sign > 0 else "negative"
        elif std_plane == "YZ":
            u0, v0, w0 = oy, oz, ox
            extrude_dir = "positive" if sign > 0 else "negative"
        else:
            # XZ plane in SolidCraft has x=+X, y=+Z, normal=-Y (verify: X cross Z = -Y)
            u0, v0, w0 = ox, oz, -oy
            # Wait: for axis="+Y", normal is +Y = -normal(XZ), so offset along XZ normal is -w!
            sign = -sign
            extrude_dir = "positive" if sign > 0 else "negative"

        p_bot = f"{name}_HB_BotPl"
        p_mid = f"{name}_HB_MidPl"
        p_top = f"{name}_HB_TopPl"
        cmds.extend([
            offset_plane(std_plane, f"{w0:.5f} mm", name=p_bot),
            offset_plane(std_plane, f"{w0 + sign * 0.5 * face_width_mm:.5f} mm", name=p_mid),
            offset_plane(std_plane, f"{w0 + sign * face_width_mm:.5f} mm", name=p_top),
        ])

        pts_end = _involute_gear_outline_pts(
            teeth, module_mm, backlash_mm, rot_rad + twist_rad,
            addendum_factor=addendum_factor, dedendum_factor=dedendum_factor,
            center_2d=(u0, v0),
        )
        pts_mid = _involute_gear_outline_pts(
            teeth, module_mm, backlash_mm, rot_rad,
            addendum_factor=addendum_factor, dedendum_factor=dedendum_factor,
            center_2d=(u0, v0),
        )
        cmds.extend([
            cmd("sketch.create", plane=p_bot, name=sk_bot),
            cmd("sketch.line", points=pts_end, closed=True),
            cmd("sketch.finish"),
            cmd("sketch.create", plane=p_mid, name=sk_mid),
            cmd("sketch.line", points=pts_mid, closed=True),
            cmd("sketch.finish"),
            cmd("sketch.create", plane=p_top, name=sk_top),
            cmd("sketch.line", points=pts_end, closed=True),
            cmd("sketch.finish"),
        ])
    else:
        def _plane_at(w_off: float) -> Dict[str, Any]:
            return {
                "origin": [round(ox + w_off * nx, 5), round(oy + w_off * ny, 5), round(oz + w_off * nz, 5)],
                "x_dir": x_dir,
                "y_dir": y_dir,
            }

        pts_end = _involute_gear_outline_pts(
            teeth, module_mm, backlash_mm, rot_rad + twist_rad,
            addendum_factor=addendum_factor, dedendum_factor=dedendum_factor,
        )
        pts_mid = _involute_gear_outline_pts(
            teeth, module_mm, backlash_mm, rot_rad,
            addendum_factor=addendum_factor, dedendum_factor=dedendum_factor,
        )
        cmds.extend([
            cmd("sketch.create", plane=_plane_at(0.0), name=sk_bot),
            cmd("sketch.line", points=pts_end, closed=True),
            cmd("sketch.finish"),
            cmd("sketch.create", plane=_plane_at(0.5 * face_width_mm), name=sk_mid),
            cmd("sketch.line", points=pts_mid, closed=True),
            cmd("sketch.finish"),
            cmd("sketch.create", plane=_plane_at(face_width_mm), name=sk_top),
            cmd("sketch.line", points=pts_end, closed=True),
            cmd("sketch.finish"),
        ])
        extrude_dir = "positive"

    if mode == "ruled_v":
        cmds.extend([
            cmd(
                "solid.loft",
                sections=[{"sketch": sk_bot}, {"sketch": sk_mid}],
                operation=operation,
                targets=[target_body] if operation == "join" and target_body else None,
                body_name=bname if operation == "new" else None,
                name=f"{name}_HB_BotHalf",
            ),
            cmd(
                "solid.loft",
                sections=[{"sketch": sk_mid}, {"sketch": sk_top}],
                operation="join",
                targets=[bname],
                name=f"{name}_HB_TopHalf",
            ),
        ])
    else:
        cmds.append(
            cmd(
                "solid.loft",
                sections=[{"sketch": sk_bot}, {"sketch": sk_mid}, {"sketch": sk_top}],
                operation=operation,
                targets=[target_body] if operation == "join" and target_body else None,
                body_name=bname if operation == "new" else None,
                name=f"{name}_HB_Loft",
            )
        )

    if bore_dia_mm is not None and bore_dia_mm > 0.0:
        if use_offset_planes:
            cmds.extend([
                cmd("sketch.create", plane=p_bot, name=f"{name}_HB_BoreSk"),
                cmd("sketch.circle.center", center=[round(u0, 5), round(v0, 5)], diameter=float(bore_dia_mm)),
                cmd("sketch.dimension", entities=["c1"], type="diameter", value=f"{bore_dia_mm:.4f} mm"),
                *_signed_dim_cmds("c1.center", u0, v0),
                cmd("sketch.finish"),
                cmd(
                    "solid.extrude",
                    distance=f"{face_width_mm + 0.4:.4f} mm",
                    direction=extrude_dir,
                    operation="cut",
                    targets=[bname],
                    name=f"{name}_HB_BoreCut",
                ),
            ])
        else:
            cmds.extend([
                cmd("sketch.create", plane=_plane_at(-0.2), name=f"{name}_HB_BoreSk"),
                cmd("sketch.circle.center", center=[0.0, 0.0], diameter=f"{bore_dia_mm:.4f} mm"),
                cmd("sketch.finish"),
                cmd(
                    "solid.extrude",
                    distance=f"{face_width_mm + 0.4:.4f} mm",
                    direction="positive",
                    operation="cut",
                    targets=[bname],
                    name=f"{name}_HB_BoreCut",
                ),
            ])

    return cmds
