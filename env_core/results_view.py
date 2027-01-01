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
from typing import Any, Dict, Iterable, List, Optional, Sequence

import numpy as np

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


def _small(body: Dict[str, Any]) -> Dict[str, Any]:
    """The same body in the viewer's short formats: 16 bits for each coordinate, two numbers for a direction."""
    from env_core.cad_surface import _oct
    from env_core.live_viewer import _pack_q16_soa_gz_b64, _pack_u16_shuf_gz_b64

    b = dict(body)
    raw = lambda k, t: np.frombuffer(base64.b64decode(b.pop(k)), t)
    if b.get("positions_b64"):
        p = raw("positions_b64", "<f4").reshape(-1, 3)
        b["positions_q16_gz_b64"], b["pos_min"], b["pos_span"] = _pack_q16_soa_gz_b64(p)
        if b.get("normals_b64"):
            b["normals_oct_gz_b64"] = _pack_u16_shuf_gz_b64(_oct(raw("normals_b64", "<f4").reshape(-1, 3)).T.ravel())
        if b.get("indices_b64") and len(p) <= 65535:
            b["indices_u16_shuf_gz_b64"] = _pack_u16_shuf_gz_b64(raw("indices_b64", "<u4"))
    for f in b.get("result_fields") or [b["result_field"]] if b.get("result_field") or b.get("result_fields") else []:
        if f.get("values_b64"):
            v = np.frombuffer(base64.b64decode(f["values_b64"]), "<f4")
            step = max(float(np.ptp(v)) / 4000, 1e-30) if len(v) else 1.0
            f["values_b64"] = base64.b64encode((np.round(v / step) * step).astype("<f4").tobytes()).decode()
    return b


def build_results_html(scenes: Sequence[Dict[str, Any]], *, title: str = "Results", summary: str = "", more: Sequence[Dict[str, Any]] = ()) -> str:
    """Return the page. Raises if there is nothing to show, instead of writing an empty page."""
    good = [s for s in scenes if s.get("schema") == SCENE_SCHEMA and s.get("bodies")]
    if not good:
        raise ValueError("No solved 3D scenes to show")
    slim = []
    for s in good:
        # `result_fields` repeats `result_field`, so drop the copy
        bodies = [{k: v for k, v in b.items() if not (k == "result_field" and b.get("result_fields"))} for b in s["bodies"]]
        slim.append(_shrink({**s, "bodies": [_small({**b, **({"result_fields": [dict(f) for f in b["result_fields"]]} if b.get("result_fields") else {"result_field": dict(b["result_field"])} if b.get("result_field") else {})}) for b in bodies]}))
    data = json.dumps({"title": title, "summary": summary, "more": list(more), "scenes": slim}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    viewer = (_HERE / "assets" / "three_viewer.min.js").read_text(encoding="utf-8").replace("</script", "<\\/script")
    page = (_HERE / "results_view.html").read_text(encoding="utf-8")
    head, rest = page.replace("__TITLE__", html.escape(title), 1).split("<!--__VIEWER__-->")
    mid, tail = rest.split("<!--__DATA__-->")
    return head + viewer + mid + data + tail


def write_view(project: str | Path, vid: str, title: str, scenes: Sequence[Dict[str, Any]], *, summary: str = "", more: Sequence[Dict[str, Any]] = (), **about: Any) -> Path:
    """Put solved 3D results into the workbench as a view: views/<vid>.html and .yaml. `about`: folder, area, order, tab."""
    import yaml

    d = Path(project).resolve() / "views"
    d.mkdir(parents=True, exist_ok=True)
    page = d / f"{vid}.html"
    page.write_text(build_results_html(scenes, title=title, summary=summary, more=more), encoding="utf-8")
    y = d / f"{vid}.yaml"
    was = (yaml.safe_load(y.read_text(encoding="utf-8")) or {}) if y.is_file() else {}
    head = {"folder": "analysis", **was, "title": title, **about, "kind": "page", "layout": "full", "page": page.name}
    if summary:
        head["summary"] = summary
    y.write_text(yaml.safe_dump(head, sort_keys=False, allow_unicode=True, width=1000), encoding="utf-8")
    return page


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
    ap.add_argument("paths", nargs="*", help="Solver output folders, or *_scene3d.json files")
    ap.add_argument("-o", "--out", default="results.html", help="Page to write (default: results.html)")
    ap.add_argument("--title", help="Page title, such as the project's name")
    ap.add_argument("--view", metavar="ID", help="Put it into this project's workbench as a view instead, under Analysis")
    ap.add_argument("--project", default=".", help="Project folder for --view (default: here)")
    ap.add_argument("--demo", metavar="PAGE", help="Write a page with one of each way to show a result, from made-up data")
    args = ap.parse_args(argv)
    if args.demo:
        from env_core.results3d import demo

        Path(args.demo).write_text(build_results_html(demo(), title="Ways to show a result", summary="Made-up data."), encoding="utf-8")
        print(args.demo)
        return 0
    if args.view and args.paths:
        scenes = [json.loads(f.read_text(encoding="utf-8")) for f in find_scenes(args.paths)]
        if scenes:
            print(write_view(args.project, args.view, args.title or "Results", scenes))
            return 0
    try:
        page = write_results_page(args.paths, args.out, title=args.title)
    except ValueError as exc:
        print(f"{exc}. Run a solver first, such as env-fea or env-cfd.")
        return 1
    print(f"{page}  ({page.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
