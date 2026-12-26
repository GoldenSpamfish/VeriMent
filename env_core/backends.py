"""Execution backend detection & dispatching (Windows-native, WSL2, Docker, GPU).

Everything in Tiers 0-1 and core Tier 2 (tolerance sim, 6-DOF ROV sim, ngspice, SolidCraft)
runs natively on Windows. Heavy Linux-first Tier-2 solvers (OpenFOAM, CalculiX, Analysis Situs,
ArduSub SITL, Gazebo Harmonic, openEMS, AWS Palace, Renode) dispatch cleanly through WSL2 or
Docker when enabled, and degrade gracefully with actionable setup hints when absent.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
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


def probe_backends(*, include_emulation_images: Optional[bool] = None) -> Dict[str, BackendProbe]:
    probes: Dict[str, BackendProbe] = {}

    # SolidCraft CLI (native Windows — PATH, SOLIDCRAFT_EXE, %LOCALAPPDATA%\Programs\SolidCraft, or Program Files)
    from env_core.stl_cache import find_solidcraft_cli

    sc_path = find_solidcraft_cli()
    sc_detail = "Not found"
    if sc_path:
        from cad_adapters.solidcraft.engine.sc_client import get_solidcraft_version

        ver = get_solidcraft_version(sc_path)
        if ver >= (0, 68, 0):
            sc_detail = f"SolidCraft {ver[0]}.{ver[1]}.{ver[2]} — Warm HTTP MCP, Code Mode, G2 Fillets & --transparent"
        elif ver > (0, 0, 0):
            sc_detail = f"SolidCraft {ver[0]}.{ver[1]}.{ver[2]} (Native Windows B-Rep CAD kernel)"
        else:
            sc_detail = "Native Windows B-Rep CAD kernel"
    probes["solidcraft"] = BackendProbe(
        name="SolidCraft CLI",
        available=bool(sc_path),
        detail=sc_detail,
        path=sc_path,
    )

    # KiCad 10 + ngspice.dll (native Windows — PATH, KICAD_BIN, user-scope, or system install)
    from cad_adapters.kicad.libraries import find_kicad_bin, find_kicad_cli, find_ngspice_dll

    kicad_bin = find_kicad_bin()
    ngspice_dll = find_ngspice_dll()
    kicad_cli = find_kicad_cli()
    probes["kicad_ngspice"] = BackendProbe(
        name="KiCad 10 + ngspice" if kicad_bin else "ngspice (KiCad 10 not found)",
        available=bool(ngspice_dll and ngspice_dll.exists()),
        detail=(f"Boards and circuits ({kicad_bin})" if kicad_bin else "Circuits. VeriMent makes and checks boards itself; open them in KiCad once before ordering") if (ngspice_dll and ngspice_dll.exists()) else "KiCad 10 ngspice not found",
        path=str(kicad_cli if (kicad_cli and kicad_cli.exists()) else (ngspice_dll or "")),
    )

    # MuJoCo
    try:
        import mujoco  # type: ignore
        probes["mujoco"] = BackendProbe(
            name="MuJoCo Physics",
            available=True,
            detail=f"mujoco {mujoco.__version__}",
        )
    except Exception:
        probes["mujoco"] = BackendProbe(
            name="MuJoCo Physics",
            available=False,
            detail="Install with: pip install mujoco",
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

    # Bambu Studio CLI (direct FDM slicing & LAN printing)
    bambu_candidates = [
        Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe"),
        Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
    ]
    bambu_found = shutil.which("bambu-studio") or shutil.which("bambu-studio.exe")
    bambu_path = Path(bambu_found) if bambu_found else next((p for p in bambu_candidates if p.exists()), None)
    probes["bambu_studio"] = BackendProbe(
        name="Bambu Studio CLI",
        available=bool(bambu_path and bambu_path.exists()),
        detail=f"Direct STL/3MF slicing & LAN print ({bambu_path})" if (bambu_path and bambu_path.exists()) else "Optional — install Bambu Studio for direct slicing",
        path=str(bambu_path) if (bambu_path and bambu_path.exists()) else None,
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
    if not img_ok and local_solvers():
        missing = [t for t in ("ccx", "gmsh", "simpleFoam") if not (shutil.which(t) or shutil.which(t, path=os.path.join(os.environ.get("VERIMENT_SOLVER_PREFIX", "") or _machine().get("foam", ""), "bin")))]
        have_gmsh = "gmsh" not in missing or importlib.util.find_spec("gmsh") is not None
        missing = [t for t in missing if t != "gmsh" or not have_gmsh]
        probes["tier2_container"] = BackendProbe("Tier-2 Solver Container", "ccx" not in missing and have_gmsh, "Solvers installed on this machine" + (f"; missing {', '.join(missing)}" if missing else ""))
    # Another machine can run the solvers instead (`env-machines`). If it can't, say so rather than quietly run here
    from env_core import machines

    try:
        other = machines.selected()
        if other:
            remote_ok, remote_detail = machines.ready(other)
            probes["tier2_container"] = BackendProbe("Tier-2 Solver Container", remote_ok, remote_detail)
    except machines.MachineError as exc:
        probes["tier2_container"] = BackendProbe("Tier-2 Solver Container", False, str(exc))

    show_emulation = include_emulation_images
    if show_emulation is None:
        try:
            from env_core.user_profile import list_installed_personal_stacks

            stacks = set(list_installed_personal_stacks())
            show_emulation = bool(stacks & {"ardupilot", "px4"})
        except Exception:
            show_emulation = False

    if show_emulation:
        probes["ardupilot_sitl"] = BackendProbe(
            name="ArduPilot / PX4 SITL Image (Personal Stack)",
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


def _sanitize_container_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.-]+", "_", name.strip())
    return cleaned.strip("._-") or f"veriment_{os.getpid()}"


def _cleanup_docker_container(docker_bin: Optional[str], wsl_distro: Optional[str], container_name: str) -> None:
    if not container_name:
        return
    if docker_bin:
        _run_quick([docker_bin, "rm", "-f", container_name], timeout=10)
    elif wsl_distro:
        _run_quick(["wsl", "-d", wsl_distro, "--", "docker", "rm", "-f", container_name], timeout=10)


MACHINE = Path("/opt/veriment/machine")  # written by scripts/setup_cloud.sh


def _machine() -> Dict[str, str]:
    try:
        return dict(ln.split("=", 1) for ln in MACHINE.read_text(encoding="utf-8").splitlines() if "=" in ln)
    except OSError:
        return {}


def local_solvers() -> bool:
    """Whether to use the solvers installed on this Linux machine instead of the Docker image.

    On after scripts/setup_cloud.sh, or with VERIMENT_LOCAL_SOLVERS=1. VERIMENT_LOCAL_SOLVERS=0 turns it off."""
    want = os.environ.get("VERIMENT_LOCAL_SOLVERS", "")
    return sys.platform.startswith("linux") and (want == "1" or (not want and _machine().get("solvers") == "here")) and shutil.which("bash") is not None


def _run_here(command: str, folder: Path, env: Dict[str, str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Run a container command here. The scripts expect their files at /workspace, so that name points at `folder` while they run."""
    import fcntl

    extra = env.get("VERIMENT_SOLVER_PREFIX", "") or _machine().get("foam", "")  # a folder with bin/ and etc/ of a newer OpenFOAM
    if extra:
        env["PATH"] = f"{extra}/bin{os.pathsep}{env.get('PATH', '')}"
        env.setdefault("WM_PROJECT_DIR", extra)
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"  # the scripts call python3, which needs this environment's packages
    link = Path("/workspace")
    if link.is_symlink() and os.readlink(link) == "/opt/veriment/job":
        link = Path("/opt/veriment/job")  # made by scripts/setup_cloud.sh, for users who can't write in /
    with open(Path(tempfile.gettempdir()) / "veriment_workspace.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one run at a time shares the name
        if link.is_symlink():
            link.unlink()  # left by a run that was stopped
        if link.exists():
            raise RuntimeError("/workspace already exists on this machine, so the solvers can't be run here without Docker.")
        link.symlink_to(folder)
        try:
            return subprocess.run(["bash", "-c", command], cwd=str(folder), env=env, capture_output=True, text=True, timeout=timeout)
        finally:
            link.unlink(missing_ok=True)


def run_in_docker(
    command: str,
    mount_dir: str | Path,
    *,
    image: str = "ag-env-tier2:latest",
    gpus: bool = False,
    timeout: int = 900,
    container_name: Optional[str] = None,
    env_vars: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a Tier-2 Linux solver inside Docker: on the machine chosen with `env-machines`, or here (Docker Desktop or WSL2)."""
    from env_core import machines

    other = machines.selected()
    if other:
        return machines.run(other, command, mount_dir, image=image, gpus=gpus, timeout=timeout, container_name=container_name, env_vars=env_vars)

    env_flags: List[str] = []
    if env_vars:
        for k, v in env_vars.items():
            env_flags.extend(["-e", f"{k}={v}"])

    cname = _sanitize_container_name(container_name) if container_name else ""
    name_flags = ["--name", cname] if cname else []

    docker_bin = shutil.which("docker")
    if docker_bin:
        rc_srv, _ = _run_quick([docker_bin, "version", "--format", "{{.Server.Version}}"])
        if rc_srv == 0 and local_solvers():  # Docker can be running without our image, which can't be downloaded
            rc_img, ids = _run_quick([docker_bin, "images", "-q", image])
            if rc_img != 0 or not ids.strip():
                return _run_here(command, Path(mount_dir).resolve(), {**os.environ, **(env_vars or {})}, timeout)
        if rc_srv == 0:
            if cname:
                _cleanup_docker_container(docker_bin, None, cname)
            host_dir = str(Path(mount_dir).resolve())
            args = [
                docker_bin, "run", "--rm",
                *name_flags,
                *env_flags,
                "-v", f"{host_dir}:/workspace",
                "-w", "/workspace",
            ]
            if gpus:
                args += ["--gpus", "all"]
            args += [image, "bash", "-lc", command]
            try:
                return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                if cname:
                    _cleanup_docker_container(docker_bin, None, cname)
                raise

    wsl_distro = _detect_wsl_distro()
    if not wsl_distro and local_solvers():
        return _run_here(command, Path(mount_dir).resolve(), {**os.environ, **(env_vars or {})}, timeout)
    if not wsl_distro:
        raise RuntimeError("Neither Windows Docker Desktop nor WSL2 Docker Engine is available.")
    if cname:
        _cleanup_docker_container(None, wsl_distro, cname)
    wsl_mount = windows_to_wsl_path(mount_dir)
    args = [
        "wsl", "-d", wsl_distro, "--", "docker", "run", "--rm",
        *name_flags,
        *env_flags,
        "-v", f"{wsl_mount}:/workspace",
        "-w", "/workspace",
    ]
    if gpus:
        args += ["--gpus", "all"]
    args += [image, "bash", "-lc", command]
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        if cname:
            _cleanup_docker_container(None, wsl_distro, cname)
        raise
