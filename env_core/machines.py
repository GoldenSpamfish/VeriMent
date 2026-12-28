"""Run heavy solvers on another of the user's computers, over SSH.

`backends.run_in_docker` hands a job to the chosen machine. The job's folder is sent, the same command runs in the same
container image there, and what it changed comes back, so a solver can't tell the difference. The other machine needs SSH,
bash, and either Docker with that image or the solvers themselves, which `env-machines setup NAME` puts on Ubuntu 24.04. Its
own SSH keys and settings are used, so no password is ever stored.

Machines belong to this computer, not to a project: `~/.veriment/machines.yaml`

    use: lab                              # leave out to run here
    machines:
      lab: {ssh: me@lab}                  # Linux with Docker
      tower: {ssh: tower, shell: "wsl -d Ubuntu-24.04 -- bash -s"}   # Windows, with Docker inside WSL
      big: {ssh: big, folder: /scratch}   # where job folders go, instead of the home folder

`VERIMENT_RUN_ON=lab` or `--on lab` picks a machine for one run, and `here` runs on this computer. A machine that can't be
reached is an error: a job never moves to another computer by itself.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence
import uuid

import yaml

IMAGE = "ag-env-tier2:latest"
HERE = "here"
SEND_S = 1800  # extra time for sending and fetching files
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}")
_seen_lock = threading.Lock()
_seen: Dict[str, tuple[Any, ...]] = {}
_NEG_CACHE_S = 30.0


class MachineError(RuntimeError):
    """Shown to the user as is."""


# --- Which machine -----------------------------------------------------------


def config_path() -> Path:
    return Path(os.environ.get("VERIMENT_HOME") or Path.home() / ".veriment") / "machines.yaml"


def load() -> Dict[str, Any]:
    p = config_path()
    if not p.is_file():
        return {"use": HERE, "machines": {}}
    try:
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError) as exc:
        raise MachineError(f"{p} can't be read: {' '.join(str(exc).split())[:200]}") from exc
    found = cfg.get("machines") if isinstance(cfg, dict) else None
    if not isinstance(cfg, dict) or not isinstance(found or {}, dict):
        raise MachineError(f"{p} must have a `machines` list of names")
    return {"use": str(cfg.get("use") or HERE), "machines": {str(k): _clean(str(k), v) for k, v in (found or {}).items()}}


def _clean(name: str, m: Any) -> Dict[str, str]:
    if not _NAME.fullmatch(name) or name == HERE:
        raise MachineError(f"`{name}` can't be a machine name. Use letters, digits, - and _")
    m = m if isinstance(m, dict) else {}
    out = {k: str(m[k]) for k in ("ssh", "shell", "folder") if m.get(k)}
    if not out.get("ssh") and not out.get("shell"):
        raise MachineError(f"Machine {name} needs `ssh`, such as me@lab")
    if out.get("ssh", "").startswith("-") or re.search(r"\s", out.get("ssh", "")):
        raise MachineError(f"Machine {name}: `ssh` must be one address or SSH host name")
    return {"name": name, **out}


def save(cfg: Dict[str, Any]) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"use": cfg["use"], "machines": {n: {k: v for k, v in m.items() if k != "name"} for n, m in cfg["machines"].items()}}
    tmp = p.parent / f".{p.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        last_exc: Optional[OSError] = None
        for attempt in range(6):
            try:
                os.replace(tmp, p)
                return
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.005 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def get(name: str) -> Dict[str, str]:
    m = load()["machines"].get(name)
    if m is None:
        raise MachineError(f"There is no machine called {name}. See `env-machines`")
    return m


def selected() -> Optional[Dict[str, str]]:
    """The machine for heavy solvers, or None for this computer."""
    name = os.environ.get("VERIMENT_RUN_ON") or load()["use"]
    return None if name == HERE else get(name)


# --- Talking to it -----------------------------------------------------------


def _connect(m: Dict[str, str]) -> List[str]:
    """Starts bash there, reading a script and then data from the same stream. Bash reads no further than the script."""
    shell = m.get("shell") or "bash -s"
    if not m.get("ssh"):
        return shlex.split(shell)
    exe = shutil.which("ssh")
    if not exe:
        raise MachineError("This computer has no `ssh` program")
    # BatchMode: fail instead of waiting for a password nobody can type
    return [exe, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", m["ssh"], shell]


def _script(lines: str) -> bytes:
    return ("{\n" + lines.strip("\n") + "\nexit\n}\n").encode()


def _why(err: str) -> str:
    text = " ".join(err.replace("\x00", "").split())
    if "Host key verification failed" in text or "Permission denied" in text:
        return "SSH refused the connection. Connect once with `ssh` by hand, with a key instead of a password"
    return text[-300:] or "no reason given"


def _quick(m: Dict[str, str], lines: str, timeout: float) -> str:
    try:
        r = subprocess.run(_connect(m), input=_script(lines), capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MachineError(f"{m['name']} didn't answer") from None
    except OSError as exc:
        raise MachineError(f"Can't connect to {m['name']}: {exc}") from exc
    if r.returncode:
        raise MachineError(f"Can't use {m['name']}: {_why(r.stderr.decode('utf-8', 'replace'))}")
    return r.stdout.decode("utf-8", "replace")


_LAYERS = "docker image inspect -f '{{range .RootFS.Layers}}{{.}} {{end}}' %s 2>/dev/null"


def _first_int(raw: Any) -> int:
    m = re.search(r"\d+", str(raw or ""))
    return int(m.group(0)) if m else 0


def describe(m: Dict[str, str], image: str = IMAGE, max_age_s: float = 0) -> Dict[str, Any]:
    """Whether the machine can run jobs, and what it has. `solvers` identifies the image's contents."""
    key = json.dumps([m, image], sort_keys=True)
    now = time.time()
    if max_age_s > 0:
        with _seen_lock:
            hit = _seen.get(key)
        if hit is not None:
            ts = hit[0]
            if len(hit) == 3 and hit[1] is None:
                if now - ts < min(max_age_s, _NEG_CACHE_S):
                    raise MachineError(str(hit[2]))
            elif now - ts < max_age_s:
                return dict(hit[1])
    try:
        text = _quick(m, f"""
printf 'docker='; docker version -f '{{{{.Server.Version}}}}' 2>&1 | tr '\\n' ' '; echo
printf 'layers='; {_LAYERS % shlex.quote(image)} | tr -d '\\n'; echo
echo "native=$(grep -c '^solvers=here' /opt/veriment/machine 2>/dev/null)"
echo "airflow=$(sed -n 's/^foam=//p' /opt/veriment/machine 2>/dev/null)"
echo "cores=$(nproc 2>/dev/null)"
echo "memory_kb=$(sed -n 's/^MemTotal: *\\([0-9]*\\).*/\\1/p' /proc/meminfo 2>/dev/null)"
echo "gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1)"
""", 40)
    except MachineError as exc:
        with _seen_lock:
            _seen[key] = (time.time(), None, str(exc))
        raise
    got = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    docker = got.get("docker", "").strip()
    layers = got.get("layers", "").split()
    out = {
        "docker": docker if re.match(r"\d", docker) else "", "docker_error": "" if re.match(r"\d", docker) else docker[:200] or "Docker is not installed",
        "native": got.get("native", "").strip() == "1", "airflow": bool(got.get("airflow", "").strip()),
        "solvers": hashlib.sha256(" ".join(layers).encode()).hexdigest()[:12] if layers else "",
        "cores": _first_int(got.get("cores")), "memory_gb": round(_first_int(got.get("memory_kb")) / 1048576), "gpu": got.get("gpu", "").strip(),
    }
    with _seen_lock:
        _seen[key] = (time.time(), out)
    return dict(out)


def ready(m: Dict[str, str], image: str = IMAGE) -> tuple[bool, str]:
    """For `env-backends` and the solvers: can it run, and why not."""
    try:
        d = describe(m, image, max_age_s=60)
    except MachineError as exc:
        return False, str(exc)
    if d.get("native") and not (d["docker"] and d["solvers"]):
        return True, f"Solvers on {m['name']} ({d['cores']} cores, {d['memory_gb']} GB)" + ("" if d["airflow"] else ", without airflow. Add it with `env-machines setup " + m["name"] + "`")
    if not d["docker"]:
        return False, f"Docker doesn't work on {m['name']}: {d['docker_error']}. On Ubuntu, `env-machines setup {m['name']}` installs the solvers without it"
    if not d["solvers"]:
        return False, f"{m['name']} doesn't have {image}. Send it with `env-machines copy-image {m['name']}`"
    return True, f"{image} on {m['name']} ({d['cores']} cores, {d['memory_gb']} GB)"


# --- Running a job -----------------------------------------------------------

_JOB = """
d=$(mktemp -d {folder}/veriment-XXXXXX) || exit 97
clean() {{ docker run --rm -v "$d:/d" {image} rm -rf /d/w >/dev/null 2>&1 </dev/null; rm -rf "$d"; }}
trap clean EXIT
mkdir "$d/w"
tar -xzf - -C "$d/w" || exit 96
sleep 0.05; touch "$d/mark"
began=$SECONDS
timeout -k 10 {timeout} docker run --rm --name {name} {flags} -v "$d/w:/workspace" -w /workspace {image} bash -lc {command} >"$d/out" 2>"$d/err" </dev/null
rc=$?
late=0
if [ $((SECONDS - began)) -ge {timeout} ]; then late=1; docker rm -f {name} >/dev/null 2>&1; fi
echo "$rc $late" >"$d/rc"
docker run --rm -v "$d:/d" -w /d {image} bash -c {pack} </dev/null
"""
# The same on a machine that has the solvers itself. They expect their files at /workspace, so one job at a time gets that name
_NATIVE = """
d=$(mktemp -d {folder}/veriment-XXXXXX) || exit 97
trap 'rm -rf "$d"' EXIT
mkdir "$d/w"
tar -xzf - -C "$d/w" || exit 96
sleep 0.05; touch "$d/mark"
exec 9>/tmp/veriment_workspace.lock; flock 9 || exit 95
at=/workspace; [ "$(readlink /workspace)" = /opt/veriment/job ] && at=/opt/veriment/job
[ ! -e "$at" ] || [ -L "$at" ] || exit 94
ln -sfn "$d/w" "$at" || exit 94
foam=$(sed -n 's/^foam=//p' /opt/veriment/machine)
export PATH="/opt/veriment/venv/bin:${{foam:+$foam/bin:}}$PATH" {exports}; [ -z "$foam" ] || export WM_PROJECT_DIR="$foam"
cd "$d/w"
began=$SECONDS
timeout -k 10 {timeout} bash -c {command} >"$d/out" 2>"$d/err" </dev/null
rc=$?
late=0
[ $((SECONDS - began)) -ge {timeout} ] && late=1
echo "$rc $late" >"$d/rc"
cd "$d" && bash -c {pack} </dev/null
"""
# By change time, which a program can't set back. `rc` goes last, so an archive that was cut short lacks it.
_PACK = (
    "find w -mindepth 1 -print0 >all; "
    "{ find w -mindepth 1 \\( -type f -o -type l -o -type d \\) -newercm mark -print0; printf 'all\\0out\\0err\\0rc\\0'; } >new; "
    "tar -czhf - --ignore-failed-read --no-recursion --null -T new"
)


def _pack(folder: Path, out: Any) -> List[str]:
    sent = []
    with gzip.GzipFile(fileobj=out, mode="wb", compresslevel=1) as z, tarfile.open(fileobj=z, mode="w|") as t:
        for p in sorted(folder.rglob("*")):
            rel = p.relative_to(folder).as_posix()
            info = t.gettarinfo(str(p), rel)
            if info is None or not (info.isfile() or info.isdir()):
                continue
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755
            sent.append(rel)
            if info.isfile():
                with p.open("rb") as f:
                    t.addfile(info, f)
            else:
                t.addfile(info)
    return sent


def _unpack(archive: Path, folder: Path, sent: Sequence[str]) -> tuple[int, bool, str, str]:
    """Make `folder` what it is on the other machine. Nothing is written until the whole archive has been read."""
    meta: Dict[str, bytes] = {}
    files: List[tarfile.TarInfo] = []
    root_resolved = folder.resolve()
    try:
        with tarfile.open(archive, "r:gz") as t:
            for i in t:
                parts = PurePosixPath(i.name).parts
                if i.name in ("all", "out", "err", "rc"):
                    if not i.isfile():
                        raise MachineError(f"The answer has an invalid metadata entry: {i.name[:120]}")
                    fh = t.extractfile(i)
                    if fh is None:
                        raise MachineError(f"The answer metadata can't be read: {i.name[:120]}")
                    meta[i.name] = fh.read()
                elif len(parts) > 1 and parts[0] == "w" and ".." not in parts and not re.search(r'[\\:]', i.name) and (i.isfile() or i.isdir()) and not (i.islnk() or i.issym()):
                    cand = root_resolved.joinpath(*parts[1:]).resolve()
                    if not cand.is_relative_to(root_resolved):
                        raise MachineError(f"The answer has a file that can't be stored here: {i.name[:120]}")
                    if i.isfile():
                        fh = t.extractfile(i)
                        if fh is None:
                            raise MachineError(f"The answer has an unreadable file: {i.name[:120]}")
                        shutil.copyfileobj(fh, _Nowhere())
                    files.append(i)
                else:
                    raise MachineError(f"The answer has a file that can't be stored here: {i.name[:120]}")
            if not all(k in meta for k in ("rc", "all", "out", "err")):
                raise MachineError("The answer was cut short")
            rc_tok, late = meta["rc"].split()
            rc_val = int(rc_tok)
            there = {x[2:] for x in meta["all"].decode("utf-8", "surrogateescape").split("\0") if x}
            for rel in sorted(sent, reverse=True):  # what the job deleted must not be read as its result
                if rel not in there:
                    p = folder / rel
                    shutil.rmtree(p) if p.is_dir() else p.unlink(missing_ok=True)
            for i in files:
                p = root_resolved.joinpath(*PurePosixPath(i.name).parts[1:]).resolve()
                if not p.is_relative_to(root_resolved):
                    raise MachineError(f"The answer has a file that can't be stored here: {i.name[:120]}")
                if i.isdir():
                    p.mkdir(parents=True, exist_ok=True)
                    continue
                p.parent.mkdir(parents=True, exist_ok=True)
                fh = t.extractfile(i)
                if fh is None:
                    raise MachineError(f"The answer has an unreadable file: {i.name[:120]}")
                with p.open("wb") as f:
                    shutil.copyfileobj(fh, f)
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        raise MachineError(f"The answer can't be read: {exc}") from exc
    return rc_val, late == b"1", meta["out"].decode("utf-8", "replace"), meta["err"].decode("utf-8", "replace")


class _Nowhere(io.RawIOBase):
    def write(self, b: Any) -> int:  # type: ignore[override]
        return len(b)


def run(m: Dict[str, str], command: str, mount_dir: str | Path, *, image: str = IMAGE, gpus: bool = False, timeout: int = 900,
        container_name: Optional[str] = None, env_vars: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess[str]:
    """`backends.run_in_docker` on another machine. The result also has `ran_on`."""
    ok, why = ready(m, image)
    if not ok:
        raise MachineError(why)
    folder = Path(mount_dir).resolve()
    name = f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', container_name or 'veriment').strip('._-') or 'veriment'}_{os.urandom(4).hex()}"  # others may use it too
    d = describe(m, image, max_age_s=60)
    native = bool(d.get("native")) and not (d["docker"] and d["solvers"])
    flags = " ".join(["--gpus all"] * gpus + [f"-e {shlex.quote(f'{k}={v}')}" for k, v in (env_vars or {}).items()])
    script = _script((_NATIVE if native else _JOB).format(
        exports=" ".join(shlex.quote(f"{k}={v}") for k, v in (env_vars or {}).items()),
        folder=shlex.quote(m["folder"]) if m.get("folder") else '"$HOME"', image=shlex.quote(image), timeout=int(timeout), name=name, flags=flags,
        command=shlex.quote(command), pack=shlex.quote(_PACK),
    ))
    with tempfile.TemporaryDirectory(prefix="veriment_job_") as td:
        back, errs = Path(td) / "back.tgz", Path(td) / "err.txt"
        with back.open("wb") as o, errs.open("wb") as e:
            p = subprocess.Popen(_connect(m), stdin=subprocess.PIPE, stdout=o, stderr=e)
            try:
                sent: List[str] = []
                try:
                    p.stdin.write(script)  # type: ignore[union-attr]
                    sent = _pack(folder, p.stdin)
                    p.stdin.close()  # type: ignore[union-attr]
                except OSError:
                    pass  # it stopped reading; its own message says why
                code = p.wait(timeout + SEND_S)
            except BaseException as exc:
                p.kill()
                p.wait()
                try:
                    _quick(m, f"docker rm -f {name} >/dev/null 2>&1; true", 30)
                except MachineError:
                    pass  # `timeout` ends it there
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise subprocess.TimeoutExpired(command, timeout) from None
                raise
        if code:
            text = errs.read_text(encoding="utf-8", errors="replace")
            known = {97: "it can't create a job folder", 95: "another job is in the way", 94: "/workspace can't be used there. Run `env-machines setup` again", 96: "the files didn't arrive in one piece"}.get(code)
            raise MachineError(f"The job on {m['name']} failed: {known or _why(text)}")
        rc, late, out, err = _unpack(back, folder, sent)
    if late:
        raise subprocess.TimeoutExpired(command, timeout, output=out, stderr=err)
    done: subprocess.CompletedProcess[str] = subprocess.CompletedProcess(command, rc, out, err)
    done.ran_on = m["name"]  # type: ignore[attr-defined]
    return done


# --- Command line ------------------------------------------------------------


def setup(m: Dict[str, str], airflow: bool = True, say: Any = print) -> None:
    """Put Veriment's solvers on an Ubuntu 24.04 machine. Sends this computer's own copy, so both run the same version."""
    root = Path(__file__).resolve().parent.parent
    if not (root / "scripts" / "setup_cloud.sh").is_file():
        raise MachineError("Run this from a copy of the Veriment repository")
    names = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=False).stdout.decode().split("\0")
    skip = ("docs/", "tests/", "examples/")
    names = [n for n in names if n and not n.startswith(skip) and (root / n).is_file()]
    if not names:
        raise MachineError("Run this from a Git clone of Veriment")
    script = _script(f"""
[ "$(id -u)" = 0 ] || sudo -n true 2>/dev/null || {{ echo "it needs a user who can run sudo without a password" >&2; exit 93; }}
mkdir -p "$HOME/VeriMent" && tar -xzf - -C "$HOME/VeriMent" || exit 96
bash "$HOME/VeriMent/scripts/setup_cloud.sh" {"--cfd" if airflow else ""} 2>&1 </dev/null
""")
    p = subprocess.Popen(_connect(m), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        p.stdin.write(script)  # type: ignore[union-attr]
        with gzip.GzipFile(fileobj=p.stdin, mode="wb", compresslevel=3) as z, tarfile.open(fileobj=z, mode="w|") as t:
            for n in names:
                t.add(root / n, n, recursive=False)
        p.stdin.close()  # type: ignore[union-attr]
    except OSError:
        pass  # it stopped reading; its own message says why
    for ln in p.stdout:  # type: ignore[union-attr]
        say(ln.decode("utf-8", "replace").rstrip())
    err = p.stderr.read().decode("utf-8", "replace")  # type: ignore[union-attr]
    with _seen_lock:
        _seen.clear()
    if p.wait():
        raise MachineError(f"Setting up {m['name']} didn't finish: {_why(err)}" if err.strip() else f"Setting up {m['name']} didn't finish. The lines above say what is missing")


def _local_docker() -> List[str]:
    from env_core import backends

    exe = shutil.which("docker")
    if exe and backends._run_quick([exe, "version", "--format", "{{.Server.Version}}"])[0] == 0:
        return [exe]
    distro = backends._detect_wsl_distro()
    if not distro:
        raise MachineError("Docker doesn't run on this computer")
    return ["wsl", "-d", distro, "--", "docker"]


def _local_solvers(image: str = IMAGE) -> str:
    try:
        r = subprocess.run([*_local_docker(), "image", "inspect", image], capture_output=True, timeout=30, check=False)
        layers = json.loads(r.stdout)[0]["RootFS"]["Layers"]
    except (MachineError, OSError, ValueError, LookupError, TypeError, subprocess.TimeoutExpired):
        return ""
    return hashlib.sha256(" ".join(layers).encode()).hexdigest()[:12]


def copy_image(m: Dict[str, str], image: str = IMAGE) -> None:
    """Send this computer's solver image, so both run exactly the same programs."""
    with tempfile.TemporaryFile() as save_err_f:
        save_p = subprocess.Popen([*_local_docker(), "save", image], stdout=subprocess.PIPE, stderr=save_err_f)
        load_p = subprocess.Popen(_connect(m), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            try:
                load_p.stdin.write(_script("gzip -d | docker load"))  # type: ignore[union-attr]
                with gzip.GzipFile(fileobj=load_p.stdin, mode="wb", compresslevel=1) as z:  # type: ignore[arg-type]
                    shutil.copyfileobj(save_p.stdout, z, 1 << 20)  # type: ignore[arg-type]
            except OSError:
                save_p.kill()
            finally:
                try:
                    if load_p.stdin is not None:
                        load_p.stdin.close()
                except OSError:
                    pass
                try:
                    if save_p.stdout is not None:
                        save_p.stdout.close()
                except OSError:
                    pass
            err = load_p.stderr.read().decode("utf-8", "replace")  # type: ignore[union-attr]
            load_rc = load_p.wait()
            save_rc = save_p.wait()
        except BaseException:
            save_p.kill()
            load_p.kill()
            save_p.wait()
            load_p.wait()
            raise
        save_err_f.seek(0)
        save_err = save_err_f.read().decode("utf-8", "replace")
    if load_rc or save_rc:
        combined = "\n".join(x for x in (save_err.strip(), err.strip()) if x)
        raise MachineError(f"Sending the image to {m['name']} failed: {_why(combined)}")
    with _seen_lock:
        _seen.clear()


COMPARED = ("n_nodes", "n_elements", "u_max_mm", "vm_max_MPa", "vm_p99_MPa", "first_mode_hz")


def compare(m: Dict[str, str], tolerance: float = 1e-4) -> Dict[str, Any]:
    """The same FEA, a loaded aluminium beam, here and there."""
    import trimesh

    from solvers.calculix_fea import run_calculix_fea

    beam = trimesh.creation.box(extents=[200.0, 20.0, 10.0])
    beam.apply_translation([100.0, 0.0, 0.0])
    out: Dict[str, Any] = {}
    kept, hub = os.environ.get("VERIMENT_RUN_ON"), os.environ.get("VERIMENT_LIVE_DISABLE")
    os.environ["VERIMENT_LIVE_DISABLE"] = "1"
    try:
        for where in (HERE, m["name"]):
            os.environ["VERIMENT_RUN_ON"] = where
            with tempfile.TemporaryDirectory(prefix="veriment_cmp_") as td:
                r = run_calculix_fea(
                    beam, Path(td), name="Beam", material="aluminum_6061_t6", mesh_size_mm=5.0,
                    fixed_regions=[{"kind": "plane", "axis": "x", "side": "min", "tol_mm": 0.5}],
                    load_regions=[{"kind": "plane", "axis": "x", "side": "max", "tol_mm": 0.5, "force_N": [0.0, 0.0, -100.0]}],
                )
            out[where] = {**{k: r.get(k) for k in COMPARED}, "seconds": r["elapsed_s"], "ran_on": r.get("ran_on", "")}
    finally:
        for k, v in (("VERIMENT_RUN_ON", kept), ("VERIMENT_LIVE_DISABLE", hub)):
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    a, b = out[HERE], out[m["name"]]
    out["same"] = b["ran_on"] == m["name"] and all(
        isinstance(a[k], (int, float)) and isinstance(b[k], (int, float)) and abs(a[k] - b[k]) <= tolerance * max(abs(a[k]), 1e-12) for k in COMPARED
    )
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-machines", description="Computers that can run heavy solvers for this one, over SSH.")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list", help="Show each machine and whether it can run jobs (default)")
    a = sub.add_parser("add", help="Add or change a machine")
    a.add_argument("name")
    a.add_argument("--ssh", help="Address or SSH host name, such as me@lab")
    a.add_argument("--shell", help='How to start bash there, if not "bash -s". For Windows: "wsl -d Ubuntu-24.04 -- bash -s"')
    a.add_argument("--folder", help="Where job folders go, instead of the home folder")
    for n, h in (("remove", "Forget a machine"), ("use", "Run heavy solvers on this machine from now on. `here` for this computer"),
                 ("copy-image", "Send this computer's solver image to it"), ("compare", "Run the same FEA here and there and compare the answers")):
        sub.add_parser(n, help=h).add_argument("name")
    s = sub.add_parser("setup", help="Install the solvers on an Ubuntu 24.04 machine, about three minutes")
    s.add_argument("name")
    s.add_argument("--no-airflow", action="store_true", help="Leave out OpenFOAM")
    o = ap.parse_args(argv)
    try:
        cfg = load()
        if o.cmd == "add":
            cfg["machines"][o.name] = _clean(o.name, vars(o))
            save(cfg)
            ok, why = ready(cfg["machines"][o.name])
            print(f"Added {o.name}. {'Ready: ' if ok else 'Not ready: '}{why}")
        elif o.cmd == "remove":
            get(o.name)
            del cfg["machines"][o.name]
            save({**cfg, "use": HERE if cfg["use"] == o.name else cfg["use"]})
            print(f"Removed {o.name}")
        elif o.cmd == "use":
            if o.name != HERE:
                get(o.name)
            save({**cfg, "use": o.name})
            print("Heavy solvers run on " + ("this computer" if o.name == HERE else o.name))
        elif o.cmd == "setup":
            setup(get(o.name), airflow=not o.no_airflow, say=lambda t: print(t, flush=True))
            print(f"{o.name} is ready. Send heavy runs there with: env-machines use {o.name}")
        elif o.cmd == "copy-image":
            copy_image(get(o.name))
            print(f"{o.name} now has {IMAGE}")
        elif o.cmd == "compare":
            r = compare(get(o.name))
            print(f"{'':14}{HERE:>14}{o.name:>14}")
            for k in (*COMPARED, "seconds"):
                print(f"{k:14}{r[HERE][k]:>14}{r[o.name][k]:>14}")
            print("Same answer" if r["same"] else "DIFFERENT ANSWERS. Send the same image with `env-machines copy-image`")
            return 0 if r["same"] else 1
        else:
            if not cfg["machines"]:
                print("No other machines. Heavy solvers run on this computer. Add one with `env-machines add NAME --ssh USER@HOST`")
                return 0
            mine = _local_solvers()
            ms = list(cfg["machines"].values())
            with ThreadPoolExecutor(8) as ex:
                for m, (ok, why) in zip(ms, ex.map(ready, ms)):
                    theirs = describe(m, max_age_s=60)["solvers"] if ok else ""
                    note = "" if not ok or not mine else ", same solvers as here" if mine == theirs else ", solvers built separately, so answers may differ"
                    print(f"{'*' if cfg['use'] == m['name'] else ' '} {m['name']:16}{'ready    ' if ok else 'NOT READY'} {why}{note}")
            print(f"Heavy solvers run on {'this computer' if cfg['use'] == HERE else cfg['use']}")
    except (MachineError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
