"""Execution backend detection & dispatching (Windows-native, WSL2, Docker, GPU).

Everything in Tiers 0-1 and core Tier 2 (tolerance sim, 6-DOF ROV sim, ngspice, SolidCraft)
runs natively on Windows. Heavy Linux-first Tier-2 solvers (OpenFOAM, CalculiX, Analysis Situs,
ArduSub SITL, Gazebo Harmonic, openEMS, AWS Palace, Renode) dispatch cleanly through WSL2 or
Docker when enabled, and degrade gracefully with actionable setup hints when absent.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import shutil
import subprocess
from typing import Dict, List, Optional


@dataclass
class BackendProbe:
    name: str
    available: bool
    detail: str
    path: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


def _run_quick(cmd: List[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (p.stdout or "").strip() or (p.stderr or "").strip()
        return p.returncode, out
    except Exception as exc:
        return -1, str(exc)


def _detect_wsl_distro() -> Optional[str]:
    """Return preferred installed WSL2 distro name (preferring Ubuntu), or None."""
    rc, out = _run_quick(["wsl", "-l", "-q"])
    clean_out = out.replace("\x00", "").strip()
    if rc != 0 or not clean_out or "not installed" in clean_out.lower() or "no installed" in clean_out.lower():
        return None
    distros = [line.strip() for line in clean_out.splitlines() if line.strip()]
    for d in distros:
        if "ubuntu" in d.lower():
            return d
    return distros[0] if distros else None


def probe_backends() -> Dict[str, BackendProbe]:
    probes: Dict[str, BackendProbe] = {}

    # SolidCraft CLI (native Windows)
    sc_default = Path(r"C:\Program Files\SolidCraft\solidcraft-cli.exe")
    sc_path = shutil.which("solidcraft-cli") or (str(sc_default) if sc_default.exists() else None)
    probes["solidcraft"] = BackendProbe(
        name="SolidCraft CLI",
        available=bool(sc_path),
        detail="Native Windows B-Rep CAD kernel" if sc_path else "Not found",
        path=sc_path,
    )

    # KiCad 10 + ngspice.dll (native Windows)
    kicad_bin = Path(r"C:\Program Files\KiCad\10.0\bin")
    ngspice_dll = kicad_bin / "ngspice.dll"
    kicad_cli = kicad_bin / "kicad-cli.exe"
    probes["kicad_ngspice"] = BackendProbe(
        name="KiCad 10 + ngspice.dll",
        available=ngspice_dll.exists(),
        detail="Native Windows EDA + SPICE engine" if ngspice_dll.exists() else "KiCad 10 ngspice.dll not found",
        path=str(kicad_cli if kicad_cli.exists() else ngspice_dll),
    )

    # MuJoCo (native Windows Python)
    try:
        import mujoco  # type: ignore
        probes["mujoco"] = BackendProbe(
            name="MuJoCo Physics",
            available=True,
            detail=f"mujoco {mujoco.__version__} (native Windows)",
        )
    except Exception:
        probes["mujoco"] = BackendProbe(
            name="MuJoCo Physics",
            available=False,
            detail="Install with: uv pip install mujoco",
        )

    # NVIDIA GPU
    rc, out = _run_quick(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])
    probes["cuda_gpu"] = BackendProbe(
        name="NVIDIA GPU",
        available=(rc == 0 and bool(out)),
        detail=out if rc == 0 else "No NVIDIA GPU detected",
    )

    # WSL2
    wsl_distro = _detect_wsl_distro()
    probes["wsl2"] = BackendProbe(
        name="WSL2 Linux Backend",
        available=bool(wsl_distro),
        detail=(f"Active distro: {wsl_distro}" if wsl_distro
                else "Not installed — run solvers/wsl_templates/setup_wsl_docker.ps1 (Admin)"),
        path=wsl_distro,
    )

    # Docker Engine (supports native Windows Docker Desktop OR native Docker CE inside WSL2!)
    docker_bin = shutil.which("docker")
    docker_live = False
    docker_mode = None
    docker_detail = "Not installed — run solvers/wsl_templates/provision_wsl_docker.sh in WSL2"
    if docker_bin:
        rc, out = _run_quick([docker_bin, "version", "--format", "{{.Client.Version}}"])
        rc_srv, srv_out = _run_quick([docker_bin, "version", "--format", "{{.Server.Version}}"])
        if rc == 0 and rc_srv == 0 and bool(srv_out):
            docker_live = True
            docker_mode = "windows"
            docker_detail = f"Docker Desktop (client {out} / server {srv_out})"
    if not docker_live and wsl_distro:
        rc_w, srv_w = _run_quick(["wsl", "-d", wsl_distro, "--", "docker", "version", "--format", "{{.Server.Version}}"], timeout=10.0)
        if rc_w == 0 and srv_w.strip() and "cannot connect" not in srv_w.lower() and "not found" not in srv_w.lower():
            docker_live = True
            docker_mode = "wsl2"
            docker_detail = f"Docker CE {srv_w.strip()} (native inside WSL2 {wsl_distro})"

    probes["docker"] = BackendProbe(
        name="Docker Engine",
        available=docker_live,
        detail=docker_detail,
        path=docker_bin if docker_mode == "windows" else (f"wsl:{wsl_distro}:docker" if docker_mode == "wsl2" else None),
    )

    # Tier-2 Solver Container (`ag-env-tier2:latest`) & Generic ArduPilot/SITL Container
    img_ok = False
    sitl_ok = False
    sitl_detail = "Not built yet — build via solvers/wsl_templates/Dockerfile.ardupilot"
    if docker_live:
        if docker_mode == "windows" and docker_bin:
            rc_img, img_out = _run_quick([docker_bin, "images", "-q", "ag-env-tier2:latest"])
            rc_sitl, sitl_out = _run_quick([docker_bin, "images", "--format", "{{.Repository}}:{{.Tag}}"])
        else:
            rc_img, img_out = _run_quick(["wsl", "-d", str(wsl_distro), "--", "docker", "images", "-q", "ag-env-tier2:latest"], timeout=10.0)
            rc_sitl, sitl_out = _run_quick(["wsl", "-d", str(wsl_distro), "--", "docker", "images", "--format", "{{.Repository}}:{{.Tag}}"], timeout=10.0)
        img_ok = (rc_img == 0 and bool(img_out.strip()))
        if rc_sitl == 0:
            sitl_imgs = [ln.strip() for ln in sitl_out.splitlines() if ln.strip().startswith(("ag-env-ardupilot", "ag-env-ardusub", "px4io/"))]
            if sitl_imgs:
                sitl_ok = True
                sitl_detail = f"{', '.join(sitl_imgs[:3])} (compiled SITL ELF + MAVLink + JSON lockstep)"
    probes["tier2_container"] = BackendProbe(
        name="Tier-2 Solver Container",
        available=img_ok,
        detail="ag-env-tier2:latest (OpenFOAM, CalculiX, Gmsh, CoolProp)" if img_ok else "Not built yet — build via solvers/wsl_templates/Dockerfile.tier2",
    )
    probes["ardupilot_sitl"] = BackendProbe(
        name="ArduPilot / PX4 SITL Image",
        available=sitl_ok,
        detail=sitl_detail,
    )

    return probes


def windows_to_wsl_path(win_path: str | Path) -> str:
    """Convert C:\\Users\\foo to /mnt/c/Users/foo for WSL2 solver dispatch."""
    p = Path(win_path).resolve()
    drive = p.drive.rstrip(":").lower()
    rest = p.as_posix().split(":", 1)[-1].lstrip("/")
    return f"/mnt/{drive}/{rest}"


def run_in_wsl(command: str, distro: Optional[str] = None, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    """Execute a Tier-2 Linux command inside WSL2 if installed."""
    args = ["wsl"]
    if distro:
        args += ["-d", distro]
    args += ["bash", "-lc", command]
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def run_in_docker(
    command: str,
    mount_dir: str | Path,
    *,
    image: str = "ag-env-tier2:latest",
    gpus: bool = False,
    timeout: int = 900,
) -> subprocess.CompletedProcess[str]:
    """Execute a Tier-2 Linux solver inside Docker (Windows Docker Desktop OR WSL2-native Docker CE)."""
    docker_bin = shutil.which("docker")
    if docker_bin:
        rc_srv, _ = _run_quick([docker_bin, "version", "--format", "{{.Server.Version}}"])
        if rc_srv == 0:
            host_dir = str(Path(mount_dir).resolve())
            args = [docker_bin, "run", "--rm", "-v", f"{host_dir}:/workspace", "-w", "/workspace"]
            if gpus:
                args += ["--gpus", "all"]
            args += [image, "bash", "-lc", command]
            return subprocess.run(args, capture_output=True, text=True, timeout=timeout)

    wsl_distro = _detect_wsl_distro()
    if not wsl_distro:
        raise RuntimeError("Neither Windows Docker Desktop nor WSL2 Docker Engine is available.")
    wsl_mount = windows_to_wsl_path(mount_dir)
    args = ["wsl", "-d", wsl_distro, "--", "docker", "run", "--rm", "-v", f"{wsl_mount}:/workspace", "-w", "/workspace"]
    if gpus:
        args += ["--gpus", "all"]
    args += [image, "bash", "-lc", command]
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
