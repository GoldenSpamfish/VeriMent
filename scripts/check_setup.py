"""Does this machine really work? Draws a part, bends it, and compares with the textbook. Run by scripts/setup_cloud.sh."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("VERIMENT_LIVE_DISABLE", "1")
bad = 0


def step(name, work):
    global bad
    t = time.time()
    try:
        said = work()
        print(f"  works    {name}: {said} ({time.time() - t:.0f} s)", flush=True)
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

            m = trimesh.load(d / "bar.stl", force="mesh")
            s = run_calculix_fea(m, d / "fea", name="Bar", material="asa_fdm_bambu", mesh_size_mm=3.0, fixed_regions=[{"kind": "plane", "axis": "z", "side": "min"}], load_regions=[{"kind": "plane", "axis": "z", "side": "max", "center": [0, 0, 50], "force_N": [10, 0, 0]}])
            hand = s["hand"][0]
            if abs(hand["by_hand"] / hand["solved"] - 1) > 0.1:
                raise RuntimeError(f"solved {hand['solved']} mm, but a hand calculation gives {hand['by_hand']} mm")
            return f"bends {hand['solved']:.2f} mm, {hand['by_hand']:.2f} mm by hand"

        def circuit():
            (d / "rc.cir").write_text("RC\nV1 a 0 5\nR1 a b 1k\nR2 b 0 1k\n.op\n.print op v(b)\n.end\n")
            r = subprocess.run(["ngspice", "-b", str(d / "rc.cir")], capture_output=True, text=True, timeout=60)
            if "2.500000e+00" not in r.stdout:
                raise RuntimeError(r.stderr or "no answer")
            return "a divider gives 2.5 V"

        def board():
            import runpy

            from cad_adapters.kicad.libraries import has_parts

            if not has_parts():
                import cad_adapters.kicad.pcb_builder  # noqa: F401

                return "ready. The parts library (10 MB) comes with your first new board"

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
