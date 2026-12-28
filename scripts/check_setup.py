"""Does this machine really work? Draws a part, bends it, and compares with the textbook. Run by scripts/setup_cloud.sh."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("VERIMENT_LIVE_DISABLE", "1")
bad = 0


class _SkippedStep(Exception):
    """Raised when an optional check cannot run yet and should be reported as SKIPPED."""


def step(name, work):
    global bad
    t = time.time()
    try:
        said = work()
        print(f"  works    {name}: {said} ({time.time() - t:.0f} s)", flush=True)
    except _SkippedStep as exc:
        print(f"  SKIPPED  {name}: {str(exc).strip()[:300]} ({time.time() - t:.0f} s)", flush=True)
    except Exception as exc:  # noqa: BLE001 - every line should be tried
        bad += 1
        print(f"  FAILED   {name}: {type(exc).__name__}: {str(exc).strip()[:300]}", flush=True)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="veriment_check_") as td:
        d = Path(td)

        def cad():
            import gmsh

            gmsh.initialize()
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.occ.addBox(-6, -4, -50, 12, 8, 100)
            gmsh.model.occ.synchronize()
            gmsh.write(str(d / "bar.step"))
            gmsh.finalize()
            exe = os.environ.get("SOLIDCRAFT_EXE") or shutil.which("solidcraft-cli")
            if not exe:
                raise RuntimeError("solidcraft-cli isn't on the path")
            r = subprocess.run([exe, "run", "--in", str(d / "bar.step"), "--save", str(d / "bar.sc"), "--out", str(d / "bar.stl"), "--quiet"], capture_output=True, text=True, timeout=120)
            if r.returncode or not (d / "bar.sc").is_file():
                raise RuntimeError(r.stderr or "nothing was written")
            return "made a part and saved it as .sc"

        def stress():
            import trimesh

            from solvers.calculix_fea import run_calculix_fea

            bar_stl = d / "bar.stl"
            if bar_stl.is_file():
                m = trimesh.load(bar_stl, force="mesh")
            else:
                # Decouple FEA verification from cad() so a CAD error doesn't cause a spurious FileNotFoundError
                m = trimesh.creation.box(extents=[12.0, 8.0, 100.0])
            s = run_calculix_fea(m, d / "fea", name="Bar", material="asa_fdm_bambu", mesh_size_mm=3.0, fixed_regions=[{"kind": "plane", "axis": "z", "side": "min"}], load_regions=[{"kind": "plane", "axis": "z", "side": "max", "center": [0, 0, 50], "force_N": [10, 0, 0]}])
            hands = s.get("hand") or []
            if not hands:
                raise RuntimeError("CalculiX returned no hand-check comparison entries")
            hand = hands[0]
            solved = float(hand.get("solved", 0.0) or 0.0)
            by_hand = float(hand.get("by_hand", 0.0) or 0.0)
            if abs(solved) < 1e-12:
                raise RuntimeError(f"CalculiX returned zero deflection (solved={solved} mm, hand={by_hand} mm)")
            if abs(by_hand / solved - 1.0) > 0.1:
                raise RuntimeError(f"solved {solved} mm, but a hand calculation gives {by_hand} mm")
            return f"bends {solved:.2f} mm, {by_hand:.2f} mm by hand"

        def circuit():
            (d / "rc.cir").write_text("RC\nV1 a 0 5\nR1 a b 1k\nR2 b 0 1k\n.op\n.print op v(b)\n.end\n", encoding="utf-8")
            r = subprocess.run(["ngspice", "-b", str(d / "rc.cir")], capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError(f"ngspice exited with code {r.returncode}: {(r.stderr or r.stdout).strip()[:200]}")
            m = re.search(r"v\(b\)\s*=\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", r.stdout, re.IGNORECASE)
            if not m:
                raise RuntimeError(r.stderr or "could not parse v(b) from ngspice output")
            vb = float(m.group(1))
            if abs(vb - 2.5) > 1e-3:
                raise RuntimeError(f"expected v(b)=2.5 V, got {vb:.6g} V")
            return f"a divider gives {vb:.2f} V"

        def board():
            import runpy

            from cad_adapters.kicad.libraries import has_parts

            if not has_parts():
                import cad_adapters.kicad.pcb_builder  # noqa: F401

                raise _SkippedStep("KiCad parts library (10 MB) not downloaded yet; downloads on first new board")

            got = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples" / "fan_switch_board.py"))["build"](d / "board")
            if got["drc_errors"] or got["erc_errors"] or got["unconnected_items"] or not Path(got["exports"]["gerbers_zip"]).is_file():
                raise RuntimeError("the example board has errors")
            return f"made one with {got['component_count']} parts, with its Gerbers"

        def motion():
            from solvers.tolerance_sim import run_mujoco_stroke_bind_check as slide

            free, stuck = (slide(misalignment_mm=m, stiffness_n_per_mm=400.0, drive_force_n=25.0, stroke_m=0.2) for m in (0.0, 0.5))
            if not (free["ran"] and stuck["ran"]) or free["stalled"] or not stuck["stalled"]:
                raise RuntimeError("MuJoCo gave no answer or a wrong one")
            return "a straight slide runs and a crooked one jams"

        def page():
            from env_core import method, views, workbench_server  # noqa: F401

            return "the workbench loads"

        step("CAD", cad)
        step("Stress", stress)
        step("Circuits", circuit)
        step("Circuit boards", board)
        step("Motion physics", motion)
        step("Workbench", page)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
