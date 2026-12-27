"""Project-Level Git Bootstrap & Hardware Source-Tracking Hygiene (`env_core.project_git`).

Ensures every hardware project repository tracks source CAD (`*.sc`), KiCad schematics/PCBs,
firmware, sim scripts, `system.yaml`, `requirements.lock.json`, and `PROJECT_STATE.md` while
excluding transient CAD locks/history, STL/FEA/CFD caches, SITL EEPROM/logs, and `.venv/`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

ENV_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ENV_ROOT / "templates"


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
        "has_git": (root / ".git").exists(),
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

    if init_if_missing and not (root / ".git").exists():
        git_exe = shutil.which("git")
        if git_exe:
            proc = subprocess.run(
                [git_exe, "init", "-b", "main"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0 and (root / ".git").exists():
                result["git_initialized"] = True
                result["has_git"] = True

    return result


def check_project_git_hygiene(project_root: Path) -> Dict[str, Any]:
    """Read-only check verifying whether a hardware project is Git-tracked with proper ignore/EOL rules."""
    root = Path(project_root).resolve()
    has_git = (root / ".git").exists()
    has_gi = (root / ".gitignore").exists()
    has_ga = (root / ".gitattributes").exists()
    has_remote = False
    if has_git and shutil.which("git"):
        try:
            proc = subprocess.run(
                ["git", "remote"],
                cwd=str(root),
                capture_output=True,
                text=True,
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
        txt = txt.replace('name: "My Hardware Project"', f'name: "{name}"')
        txt = txt.replace("domain: general", f"domain: {domain}")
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

    git_info = ensure_project_git(root, init_if_missing=init_git)
    return {
        "project_root": str(root),
        "manifest_path": str(manifest),
        "project_state_path": str(ps_dst),
        "git": git_info,
    }
