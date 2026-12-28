"""One self-contained web page for every solved 3D result in a project (`env-results`).

Collects the `*_scene3d.json` files that the solvers write beside their reports and inlines them with the
existing viewer. The page needs no server, network, Python or CAD install, so it can be hosted anywhere.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import html
import json
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

from env_core.live_viewer import SCENE_SCHEMA

_HERE = Path(__file__).resolve().parent
# Raw base64 array -> gzip twin that the viewer already knows how to decode
_GZ_KEYS = {
    "positions_b64": "positions_gz_b64",
    "normals_b64": "normals_gz_b64",
    "indices_b64": "indices_gz_b64",
    "values_b64": "values_gz_b64",
}


def find_scenes(paths: Iterable[str | Path]) -> List[Path]:
    """Resolve files and folders to scene files, oldest first, without duplicates."""
    found: Dict[Path, float] = {}
    for raw in paths:
        p = Path(raw)
        for f in [p] if p.is_file() else sorted(p.rglob("*scene3d*.json")):
            found[f.resolve()] = f.stat().st_mtime
    return sorted(found, key=lambda f: (found[f], str(f)))


def _shrink(node: Any) -> Any:
    if isinstance(node, list):
        return [_shrink(v) for v in node]
    if not isinstance(node, dict):
        return node
    out: Dict[str, Any] = {}
    for k, v in node.items():
        if k in _GZ_KEYS and isinstance(v, str) and len(v) > 512:
            out[_GZ_KEYS[k]] = base64.b64encode(gzip.compress(base64.b64decode(v), 9, mtime=0)).decode("ascii")
        else:
            out[k] = _shrink(v)
    return out


def build_results_html(scenes: Sequence[Dict[str, Any]], *, title: str = "Results") -> str:
    """Return the page. Raises if there is nothing to show, instead of writing an empty page."""
    good = [s for s in scenes if s.get("schema") == SCENE_SCHEMA and s.get("bodies")]
    if not good:
        raise ValueError("No solved 3D scenes to show")
    slim = []
    for s in good:
        # `result_fields` repeats `result_field`, so drop the copy
        bodies = [{k: v for k, v in b.items() if not (k == "result_field" and b.get("result_fields"))} for b in s["bodies"]]
        slim.append(_shrink({**s, "bodies": bodies}))
    data = json.dumps({"title": title, "scenes": slim}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    viewer = re.sub(
        r"</script",
        "<\\/script",
        (_HERE / "assets" / "three_viewer.min.js").read_text(encoding="utf-8"),
        flags=re.IGNORECASE,
    )
    page = (_HERE / "results_view.html").read_text(encoding="utf-8")
    head, rest = page.replace("__TITLE__", html.escape(title), 1).split("<!--__VIEWER__-->")
    mid, tail = rest.split("<!--__DATA__-->")
    return head + viewer + mid + data + tail


def write_results_page(paths: Iterable[str | Path], out: str | Path, *, title: Optional[str] = None) -> Path:
    files = find_scenes(paths)
    scenes = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    out_p = Path(out).resolve()
    page = build_results_html(scenes, title=title or "Results")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(page, encoding="utf-8")
    return out_p


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Write one self-contained web page with every solved 3D result.")
    ap.add_argument("paths", nargs="+", help="Solver output folders, or *_scene3d.json files")
    ap.add_argument("-o", "--out", default="results.html", help="Page to write (default: results.html)")
    ap.add_argument("--title", help="Page title, such as the project's name")
    args = ap.parse_args(argv)
    try:
        page = write_results_page(args.paths, args.out, title=args.title)
    except ValueError as exc:
        print(f"{exc}. Run a solver first, such as env-fea or env-cfd.")
        return 1
    print(f"{page}  ({page.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
