"""Execution backend detection & dispatching (Windows-native, WSL2, Docker, GPU).

Everything in Tiers 0-1 and core Tier 2 (tolerance sim, 6-DOF ROV sim, ngspice, SolidCraft)
runs natively on Windows. Heavy Linux-first Tier-2 solvers (OpenFOAM, CalculiX, Analysis Situs,
ArduSub SITL, Gazebo Harmonic, openEMS, AWS Palace, Renode) dispatch cleanly through WSL2 or
Docker when enabled, and degrade gracefully with actionable setup hints when absent.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class BackendProbe:
    name: str
    available: bool
    detail: str
    path: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE_TS: float = 0.0
_PROBE_CACHE_DATA: Optional[Dict[str, Any]] = None
_SC_VERSION_CACHE: Dict[str, Tuple[int, int, int]] = {}


def _run_quick(cmd: List[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        out = (p.stdout or "").strip() or (p.stderr or "").strip()
        return p.returncode, out
    except Exception as exc:
        return -1, str(exc)


def _detect_wsl_distro() -> Optional[str]:
    """Return preferred installed WSL2 distro name (preferring Ubuntu), or None."""
    wsl_exe = shutil.which("wsl")
    if not wsl_exe:
        return None
    try:
        p = subprocess.run([wsl_exe, "-l", "-q"], capture_output=True, timeout=5.0)
    except Exception:
        return None
    raw = p.stdout or p.stderr or b""
    if b"\x00" in raw:
        try:
            clean_out = raw.decode("utf-16-le", errors="replace").replace("\x00", "").strip()
        except Exception:
            clean_out = raw.decode("utf-8", errors="replace").replace("\x00", "").strip()
    else:
        clean_out = raw.decode("utf-8", errors="replace").strip()
    if p.returncode != 0 or not clean_out or "not installed" in clean_out.lower() or "no installed" in clean_out.lower():
        return None
    distros = [line.strip().lstrip("\ufeff") for line in clean_out.splitlines() if line.strip().lstrip("\ufeff")]
    for d in distros:
        if "ubuntu" in d.lower():
            return d
    return distros[0] if distros else None


def _find_solidcraft_cli_fast() -> Optional[str]:
    """Locate `solidcraft-cli` using stdlib only (avoids importing `trimesh`/`numpy` via `stl_cache`)."""
    env_exe = os.environ.get("SOLIDCRAFT_EXE")
    if env_exe and Path(env_exe).exists():
        return env_exe
    found = shutil.which("solidcraft-cli")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        user_win = Path(local_app) / "Programs" / "SolidCraft" / "solidcraft-cli.exe"
        if user_win.exists():
            return str(user_win)
    default_win = Path(r"C:\Program Files\SolidCraft\solidcraft-cli.exe")
    if default_win.exists():
        return str(default_win)
    return None


def _get_solidcraft_version_fast(sc_path: str) -> Tuple[int, int, int]:
    """Reuse `sc_client.get_solidcraft_version` cache if loaded, else cache locally without importing `cad_adapters`."""
    sc_mod = sys.modules.get("cad_adapters.solidcraft.engine.sc_client")
    if sc_mod is not None and hasattr(sc_mod, "get_solidcraft_version"):
        return sc_mod.get_solidcraft_version(sc_path)
    cached = _SC_VERSION_CACHE.get(sc_path)
    if cached is not None:
        return cached
    rc, out = _run_quick([sc_path, "--version"], timeout=10.0)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out or "") if rc == 0 or out else None
    ver = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (0, 0, 0)
    _SC_VERSION_CACHE[sc_path] = ver
    return ver


def _probe_solidcraft() -> BackendProbe:
    sc_path = _find_solidcraft_cli_fast()
    sc_detail = "Not found"
    if sc_path:
        ver = _get_solidcraft_version_fast(sc_path)
        if ver >= (0, 68, 0):
            sc_detail = f"SolidCraft {ver[0]}.{ver[1]}.{ver[2]} — Warm HTTP MCP, Code Mode, G2 Fillets & --transparent"
        elif ver > (0, 0, 0):
            sc_detail = f"SolidCraft {ver[0]}.{ver[1]}.{ver[2]} (Native Windows B-Rep CAD kernel)"
        else:
            sc_detail = "Native Windows B-Rep CAD kernel"
    return BackendProbe(
        name="SolidCraft CLI",
        available=bool(sc_path),
        detail=sc_detail,
        path=sc_path,
    )


def _find_kicad_paths_fast() -> Tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Pure-stdlib KiCad/ngspice locator (avoids importing `cad_adapters` -> `trimesh`/`numpy`)."""
    libs_mod = sys.modules.get("cad_adapters.kicad.libraries")
    if libs_mod is not None:
        return libs_mod.find_kicad_bin(), libs_mod.find_ngspice_dll(), libs_mod.find_kicad_cli()

    kicad_bin: Optional[Path] = None
    env_bin = os.environ.get("KICAD_BIN", "")
    if env_bin:
        p = Path(env_bin).expanduser()
        if (p / "kicad-cli.exe").exists() or (p / "kicad-cli").exists() or (p / "ngspice.dll").exists():
            kicad_bin = p.resolve()
    cli_which = shutil.which("kicad-cli")
    if kicad_bin is None and cli_which:
        kicad_bin = Path(cli_which).resolve().parent
    if kicad_bin is None:
        candidates: List[Path] = []
        local_app = os.environ.get("LOCALAPPDATA", "")
        for base in (
            Path(local_app) / "Programs" / "KiCad" if local_app else None,
            Path(r"C:\Program Files\KiCad"),
            Path(r"C:\Program Files (x86)\KiCad"),
        ):
            if base and base.is_dir():
                for sub in base.iterdir():
                    b = sub / "bin"
                    if b.is_dir() and ((b / "kicad-cli.exe").exists() or (b / "ngspice.dll").exists()):
                        candidates.append(b)
        if candidates:
            candidates.sort(
                key=lambda p: tuple(int(m) for m in re.findall(r"\d+", p.parent.name)) or (0,),
                reverse=True,
            )
            kicad_bin = candidates[0].resolve()
        else:
            for unix_bin in (Path("/usr/bin"), Path("/usr/local/bin"), Path("/Applications/KiCad/KiCad.app/Contents/MacOS")):
                if (unix_bin / "kicad-cli").exists():
                    kicad_bin = unix_bin
                    break

    kicad_cli: Optional[Path] = None
    if kicad_bin is not None:
        for name in ("kicad-cli.exe", "kicad-cli"):
            if (kicad_bin / name).exists():
                kicad_cli = kicad_bin / name
                break
    if kicad_cli is None and cli_which:
        kicad_cli = Path(cli_which)

    ngspice_dll: Optional[Path] = None
    if kicad_bin is not None:
        for name in ("ngspice.dll", "libngspice.so", "libngspice.so.0"):
            if (kicad_bin / name).exists():
                ngspice_dll = kicad_bin / name
                break
    if ngspice_dll is None and os.name != "nt":
        for pat in ("/usr/lib/*/libngspice.so*", "/usr/lib/libngspice.so*", "/usr/local/lib/libngspice.*", "/opt/homebrew/lib/libngspice*.dylib"):
            for hit in sorted(Path("/").glob(pat[1:])):
                ngspice_dll = hit
                break
            if ngspice_dll is not None:
                break
    return kicad_bin, ngspice_dll, kicad_cli


def _probe_kicad() -> BackendProbe:
    kicad_bin, ngspice_dll, kicad_cli = _find_kicad_paths_fast()
    return BackendProbe(
        name="KiCad 10 + ngspice" if kicad_bin else "ngspice (KiCad 10 not found)",
        available=bool(ngspice_dll and ngspice_dll.exists()),
        detail=(
            f"Boards and circuits ({kicad_bin})"
            if kicad_bin
            else "Circuits. Veriment makes and checks boards itself; open them in KiCad once before ordering"
        )
        if (ngspice_dll and ngspice_dll.exists())
        else "KiCad 10 ngspice not found",
        path=str(kicad_cli if (kicad_cli and kicad_cli.exists()) else (ngspice_dll or "")),
    )


def _probe_mujoco() -> BackendProbe:
    mj_mod = sys.modules.get("mujoco")
    if mj_mod is not None:
        ver = getattr(mj_mod, "__version__", "installed")
        return BackendProbe(name="MuJoCo Physics", available=True, detail=f"mujoco {ver}")
    try:
        if importlib.util.find_spec("mujoco") is None:
            return BackendProbe(
                name="MuJoCo Physics",
                available=False,
                detail="Install with: pip install mujoco",
            )
        try:
            ver = importlib.metadata.version("mujoco")
        except importlib.metadata.PackageNotFoundError:
            import mujoco  # type: ignore

            ver = getattr(mujoco, "__version__", "installed")
        return BackendProbe(
            name="MuJoCo Physics",
            available=True,
            detail=f"mujoco {ver}",
        )
    except Exception:
        return BackendProbe(
            name="MuJoCo Physics",
            available=False,
            detail="Install with: pip install mujoco",
        )


def _probe_gpu() -> BackendProbe:
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return BackendProbe(
            name="NVIDIA GPU",
            available=False,
            detail="No NVIDIA GPU detected",
        )
    rc, out = _run_quick([nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"])
    return BackendProbe(
        name="NVIDIA GPU",
        available=(rc == 0 and bool(out)),
        detail=out if rc == 0 else "No NVIDIA GPU detected",
    )


def _probe_bambu() -> BackendProbe:
    bambu_candidates = [
        Path(r"C:\Program Files\Bambu Studio\bambu-studio.exe"),
        Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
    ]
    bambu_found = shutil.which("bambu-studio")
    if not bambu_found and os.name != "nt":
        bambu_found = shutil.which("bambu-studio.exe")
    bambu_path = Path(bambu_found) if bambu_found else next((p for p in bambu_candidates if p.exists()), None)
    return BackendProbe(
        name="Bambu Studio CLI",
        available=bool(bambu_path and bambu_path.exists()),
        detail=f"Direct STL/3MF slicing & LAN print ({bambu_path})"
        if (bambu_path and bambu_path.exists())
        else "Optional — install Bambu Studio for direct slicing",
        path=str(bambu_path) if (bambu_path and bambu_path.exists()) else None,
    )


def _probe_wsl_docker_and_images() -> Tuple[BackendProbe, BackendProbe, bool, bool, str]:
    wsl_distro = _detect_wsl_distro()
    wsl_probe = BackendProbe(
        name="WSL2 Linux Backend",
        available=bool(wsl_distro),
        detail=(
            f"Active distro: {wsl_distro}"
            if wsl_distro
            else "Not installed — run solvers/wsl_templates/setup_wsl_docker.ps1 (Admin)"
        ),
        path=wsl_distro,
    )

    docker_bin = shutil.which("docker")
    docker_live = False
    docker_mode = None
    docker_detail = "Not installed — run solvers/wsl_templates/provision_wsl_docker.sh in WSL2"
    if docker_bin:
        rc, out = _run_quick([docker_bin, "version", "--format", "{{.Client.Version}}|{{.Server.Version}}"])
        if rc == 0 and "|" in out:
            cli_v, srv_v = (part.strip() for part in out.split("|", 1))
            if srv_v and "cannot connect" not in srv_v.lower():
                docker_live = True
                docker_mode = "windows"
                docker_detail = f"Docker Desktop (client {cli_v} / server {srv_v})"
    if not docker_live and wsl_distro:
        rc_w, srv_w = _run_quick(
            ["wsl", "-d", wsl_distro, "--", "docker", "version", "--format", "{{.Server.Version}}"],
            timeout=10.0,
        )
        if rc_w == 0 and srv_w.strip() and "cannot connect" not in srv_w.lower() and "not found" not in srv_w.lower():
            docker_live = True
            docker_mode = "wsl2"
            docker_detail = f"Docker CE {srv_w.strip()} (native inside WSL2 {wsl_distro})"

    docker_probe = BackendProbe(
        name="Docker Engine",
        available=docker_live,
        detail=docker_detail,
        path=docker_bin if docker_mode == "windows" else (f"wsl:{wsl_distro}:docker" if docker_mode == "wsl2" else None),
    )

    img_ok = False
    sitl_ok = False
    sitl_detail = "Not built yet — build via solvers/wsl_templates/Dockerfile.ardupilot"
    if docker_live:
        if docker_mode == "windows" and docker_bin:
            rc_imgs, imgs_out = _run_quick([docker_bin, "images", "--format", "{{.Repository}}:{{.Tag}}"])
        else:
            rc_imgs, imgs_out = _run_quick(
                ["wsl", "-d", str(wsl_distro), "--", "docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
                timeout=10.0,
            )
        if rc_imgs == 0 and imgs_out:
            img_lines = [ln.strip() for ln in imgs_out.splitlines() if ln.strip()]
            img_ok = "ag-env-tier2:latest" in img_lines
            sitl_imgs = [ln for ln in img_lines if ln.startswith(("ag-env-ardupilot", "ag-env-ardusub", "px4io/"))]
            if sitl_imgs:
                sitl_ok = True
                sitl_detail = f"{', '.join(sitl_imgs[:3])} (compiled SITL ELF + MAVLink + JSON lockstep)"

    return wsl_probe, docker_probe, img_ok, sitl_ok, sitl_detail


def _probe_base_cached(*, force: bool = False, ttl_s: float = 120.0) -> Dict[str, Any]:
    global _PROBE_CACHE_TS, _PROBE_CACHE_DATA
    now = time.monotonic()
    with _PROBE_CACHE_LOCK:
        if not force and _PROBE_CACHE_DATA is not None and (now - _PROBE_CACHE_TS) < ttl_s:
            return _PROBE_CACHE_DATA

    with ThreadPoolExecutor(max_workers=6) as pool:
        f_sc = pool.submit(_probe_solidcraft)
        f_kc = pool.submit(_probe_kicad)
        f_mj = pool.submit(_probe_mujoco)
        f_gpu = pool.submit(_probe_gpu)
        f_bambu = pool.submit(_probe_bambu)
        f_wd = pool.submit(_probe_wsl_docker_and_images)

        wsl_probe, docker_probe, img_ok, sitl_ok, sitl_detail = f_wd.result()
        data = {
            "solidcraft": f_sc.result(),
            "kicad_ngspice": f_kc.result(),
            "mujoco": f_mj.result(),
            "cuda_gpu": f_gpu.result(),
            "wsl2": wsl_probe,
            "bambu_studio": f_bambu.result(),
            "docker": docker_probe,
            "img_ok": img_ok,
            "sitl_ok": sitl_ok,
            "sitl_detail": sitl_detail,
        }

    with _PROBE_CACHE_LOCK:
        _PROBE_CACHE_DATA = data
        _PROBE_CACHE_TS = time.monotonic()
    return data


def probe_backends(
    *,
    include_emulation_images: Optional[bool] = None,
    force: bool = False,
    refresh: bool = False,
    ttl_s: float = 120.0,
) -> Dict[str, BackendProbe]:
    base = _probe_base_cached(force=bool(force or refresh), ttl_s=ttl_s)
    probes: Dict[str, BackendProbe] = {
        k: BackendProbe(**asdict(base[k]))
        for k in ("solidcraft", "kicad_ngspice", "mujoco", "cuda_gpu", "wsl2", "bambu_studio", "docker")
    }
    img_ok = bool(base["img_ok"])
    sitl_ok = bool(base["sitl_ok"])
    sitl_detail = str(base["sitl_detail"])

    probes["tier2_container"] = BackendProbe(
        name="Tier-2 Solver Container",
        available=img_ok,
        detail="ag-env-tier2:latest (OpenFOAM, CalculiX, Gmsh, CoolProp)"
        if img_ok
        else "Not built yet — build via solvers/wsl_templates/Dockerfile.tier2",
    )
    if not img_ok and local_solvers():
        missing = [
            t
            for t in ("ccx", "gmsh", "simpleFoam")
            if not (
                shutil.which(t)
                or shutil.which(t, path=os.path.join(os.environ.get("VERIMENT_SOLVER_PREFIX", "") or _machine().get("foam", ""), "bin"))
            )
        ]
        have_gmsh = "gmsh" not in missing or importlib.util.find_spec("gmsh") is not None
        missing = [t for t in missing if t != "gmsh" or not have_gmsh]
        probes["tier2_container"] = BackendProbe(
            "Tier-2 Solver Container",
            "ccx" not in missing and have_gmsh,
            "Solvers installed on this machine" + (f"; missing {', '.join(missing)}" if missing else ""),
        )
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
    raw = str(win_path)
    if raw.startswith("/") and not raw.startswith("//"):
        return raw
    if raw.startswith("\\\\") or raw.startswith("//"):
        rc, out = _run_quick(["wsl", "wslpath", "-a", raw], timeout=5.0)
        if rc == 0 and out.startswith("/"):
            return out.splitlines()[0].strip()
        raise ValueError(f"UNC network paths are not supported for WSL2 mount translation: {win_path!r}")
    p = Path(win_path).resolve()
    drive = p.drive.rstrip(":").lower()
    if not drive:
        return p.as_posix()
    rest = p.as_posix().split(":", 1)[-1].lstrip("/")
    return f"/mnt/{drive}/{rest}"


def run_in_wsl(command: str, distro: Optional[str] = None, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    """Execute a Tier-2 Linux command inside WSL2 if installed."""
    args = ["wsl"]
    if distro:
        args += ["-d", distro]
    args += ["bash", "-lc", command]
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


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
    """Whether to use the solvers installed on this machine instead of the Docker image.

    On after scripts/setup_cloud.sh, or with VERIMENT_LOCAL_SOLVERS=1. VERIMENT_LOCAL_SOLVERS=0 turns it off."""
    want = os.environ.get("VERIMENT_LOCAL_SOLVERS", "")
    if want == "0":
        return False
    if want == "1":
        return shutil.which("bash") is not None
    return sys.platform.startswith("linux") and _machine().get("solvers") == "here" and shutil.which("bash") is not None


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
    uid_tag = str(os.getuid()) if hasattr(os, "getuid") else "user"
    lock_path = Path(tempfile.gettempdir()) / f"veriment_workspace_{uid_tag}.lock"
    with open(lock_path, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one run at a time shares the name
        if link.is_symlink():
            link.unlink()  # left by a run that was stopped
        if link.exists():
            raise RuntimeError("/workspace already exists on this machine, so the solvers can't be run here without Docker.")
        link.symlink_to(folder)
        try:
            return subprocess.run(
                ["bash", "-c", command],
                cwd=str(folder),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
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
                return subprocess.run(
                    args,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
            except FileNotFoundError:
                if local_solvers():
                    return _run_here(command, Path(mount_dir).resolve(), {**os.environ, **(env_vars or {})}, timeout)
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
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        if local_solvers():
            return _run_here(command, Path(mount_dir).resolve(), {**os.environ, **(env_vars or {})}, timeout)
        raise RuntimeError(f"WSL/Docker executable not found: {exc}") from exc
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        if cname:
            _cleanup_docker_container(None, wsl_distro, cname)
        raise
