#!/usr/bin/env python3
"""Build a self-contained static GitHub Pages bundle for Veriment (`_site/`).

Produces:
- `index.html` (the home page, `docs/site/index.html`) and `demo/` (the real workbench with a real project, `docs/site/demo`)
- `tour.html` (static-mode copy of `env_core/setup_ui.html` with relative `./` URLs)
- `theme.css` (`env_core/ui_theme.css`)
- `state.json` (sanitized default setup state with zero local workstation paths or personal data)
- `docs_assets/...` (only image/brand assets referenced by `state.json` and `index.html`)
- `.nojekyll` (prevents GitHub Pages Jekyll filtering)

Usage:
    python scripts/build_site.py --out _site

Refresh the demo after the workbench changes: `env-snapshot PROJECT --out docs/site/demo --lite --versions 5`
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Any, Dict, Iterator, Set

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from env_core.user_profile import (  # noqa: E402
    ENV_ROOT,
    GITHUB_REPO_URL,
    build_setup_state,
    render_agent_brief,
)

SITE_DIR = REPO_ROOT / "docs" / "site"
ASSET_REF_RE = re.compile(r"(?:\.|)/(?:docs_assets)/([A-Za-z0-9_./-]+)")


@contextmanager
def _isolated_veriment_home() -> Iterator[Path]:
    """Temporarily point VERIMENT_HOME at an empty directory for clean defaults."""
    had_prev = "VERIMENT_HOME" in os.environ
    prev_val = os.environ.get("VERIMENT_HOME")
    with tempfile.TemporaryDirectory(prefix="veriment_site_home_") as tmp:
        tmp_path = Path(tmp)
        os.environ["VERIMENT_HOME"] = str(tmp_path)
        try:
            yield tmp_path
        finally:
            if had_prev and prev_val is not None:
                os.environ["VERIMENT_HOME"] = prev_val
            else:
                os.environ.pop("VERIMENT_HOME", None)


def _collect_asset_relpaths(*texts: str) -> Set[str]:
    rels: Set[str] = set()
    for txt in texts:
        for match in ASSET_REF_RE.finditer(txt):
            rel = match.group(1).lstrip("/")
            if rel and ".." not in rel:
                rels.add(rel)
    return rels


def _rewrite_asset_urls(obj: Any) -> Any:
    """Recursively rewrite root-absolute `/docs_assets/...` URLs to `./docs_assets/...`."""
    if isinstance(obj, dict):
        return {k: _rewrite_asset_urls(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_rewrite_asset_urls(v) for v in obj]
    if isinstance(obj, str) and obj.startswith("/docs_assets/"):
        return "." + obj
    return obj


def _assert_clean_bundle(
    out_dir: Path,
    state_text: str,
    tour_html_text: str,
    home_dir: Path,
    index_html_text: str | None = None,
) -> None:
    """Verify relative URLs, asset completeness, and zero workstation path leakage."""
    targets = [("state.json", state_text), ("tour.html", tour_html_text)]
    if index_html_text is not None:
        targets.append(("index.html", index_html_text))

    for label, text in targets:
        if '"/docs_assets/' in text or "'/docs_assets/" in text:
            raise ValueError(f"Root-absolute /docs_assets/ URL remained in static {label}")
        if 'href="/theme.css"' in text or "href='/theme.css'" in text:
            raise ValueError(f"Root-absolute /theme.css URL remained in static {label}")

    home_name = home_dir.name
    leak_needles = [
        "C:\\Users\\",
        "C:/Users/",
        "C:\\Engineering\\",
        "C:/Engineering/",
        "ShopInventory",
        str(home_dir),
    ]
    if home_name and home_name not in ("runner", "root"):
        leak_needles.extend([f"/{home_name}/", f"\\{home_name}\\"])

    for label, text in targets:
        for needle in leak_needles:
            if needle and needle in text:
                raise ValueError(f"Workstation path leak ({needle!r}) found in static {label}")


def _assert_demo(out_dir: Path) -> None:
    """Every file the demo asks for is there, and no folder name of the computer it was made on."""
    demo = out_dir / "demo"
    page = (demo / "index.html").read_text(encoding="utf-8")
    found = re.search(r"const FILES=(\{.*?\});", page)
    if not found:
        raise ValueError("docs/site/demo is not a workbench copy. Make it with env-snapshot")
    lost = [f for f in [*json.loads(found.group(1)).values(), *re.findall(r"'(assets/[a-z0-9_.]+\.js)'", page)] if not (demo / f).is_file()]
    if lost:
        raise FileNotFoundError(f"The demo is missing {lost[:3]}")
    leak = re.compile(r"/home/|/Users/|[A-Za-z]:\\\\?Users|[A-Za-z]:/Users")
    for f in demo.rglob("*"):
        if f.suffix in (".json", ".html") and leak.search(f.read_text(encoding="utf-8")):
            raise ValueError(f"Workstation path leak in the demo: {f.name}")


def build_static_site(out_dir: Path) -> Dict[str, Any]:
    """Build the static GitHub Pages bundle in `out_dir` and verify every reference."""
    out_dir = Path(out_dir).resolve()
    ui_html_path = ENV_ROOT / "env_core" / "setup_ui.html"
    theme_css_path = ENV_ROOT / "env_core" / "ui_theme.css"
    docs_assets_dir = ENV_ROOT / "docs" / "assets"

    with _isolated_veriment_home():
        state = build_setup_state(backends_cache={})
        state["static_mode"] = True
        state["veriment_repo"] = GITHUB_REPO_URL
        state["home_dir"] = "~/.veriment"
        state["workspace_dir"] = "~/.veriment/workspace"
        state["workspace_initialized"] = False
        state["workspace_has_git"] = False
        state["installed_personal_stacks"] = []
        state["active_inventory_dir"] = ""
        state["backends"] = {}
        state["agent_brief_preview"] = render_agent_brief(state["profile"], include_inventory=False)

    docs_assets_root = docs_assets_dir.resolve()
    logo_src = docs_assets_dir / "veriment_logo.svg"
    site_logo_dst = SITE_DIR / "img" / "veriment_logo.svg"
    if logo_src.is_file():
        site_logo_dst.parent.mkdir(parents=True, exist_ok=True)
        if not site_logo_dst.is_file() or site_logo_dst.read_bytes() != logo_src.read_bytes():
            shutil.copy2(logo_src, site_logo_dst)

    raw_html = ui_html_path.read_text(encoding="utf-8")
    raw_state_json = json.dumps(state, ensure_ascii=False)
    home = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    referenced_assets = sorted(_collect_asset_relpaths(raw_state_json, raw_html, home.replace('"docs_assets/', '"/docs_assets/')))

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_assets_dir = out_dir / "docs_assets"
    out_assets_dir.mkdir(parents=True, exist_ok=True)

    total_bytes = 0
    for rel in referenced_assets:
        src = (docs_assets_dir / rel).resolve()
        if not src.is_relative_to(docs_assets_root) or not src.is_file():
            raise FileNotFoundError(f"Referenced static asset missing: docs/assets/{rel}")
        dst = out_assets_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        total_bytes += dst.stat().st_size

    rewritten_state = _rewrite_asset_urls(state)
    state_json_text = json.dumps(rewritten_state, separators=(",", ":"), ensure_ascii=False)
    state_file = out_dir / "state.json"
    state_file.write_text(state_json_text, encoding="utf-8")
    total_bytes += state_file.stat().st_size

    theme_dst = out_dir / "theme.css"
    shutil.copy2(theme_css_path, theme_dst)
    total_bytes += theme_dst.stat().st_size

    static_html = (
        raw_html
        .replace('href="/theme.css"', 'href="./theme.css"')
        .replace("href='/theme.css'", "href='./theme.css'")
        .replace('"/docs_assets/', '"./docs_assets/')
        .replace("'/docs_assets/", "'./docs_assets/")
    )
    static_flag_script = "<script>window.VERIMENT_STATIC_MODE = true;</script>\n</head>"
    if "</head>" not in static_html:
        raise ValueError("Missing </head> tag in env_core/setup_ui.html")
    static_html = static_html.replace("</head>", static_flag_script, 1)

    tour_file = out_dir / "tour.html"
    tour_file.write_text(static_html, encoding="utf-8")
    total_bytes += tour_file.stat().st_size

    for rel in re.findall(r'(?:src|href)="docs_assets/([^"]+)"', home):
        src = (docs_assets_dir / rel).resolve()
        if not src.is_relative_to(docs_assets_root) or not src.is_file():
            raise FileNotFoundError(f"Referenced static asset missing in index.html: docs/assets/{rel}")
        dst = out_assets_dir / rel
        if not dst.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            total_bytes += dst.stat().st_size
    index_file = out_dir / "index.html"
    index_file.write_text(home, encoding="utf-8")
    total_bytes += index_file.stat().st_size
    shutil.copytree(SITE_DIR / "demo", out_dir / "demo")
    shutil.copytree(SITE_DIR / "img", out_dir / "img")
    if logo_src.is_file() and not (out_dir / "img" / "veriment_logo.svg").is_file():
        shutil.copy2(logo_src, out_dir / "img" / "veriment_logo.svg")
    shutil.copytree(SITE_DIR / "fonts", out_dir / "fonts")
    for sub in ("demo", "img", "fonts"):
        total_bytes += sum(f.stat().st_size for f in (out_dir / sub).rglob("*") if f.is_file())

    nojekyll_file = out_dir / ".nojekyll"
    nojekyll_file.write_text("", encoding="utf-8")

    _assert_clean_bundle(out_dir, state_json_text, static_html, Path.home(), index_html_text=home)
    _assert_demo(out_dir)

    return {
        "out_dir": str(out_dir),
        "asset_count": len(referenced_assets),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "referenced_assets": referenced_assets,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages bundle for Veriment.")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "_site",
        help="Output directory for the static site bundle (default: _site)",
    )
    args = parser.parse_args(argv)
    summary = build_static_site(args.out)
    print(
        f"Built static site in {summary['out_dir']}: "
        f"{summary['asset_count']} assets, {summary['total_mb']:.2f} MB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
