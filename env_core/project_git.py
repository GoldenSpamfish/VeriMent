"""Project-Level Git Bootstrap & Hardware Source-Tracking Hygiene (`env_core.project_git`).

Ensures every hardware project repository tracks source CAD (`*.sc`), KiCad schematics/PCBs,
firmware, sim scripts, `system.yaml`, `requirements.lock.json`, and `PROJECT_STATE.md` while
excluding transient CAD locks/history, STL/FEA/CFD caches, SITL EEPROM/logs, and `.venv/`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

ENV_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ENV_ROOT / "templates"
BIG = 95 * 1024**2
PENDING = "veriment-first-version"  # in .git while the first version is being saved


def _git(at: Path, *args: str, timeout: int = 60) -> Optional[str]:
    """What Git answered, or None if it couldn't."""
    try:
        r = subprocess.run(["git", "-C", str(at), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repo_of(project_root: Path) -> Optional[Path]:
    """The repository a project is in, its own or one around it. One that ignores the project doesn't count."""
    root = Path(project_root).resolve()
    top = _git(root, "rev-parse", "--show-toplevel")
    if not top or (Path(top).resolve() != root and _git(root, "check-ignore", "-q", str(root)) is not None):
        return None
    return Path(top).resolve()


def home_of(project_root: Path) -> Path:
    """Where a new repository belongs. Projects that share an `interfaces.yaml` one folder up are versioned together."""
    root = Path(project_root).resolve()
    return root.parent if (root.parent / "interfaces.yaml").is_file() else root


def _escape_gitignore_path(rel: str) -> str:
    escaped = re.sub(r"([\\*?\[]|])", r"\\\1", rel)
    if escaped.startswith(("#", "!")):
        escaped = "\\" + escaped
    return f"/{escaped}"


def first_version(at: Path) -> List[str]:
    """Save everything as it is now. A large project can take a minute, so PENDING stays until this is done."""
    notes = []
    big: List[str] = []
    for f in (_git(at, "ls-files", "-o", "--exclude-standard", "-z") or "").split("\0"):
        if not f or f.lower().endswith(".sc"):
            continue
        fp = at / f
        try:
            if fp.is_file() and fp.stat().st_size > BIG:
                big.append(f)
        except OSError:
            continue
    if big:
        with open(at / ".gitignore", "a", encoding="utf-8") as g:
            g.write("\n# Too big for GitHub\n" + "".join(f"{_escape_gitignore_path(f)}\n" for f in big))
        notes.append(f"Left out because GitHub takes no file over 100 MB: {', '.join(big[:5])}")
    who = [] if _git(at, "config", "user.email") else ["-c", "user.name=Veriment", "-c", "user.email=veriment@localhost"]
    if _git(at, "add", "-A", timeout=900) is None or _git(at, *who, "commit", "-q", "-m", "Start the project", timeout=900) is None:
        notes.append("Git is set up, but the first version couldn't be saved. Run git commit in the project to see why")
    (at / ".git" / PENDING).unlink(missing_ok=True)
    return notes


def _in_background(at: Path) -> None:
    """Finish the first version in a process of its own: an agent's hook is stopped after ten seconds."""
    kw: Dict[str, Any] = {"creationflags": 0x00000200 | 0x08000000} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen([sys.executable, "-m", "env_core.project_git", str(at)], cwd=str(ENV_ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, **kw)


def _resume(at: Path, later: bool) -> List[str]:
    """Pick up a first version that was cut off, once it's clear nobody is still working on it."""
    mark = at / ".git" / PENDING
    try:
        if time.time() - mark.stat().st_mtime < 1900:  # add and commit get 900 s each
            return []
        mark.touch()
    except OSError:
        return []
    if _git(at, "rev-parse", "--verify", "-q", "HEAD"):  # somebody saved one since
        mark.unlink(missing_ok=True)
        return []
    (at / ".git" / "index.lock").unlink(missing_ok=True)
    if later:
        _in_background(at)
        return []
    return first_version(at)


def start(project_root: Path, *, commit: bool = True, later: bool = False) -> Dict[str, Any]:
    """Put a project in Git the first time Veriment sees it: repository, ignore rules, small CAD files, and a first version.

    Safe to call every time. `later` saves the first version in the background. Does nothing when the project is in a repository already. Never pushes anything. To keep a
    project out of Git, write `git: false` under `project:` in its system.yaml (`env-init --no-git` does).
    """
    root = Path(project_root).resolve()
    out: Dict[str, Any] = {"started": False, "repo": "", "notes": []}
    if os.environ.get("VERIMENT_NO_GIT") or not (root / "system.yaml").is_file() or not shutil.which("git"):
        return out
    try:
        p = (yaml.safe_load((root / "system.yaml").read_text(encoding="utf-8")) or {}).get("project")
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
        return out
    if isinstance(p, dict) and p.get("git") is False:
        return out
    have = repo_of(root)
    if have:
        return {**out, "repo": str(have), "notes": _resume(have, later)}
    at = home_of(root)
    if at in (Path.home().resolve(), Path(at.anchor)):
        out["notes"].append("This folder is too wide to version. Give the project a folder of its own")
        return out
    done = ensure_project_git(at)
    if not done["git_initialized"]:
        return out
    from env_core import cad_repo

    out.update(started=True, repo=str(at))
    try:
        out["notes"] += [n for n in cad_repo.setup(at)["notes"] if "Commit this" not in n]  # before the first version, or the drawn shapes stay in the history
    except (cad_repo.CadError, OSError, subprocess.SubprocessError) as exc:
        out["notes"].append(str(exc))
    if commit:
        (at / ".git" / PENDING).write_text("", encoding="utf-8")
        if later:
            _in_background(at)
        else:
            out["notes"] += first_version(at)
    return out


def started_text(r: Dict[str, Any]) -> str:
    """One line for a person, or nothing."""
    return " ".join([f"This project is now in Git ({r['repo']}). Nothing was sent anywhere."] * bool(r["started"]) + [f"{n}." for n in r["notes"]])


def ensure_project_git(
    project_root: Path,
    *,
    init_if_missing: bool = True,
) -> Dict[str, Any]:
    """Ensure a project directory has standard hardware `.gitignore`, `.gitattributes`, and `.git/`."""
    root = Path(project_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    result: Dict[str, Any] = {
        "project_root": str(root),
        "git_initialized": False,
        "gitignore_created": False,
        "gitattributes_created": False,
        "has_git": repo_of(root) is not None,
    }

    gi_dst = root / ".gitignore"
    gi_src = TEMPLATES_DIR / "project.gitignore"
    if not gi_dst.exists() and gi_src.exists():
        shutil.copy2(gi_src, gi_dst)
        result["gitignore_created"] = True

    ga_dst = root / ".gitattributes"
    ga_src = TEMPLATES_DIR / "project.gitattributes"
    if not ga_dst.exists() and ga_src.exists():
        shutil.copy2(ga_src, ga_dst)
        result["gitattributes_created"] = True

    if init_if_missing and not result["has_git"]:
        git_exe = shutil.which("git")
        if git_exe:
            proc = subprocess.run(
                [git_exe, "init", "-b", "main"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode != 0:
                proc = subprocess.run(
                    [git_exe, "init"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if proc.returncode == 0:
                    subprocess.run(
                        [git_exe, "symbolic-ref", "HEAD", "refs/heads/main"],
                        cwd=str(root),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
            if proc.returncode == 0 and (root / ".git").exists():
                result["git_initialized"] = True
                result["has_git"] = True

    return result


def check_project_git_hygiene(project_root: Path) -> Dict[str, Any]:
    """Read-only check verifying whether a hardware project is Git-tracked with proper ignore/EOL rules."""
    root = Path(project_root).resolve()
    top = repo_of(root)
    has_git = top is not None
    has_gi = any((p / ".gitignore").exists() for p in {root, top or root})
    has_ga = any((p / ".gitattributes").exists() for p in {root, top or root})
    has_remote = False
    if has_git and shutil.which("git"):
        try:
            proc = subprocess.run(
                ["git", "remote"],
                cwd=str(root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            has_remote = bool(proc.stdout.strip())
        except Exception:
            pass
    return {
        "has_git": has_git,
        "has_gitignore": has_gi,
        "has_gitattributes": has_ga,
        "has_remote": has_remote,
    }


def bootstrap_new_project(
    project_dir: Path,
    *,
    name: str,
    domain: str = "general",
    init_git: bool = True,
) -> Dict[str, Any]:
    """Create a clean composable project skeleton (`system.yaml`, `PROJECT_STATE.md`, Git + ignore templates)."""
    root = Path(project_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    pid = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_") or "hardware_project"

    manifest = root / "system.yaml"
    if not manifest.exists():
        starter = ENV_ROOT / "examples" / "general_starter.yaml"
        txt = starter.read_text(encoding="utf-8")
        txt = txt.replace("id: my_hardware_project", f"id: {pid}")
        txt = txt.replace('name: "My Hardware Project"', f"name: {json.dumps(name)}")
        txt = txt.replace("domain: general", f"domain: {json.dumps(domain)}")
        try:
            from env_core.user_profile import load_profile

            prof = load_profile()
            if prof.get("onboarding_completed"):
                sw = prof.get("software") or {}
                conv = prof.get("conventions") or {}
                cad_pref = sw.get("cad_primary") or "solidcraft"
                units_pref = conv.get("units") or "metric"
                txt += (
                    f"\n# Seeded from personal Veriment profile (editable per project):\n"
                    f"# Preferred units: {units_pref} | Preferred CAD: {cad_pref}\n"
                )
        except Exception:
            pass
        manifest.write_text(txt, encoding="utf-8")

    ps_dst = root / "PROJECT_STATE.md"
    ps_src = TEMPLATES_DIR / "PROJECT_STATE.md"
    if not ps_dst.exists() and ps_src.exists():
        ps_txt = ps_src.read_text(encoding="utf-8").replace("<Project Name>", name)
        ps_dst.write_text(ps_txt, encoding="utf-8")

    for d, note in (("requirements", "Data sheets, notes and the open questions. See `env-folders guide`."), ("blockouts", "Rough options, one file each. Start one with `env-blockout new`.")):
        if not (root / d).exists():
            (root / d).mkdir()
            (root / d / "README.md").write_text(note + "\n", encoding="utf-8")

    if not init_git:
        txt = manifest.read_text(encoding="utf-8")
        if not re.search(r"^  git\s*:", txt, re.M):  # remembered, or the next command would start it
            manifest.write_text(re.sub(r"^project:[^\n]*\n", lambda m: m[0] + "  git: false\n", txt, count=1, flags=re.M), encoding="utf-8")
    started = start(root) if init_git else {}
    git_info = {**ensure_project_git(root, init_if_missing=False), "git_initialized": bool(started.get("started")), "notes": started.get("notes", [])}
    return {
        "project_root": str(root),
        "manifest_path": str(manifest),
        "project_state_path": str(ps_dst),
        "git": git_info,
    }


if __name__ == "__main__":  # the background half of start()
    first_version(Path(sys.argv[1]))
