"""Synchronize canonical VeriMent agent skills from `plugin/skills/` to `.claude/skills/` (and optional Antigravity plugin).

Usage:
    python scripts/sync_skills.py                  # Mirror plugin/skills -> .claude/skills
    python scripts/sync_skills.py --check          # Exit non-zero if any skill drifted
    python scripts/sync_skills.py --install-plugin # Also mirror plugin/ -> ~/.gemini/config/plugins/veriment
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "plugin"
CANONICAL_SKILLS = PLUGIN_DIR / "skills"
CLAUDE_SKILLS = REPO_ROOT / ".claude" / "skills"


def _skill_files(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    out: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def check_sync() -> list[str]:
    src = _skill_files(CANONICAL_SKILLS)
    dst = _skill_files(CLAUDE_SKILLS)
    diffs: list[str] = []
    for rel in sorted(set(src) | set(dst)):
        if rel not in src:
            diffs.append(f"EXTRA in .claude/skills: {rel}")
        elif rel not in dst:
            diffs.append(f"MISSING in .claude/skills: {rel}")
        elif src[rel] != dst[rel]:
            diffs.append(f"DRIFTED: {rel}")
    return diffs


def _mirror_dir(src: Path, dst: Path) -> None:
    """Mirror `src` into `dst` in-place (safe on Windows when directory handles are watched)."""
    dst.mkdir(parents=True, exist_ok=True)
    expected_files: set[Path] = set()
    for p in sorted(src.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(src)
        target = dst / rel
        if p.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
            expected_files.add(rel)

    for p in sorted(dst.rglob("*"), reverse=True):
        rel = p.relative_to(dst)
        if p.is_file() and rel not in expected_files:
            p.unlink(missing_ok=True)
        elif p.is_dir() and not any(p.iterdir()):
            try:
                p.rmdir()
            except OSError:
                pass


def sync_skills(install_plugin: bool = False) -> int:
    if not CANONICAL_SKILLS.exists():
        print(f"ERROR: canonical skills dir not found: {CANONICAL_SKILLS}", file=sys.stderr)
        return 1
    _mirror_dir(CANONICAL_SKILLS, CLAUDE_SKILLS)
    count = sum(1 for p in CANONICAL_SKILLS.iterdir() if p.is_dir())
    print(f"Synced {count} skills: plugin/skills -> .claude/skills")

    if install_plugin:
        dst = Path.home() / ".gemini" / "config" / "plugins" / "veriment"
        _mirror_dir(PLUGIN_DIR, dst)
        mcp_cfg_p = dst / "mcp_config.json"
        if mcp_cfg_p.exists():
            import json
            try:
                cfg = json.loads(mcp_cfg_p.read_text(encoding="utf-8"))
                srv = (cfg.get("mcpServers") or {}).get("review")
                if isinstance(srv, dict):
                    srv["command"] = str(Path(sys.executable))
                    srv["args"] = ["-m", "env_core.review_mcp_server", "--data-dir", "${PLUGIN_DATA}"]
                    mcp_cfg_p.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            except Exception as exc:
                print(f"WARN: failed to patch installed mcp_config.json: {exc}", file=sys.stderr)
        print(f"Installed Antigravity plugin -> {dst}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Keep plugin/skills and .claude/skills synchronized.")
    ap.add_argument("--check", action="store_true", help="Check parity without modifying files.")
    ap.add_argument("--install-plugin", action="store_true", help="Also sync plugin/ to ~/.gemini/config/plugins/veriment.")
    args = ap.parse_args(argv)

    if args.check:
        diffs = check_sync()
        if diffs:
            print("Skill parity check FAILED:")
            for d in diffs:
                print(f"  - {d}")
            return 1
        print("Skill parity check PASSED (plugin/skills == .claude/skills).")
        return 0
    return sync_skills(install_plugin=args.install_plugin)


if __name__ == "__main__":
    raise SystemExit(main())
