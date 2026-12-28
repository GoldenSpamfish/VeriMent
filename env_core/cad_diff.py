"""The CAD of two saved versions, laid over each other: what was added, what was taken away, what moved.

    from env_core import cad_diff
    cad_diff.tree(root)                          # every saved version and how the branches join
    cad_diff.ask(root, live_dir, model, a, b)    # {"working": true} until it is ready

A version is a commit, or "now" for the files as they are. Its CAD is drawn once by SolidCraft in a folder of its own, so the
project's files are never touched, and kept by content: versions with the same CAD share one drawing. Nothing here guesses
from file names. Surfaces are compared, so a pocket that got deeper shows only its new floor and walls.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import threading
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np

from env_core import cad_model, motion, waits

NOW = "now"
CAD = (".sc", ".step", ".stp")
TOL = 0.04  # mm off the other version's surface before it counts as a change
LEAF = 0.8  # mm: a triangle that is only partly changed is cut down to about this
MAX_COMMITS = 300
_LOCK = threading.Lock()
_BUSY: Dict[str, threading.Thread] = {}
_WHY: Dict[str, str] = {}


def _git(root: Path, *args: str) -> Optional[bytes]:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _text(root: Path, *args: str) -> str:
    return (_git(root, *args) or b"").decode("utf-8", "replace").strip("\n")


# --- The tree of versions -----------------------------------------------------------------


def tree(root: Path) -> Dict[str, Any]:
    """Commits, newest first, with the lane each one is drawn in. Only what is on this computer."""
    log = _text(root, "log", "--all", "--topo-order", f"-{MAX_COMMITS}", "--format=%x1e%h%x1f%p%x1f%an%x1f%aI%x1f%D%x1f%s", "--name-only", "--relative")
    out: List[Dict[str, Any]] = []
    for block in log.split("\x1e")[1:]:
        head, _, files = block.partition("\n")
        q = head.split("\x1f")
        if len(q) < 6:
            continue
        said = [r.strip() for r in q[4].split(", ") if r.strip()]
        refs = [r.replace("HEAD -> ", "") for r in said if r not in ("HEAD", "grafted")]
        near = [r for r in refs if "/" not in r or not any(r.endswith("/" + s) for s in refs)]  # origin/x beside x says nothing new
        names = [f for f in files.splitlines() if f.strip()]
        out.append({"id": q[0], "from": q[1].split(), "author": q[2], "when": q[3], "refs": [r.removeprefix("tag: ") for r in near if not r.endswith("/HEAD")][:4], "here": any(r == "HEAD" or r.startswith("HEAD ->") for r in said), "title": q[5][:200], "files": len(names), "cad": [f for f in names if f.lower().endswith(CAD)][:60]})
    lanes: List[Optional[str]] = []
    for c in out:
        mine = [i for i, x in enumerate(lanes) if x == c["id"]]
        lane = mine[0] if mine else next((i for i, x in enumerate(lanes) if x is None), len(lanes))
        if lane == len(lanes):
            lanes.append(None)
        for i in mine[1:]:
            lanes[i] = None
        c["lane"] = lane
        lanes[lane] = c["from"][0] if c["from"] else None
        for p in c["from"][1:]:
            if p not in lanes:
                free = next((i for i, x in enumerate(lanes) if x is None), len(lanes))
                if free == len(lanes):
                    lanes.append(p)
                else:
                    lanes[free] = p
        if c["from"] and lanes.index(c["from"][0]) != lane:  # the parent is already waited for further left
            lanes[lane] = None
        c["wide"] = max([i for i, x in enumerate(lanes) if x] + [lane]) + 1
    return {"commits": out, "more": len(out) == MAX_COMMITS, "dirty": bool(_text(root, "status", "--porcelain", "--", *[f"*{e}" for e in CAD]))}


# --- One version's CAD ----------------------------------------------------------------------


def _folder(live_dir: Path) -> Path:
    d = Path(live_dir) / "cad_versions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _files(root: Path, rev: str) -> List[Tuple[str, str]]:
    rows = [r.split("\t", 1) for r in _text(root, "-c", "core.quotepath=off", "ls-tree", "-r", rev).splitlines()]
    return sorted((r[1], r[0].split()[2]) for r in rows if len(r) == 2 and r[1].lower().endswith(CAD))


def _key(rows: List[Tuple[str, str]], rel: str) -> str:
    return hashlib.sha256(json.dumps(["v1", cad_model.DRAWN, rel, rows]).encode()).hexdigest()[:20]


def _bodies(scene: Mapping[str, Any]) -> Dict[str, np.ndarray]:
    out = {str(b["name"]): np.asarray(motion._triangles(b), np.float32) for b in scene.get("bodies") or []}
    return {n: t for n, t in out.items() if len(t)}


def _same_as_now(root: Path, live_dir: Path, model: Mapping[str, Any], rev: str) -> bool:
    """Is the drawing on screen that version's? Then it doesn't have to be drawn a second time."""
    if cad_model.model_status(live_dir, dict(model))["state"] != "ready" or cad_model.scene_path(live_dir, model["id"]) is None:
        return False
    # Through Git's own filter, so a file that only has its drawn shape added counts as the same
    done = subprocess.run(["git", "-C", str(root), "diff", "--quiet", "--relative", rev, "--", *[f"*{e}" for e in CAD]], capture_output=True)
    return done.returncode == 0


def _save(keep: Path, got: Dict[str, np.ndarray]) -> Dict[str, np.ndarray]:
    part = keep.with_suffix(f".{threading.get_ident()}.part.npz")
    np.savez_compressed(part, names=np.frombuffer(json.dumps(list(got)).encode(), np.uint8), **{f"b{i}": t for i, t in enumerate(got.values())})
    part.replace(keep)
    return got


def version(root: Path, live_dir: Path, model: Mapping[str, Any], rev: str) -> Tuple[str, Dict[str, np.ndarray]]:
    """Every body of the model at one version, as triangles in mm."""
    rel = Path(model["rel_path"]).as_posix()
    if rev == NOW:
        p = cad_model.scene_path(live_dir, model["id"])
        if model.get("alone") and (p is None or cad_model.model_status(live_dir, dict(model))["state"] != "ready"):
            if not Path(model["path"]).is_file():
                return "gone", {}
            cad_model.build_model(live_dir, dict(model))
            p = cad_model.scene_path(live_dir, model["id"])
        if p is None:
            raise LookupError("Open the 3D model once first")
        st = p.stat()
        return f"now{st.st_mtime_ns}", _bodies(json.loads(p.read_text(encoding="utf-8")))
    rows = _files(root, rev)
    if model.get("alone") and rel not in [r[0] for r in rows]:
        return "none", {}  # added or removed: the other version has it
    if rel not in [r[0] for r in rows]:
        raise LookupError(f"{Path(rel).name} isn't in that version yet")
    key = _key(rows, rel)
    keep = _folder(live_dir) / f"{key}.npz"
    if keep.is_file():
        with np.load(keep, allow_pickle=False) as z:
            names = json.loads(bytes(z["names"]).decode())
            return key, {n: z[f"b{i}"] for i, n in enumerate(names)}
    if not model.get("alone") and _same_as_now(root, live_dir, model, rev):
        return key, _save(keep, _bodies(json.loads(cad_model.scene_path(live_dir, model["id"]).read_text(encoding="utf-8"))))
    with tempfile.TemporaryDirectory(prefix="veriment_version_", ignore_cleanup_errors=True) as td:
        tar = _git(root, "archive", "--format=tar", rev, "--", *sorted({r[0].split("/")[0] for r in rows}))
        if not tar:
            raise RuntimeError("Git couldn't hand over that version")
        base = Path(td).resolve()
        with tarfile.open(fileobj=io.BytesIO(tar)) as t:
            t.extractall(base, members=[m for m in t.getmembers() if m.isdir() or (m.isfile() and m.name.lower().endswith(CAD))], filter="data")
        live = base / "_live"
        status = cad_model.build_model(live, {**model, "path": base / rel})
        if status.get("state") != "ready":
            raise RuntimeError(status.get("error") or "SolidCraft couldn't draw that version")
        got = _bodies(json.loads(cad_model.scene_path(live, model["id"]).read_text(encoding="utf-8")))
    return key, _save(keep, got)


# --- What is different ------------------------------------------------------------------------


def _ids(t: np.ndarray) -> np.ndarray:
    """A name for each triangle that doesn't depend on which corner comes first."""
    q = np.round(t * 50).astype(np.int64)
    c = (q[..., 0] * 73856093) ^ (q[..., 1] * 19349663) ^ (q[..., 2] * 83492791)
    return np.sort(c, axis=1) @ np.array([1, 1000003, 998244353], np.int64)


def _normals(t: np.ndarray) -> np.ndarray:
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    return n / np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]


def _grid(t: np.ndarray, step: float) -> Tuple[np.ndarray, np.ndarray]:
    """Points spread over triangles, just inside their edges, and which triangle each is on."""
    k = np.ceil(np.linalg.norm(t - np.roll(t, 1, 1), axis=2).max(axis=1) / step).astype(int).clip(1, 400)
    pts, own = [], []
    for m in np.unique(k):
        i, j = np.meshgrid(np.arange(m + 1), np.arange(m + 1), indexing="ij")
        ok = i + j <= m
        w = np.stack([i[ok], j[ok], m - i[ok] - j[ok]], 1) / m
        w = w * 0.98 + 0.02 / 3
        f = np.flatnonzero(k == m)
        pts.append(np.einsum("wk,tkj->twj", w, t[f]).reshape(-1, 3))
        own.append(np.repeat(f, len(w)))
    return np.concatenate(pts), np.concatenate(own)


def _four(t: np.ndarray) -> np.ndarray:
    """Each triangle as four, cut at the middle of its edges."""
    a, b, c = t[:, 0], t[:, 1], t[:, 2]
    ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
    return np.concatenate([np.stack(x, 1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])


class _Skin:
    """One version's surface, to ask how far a point is from it."""

    def __init__(self, t: np.ndarray) -> None:
        from scipy.spatial import cKDTree

        area = np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2
        self.step = float(np.clip(np.sqrt(area / 350_000), 0.35, 2.0))
        self.p, own = _grid(t, self.step)
        self.n = _normals(t)[own]
        self.tree = cKDTree(self.p)

    def on(self, q: np.ndarray, n: np.ndarray) -> np.ndarray:
        """Is each point on this surface, facing the same way?"""
        out = np.zeros(len(q), bool)
        for a in range(0, len(q), 200_000):  # in parts, or a big part's points fill the memory
            s = slice(a, a + 200_000)
            hit, near = self._near(q[s], n[s], 1)
            more = np.flatnonzero(near & ~hit)  # most points are settled by the nearest one, or have none near
            if len(more):
                hit[more] = self._near(q[s][more], n[s][more], 8)[0]
            out[s] = hit
        return out

    def _near(self, q: np.ndarray, n: np.ndarray, k: int) -> Tuple[np.ndarray, np.ndarray]:
        """Whether one of the k nearest points is on the same surface, and whether there is any point near."""
        d, i = self.tree.query(q, k=[*range(1, k + 1)], distance_upper_bound=self.step * 0.75 + TOL, workers=-1)
        ok = np.isfinite(d)
        i = np.where(ok, i, 0)
        off = np.abs(np.einsum("akj,akj->ak", q[:, None] - self.p[i], self.n[i]))
        same = np.einsum("aj,akj->ak", n, self.n[i]) > 0.9
        return (ok & same & (off < TOL + 0.02 * np.where(ok, d, 0))).any(axis=1), ok[:, 0]


def _split(t: np.ndarray, skin: _Skin) -> Tuple[np.ndarray, np.ndarray]:
    """The triangles that lie on the other surface, and the ones that don't. Partly changed ones are cut up."""
    kept, new = [np.zeros((0, 3, 3))], [np.zeros((0, 3, 3))]
    t = t.astype(float)
    while len(t):
        q, own = _grid(t, 1.5)
        hit = np.bincount(own, skin.on(q, _normals(t)[own]), len(t)) / np.bincount(own, minlength=len(t))
        big = np.linalg.norm(t - np.roll(t, 1, 1), axis=2).max(axis=1) > LEAF
        mixed = (hit > 0.0) & (hit < 1.0) & big
        kept.append(t[~mixed & (hit >= 0.5)])
        new.append(t[~mixed & (hit < 0.5)])
        t = t[mixed]
        if 4 * len(t) + sum(map(len, new)) + sum(map(len, kept)) > 400_000:  # finer than anyone can see
            new.append(t)
            break
        t = _four(t)
    return np.concatenate(kept), np.concatenate(new)


def _planes(t: np.ndarray, size: float) -> Tuple[np.ndarray, np.ndarray]:
    """Which plane each triangle is in, and every plane as four numbers that are all in mm: normal times size, distance."""
    n = _normals(t)
    d = np.einsum("ij,ij->i", n, t.mean(axis=1))
    _, first, own = np.unique(np.column_stack([np.round(n * 2000), np.round(d * 50)]).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    return own.reshape(-1), np.column_stack([n * size, d])[first]


def _flat(a: np.ndarray, b: np.ndarray) -> Tuple[List[np.ndarray], List[np.ndarray], List[np.ndarray], np.ndarray, np.ndarray]:
    """Flat faces that both versions have in the same plane, compared as outlines: exact, and fast however big they are.
    Returns what is the same, gone and new, and the triangles of each version that still have to be compared."""
    from scipy.spatial import cKDTree
    import shapely
    from trimesh.creation import triangulate_polygon

    mid = (np.concatenate([a, b]).reshape(-1, 3).min(axis=0) + np.concatenate([a, b]).reshape(-1, 3).max(axis=0)) / 2
    a, b = a.astype(float) - mid, b.astype(float) - mid
    size = max(float(np.abs(np.concatenate([a, b])).max()), 1.0)
    (oa, pa), (ob, pb) = _planes(a, size), _planes(b, size)
    pairs = cKDTree(pa).query_ball_tree(cKDTree(pb), TOL)
    # Planes a rounding step apart are one plane: join whatever touches
    group_b = np.full(len(pb), -1)
    thin_a, thin_b = (np.linalg.norm(p[:, :3], axis=1) < size / 2 for p in (pa, pb))  # triangles without an area have no plane
    group_a = np.full(len(pa), -1)
    n = 0
    for i, js in enumerate(pairs):
        js = [j for j in js if not thin_b[j]]
        if not js or thin_a[i]:
            continue
        g = next((int(group_b[j]) for j in js if group_b[j] >= 0), -1)
        if g < 0:
            g, n = n, n + 1
        group_a[i] = g
        group_b[js] = g
    same: List[np.ndarray] = []
    gone: List[np.ndarray] = []
    new: List[np.ndarray] = []
    ga, gb = group_a[oa], group_b[ob]
    done_a, done_b = np.zeros(len(a), bool), np.zeros(len(b), bool)
    order_a, order_b = np.argsort(ga, kind="stable"), np.argsort(gb, kind="stable")
    cut_a, cut_b = np.searchsorted(ga[order_a], np.arange(n + 1)), np.searchsorted(gb[order_b], np.arange(n + 1))
    for g in range(n):
        ia, ib = order_a[cut_a[g]:cut_a[g + 1]], order_b[cut_b[g]:cut_b[g + 1]]
        if not len(ia) or not len(ib):
            continue
        nz = _normals(b[ib[:1]])[0]
        x = np.cross(nz, [1.0, 0, 0] if abs(nz[0]) < 0.9 else [0, 1.0, 0])
        x /= np.linalg.norm(x)
        axes = np.stack([x, np.cross(nz, x)])
        lift = float(nz @ b[ib[0], 0])
        try:
            fa, fb = (shapely.union_all(shapely.polygons(q @ axes.T), grid_size=1e-3) for q in (a[ia], b[ib]))
            shapes = (shapely.intersection(fa, fb, grid_size=1e-3), shapely.difference(fa, fb, grid_size=1e-3), shapely.difference(fb, fa, grid_size=1e-3))
            made = []
            for s in shapes:
                tri = [np.zeros((0, 3, 3))]
                for q in shapely.get_parts(s):
                    if q.geom_type != "Polygon" or q.area < 0.02 or q.buffer(-TOL / 2).is_empty:
                        continue
                    v, f = triangulate_polygon(q, engine="earcut")
                    v = np.asarray(v)[np.asarray(f)]
                    e, h = v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]
                    v[e[:, 0] * h[:, 1] - e[:, 1] * h[:, 0] < 0] = v[e[:, 0] * h[:, 1] - e[:, 1] * h[:, 0] < 0][:, ::-1]
                    tri.append(v @ axes + nz * lift)
                made.append(np.concatenate(tri) + mid)
        except (shapely.errors.GEOSException, ValueError):
            continue  # an outline that can't be joined is compared point by point instead
        same.append(made[0])
        gone.append(made[1])
        new.append(made[2])
        done_a[ia], done_b[ib] = True, True
    return same, gone, new, ~done_a, ~done_b


def _area(t: np.ndarray) -> float:
    return float(np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2) if len(t) else 0.0


def _volume(t: np.ndarray) -> float:
    t = np.asarray(t, float)
    t = t - t.reshape(-1, 3).mean(axis=0)
    return float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6)


def _shape(t: np.ndarray) -> Tuple[str, np.ndarray]:
    at = t.reshape(-1, 3).min(axis=0)
    return hashlib.sha256(np.sort(_ids(np.round(t - at, 1))).tobytes()).hexdigest(), at


def compare(a: Mapping[str, np.ndarray], b: Mapping[str, np.ndarray]) -> List[Dict[str, Any]]:
    """Bodies that differ, biggest change first. Each has triangles under `same`, `gone` and `new`."""
    ids_a, ids_b = {n: _ids(t) for n, t in a.items()}, {n: _ids(t) for n, t in b.items()}
    equal = {n for n in a if n in b and len(ids_a[n]) == len(ids_b[n]) and np.array_equal(np.sort(ids_a[n]), np.sort(ids_b[n]))}
    left, right = [n for n in a if n not in equal], [n for n in b if n not in equal]
    out: List[Dict[str, Any]] = []
    empty = np.zeros((0, 3, 3))
    # A body that only got another name is no change. One that only moved is said to have moved
    spots: Dict[str, List[Tuple[str, np.ndarray]]] = {}
    for n in left:
        k, at = _shape(a[n])
        spots.setdefault(k, []).append((n, at))
    pair: Dict[str, str] = {}
    for n in sorted(right, key=lambda n: n not in a):
        k, at = _shape(b[n])
        free = [x for x in spots.get(k, []) if x[0] not in pair.values()]
        if not free:
            continue
        far = [float(np.linalg.norm(at - x[1])) for x in free]
        j = next((i for i, x in enumerate(free) if x[0] == n), int(np.argmin(far)))
        if free[j][0] == n or n not in a:
            pair[n] = free[j][0]
            if far[j] > 0.02:
                out.append({"name": n, "state": "moved", "by": round(far[j], 2), "same": empty, "gone": a[free[j][0]], "new": b[n]})
    done = set(pair.values())
    for n in left:
        if n in done:
            continue
        if n not in b or n in pair:
            out.append({"name": n, "state": "gone", "same": empty, "gone": a[n], "new": empty, "volume": [_volume(a[n]), 0.0]})
            continue
        ra, rb = a[n][~np.isin(ids_a[n], ids_b[n])], b[n][~np.isin(ids_b[n], ids_a[n])]
        same = b[n][np.isin(ids_b[n], ids_a[n])]
        flat: List[List[np.ndarray]] = [[], [], []]
        if len(ra) and len(rb):
            *flat, left_a, left_b = _flat(ra, rb)
            ra, rb = ra[left_a], rb[left_b]
        ka, gone = _split(ra, _Skin(rb)) if len(ra) and len(rb) else (empty, ra)
        kb, new = _split(rb, _Skin(ra)) if len(ra) and len(rb) else (empty, rb)
        kb, gone, new = (np.concatenate([x, *y]) for x, y in zip((kb, gone, new), flat))
        if _area(gone) + _area(new) < 0.5:
            continue  # drawn with other triangles, but the same surface
        out.append({"name": n, "state": "changed", "same": np.concatenate([same, kb]), "gone": gone, "new": new, "volume": [_volume(a[n]), _volume(b[n])]})
    for n in right:
        if n not in a and n not in pair:
            out.append({"name": n, "state": "new", "same": empty, "gone": empty, "new": b[n], "volume": [0.0, _volume(b[n])]})
    size = {id(x): _area(x["gone"]) + _area(x["new"]) for x in out}
    return sorted(out, key=lambda x: (x["state"] == "moved", -size[id(x)]))


def _pack(t: np.ndarray) -> Optional[Dict[str, Any]]:
    """Corners as whole steps from one corner of the box, so a file stays small."""
    if not len(t):
        return None
    p = np.asarray(t, float).reshape(-1, 3)
    lo = p.min(axis=0)
    step = max(float(np.ptp(p, axis=0).max()) / 65000, 0.005)
    v, i = np.unique(np.round((p - lo) / step).astype(np.uint16), axis=0, return_inverse=True)
    i = i.reshape(-1, 3)
    i = i[(i[:, 0] != i[:, 1]) & (i[:, 1] != i[:, 2]) & (i[:, 0] != i[:, 2])]
    k = i.argmin(axis=1)
    i = np.take_along_axis(i, (k[:, None] + np.arange(3)) % 3, 1)  # smallest corner first, then in order, so neighbors look alike
    i = i[np.lexsort(i.T[::-1])]
    wide = len(v) > 65535

    def e(x: np.ndarray) -> str:
        """Steps from one value to the next, low bytes then high bytes, then gzip. Read back by diff3d.js."""
        kind = np.uint32 if x is i and wide else np.uint16
        d = np.diff(x.T.reshape(-1).astype(np.int64), prepend=0).astype(kind)
        return base64.b64encode(gzip.compress(d.view(np.uint8).reshape(-1, kind().itemsize).T.tobytes(), 9, mtime=0)).decode()

    return {"at": [round(float(x), 4) for x in lo], "step": step, "n": [len(v), len(i)], "p": e(v), "i": e(i), "wide": wide} if len(i) else None


def _result(root: Path, live_dir: Path, model: Mapping[str, Any], a: str, b: str, w: Optional[waits.Wait] = None) -> Dict[str, Any]:
    ka, va = version(root, live_dir, model, a)
    if w:
        w.at(4, 10, "Drew the version before")
    kb, vb = version(root, live_dir, model, b)
    if w:
        w.at(8, 10, "Drew both versions")
    rows = [] if ka == kb else compare(va, vb)
    changed = {r["name"] for r in rows}
    # Parts that didn't change are drawn from the model on screen when they are in it, and sent along when they aren't
    shown = {} if model.get("alone") else vb if b == NOW else version(root, live_dir, model, NOW)[1]
    still = [n for n in vb if n not in changed]
    here = [n for n in still if n in shown and (b == NOW or np.array_equal(np.sort(_ids(vb[n])), np.sort(_ids(shown[n]))))]
    rest = [vb[n] for n in still if n not in set(here)]
    out = []
    for r in rows:
        v = r.get("volume")
        if r["state"] == "moved":  # one shape, drawn twice
            r = {**r, "gone": r["gone"][:0], "shift": [round(float(x), 3) for x in r["gone"].reshape(-1, 3).min(axis=0) - r["new"].reshape(-1, 3).min(axis=0)]}
        out.append({"name": r["name"], "state": r["state"], **({"shift": r["shift"]} if "shift" in r else {}), **({"by": r["by"]} if "by" in r else {}), **({"volume": [round(x, 1) for x in v]} if v else {}), **{k: _pack(r[k]) for k in ("same", "gone", "new")}})
    return {"a": a, "b": b, "model": model["id"], **({"alone": model["rel_path"]} if model.get("alone") else {}), "rows": out, "keep": here, "rest": _pack(np.concatenate(rest)) if rest else None}


def one_file(root: Path, rel: str) -> Optional[Dict[str, Any]]:
    """Any CAD file of the project, a STEP file too, to compare by itself. It doesn't have to be in the assembly, or still exist."""
    root = Path(root).resolve()
    p = (root / rel).resolve()
    if not p.is_relative_to(root) or p.suffix.lower() not in CAD:
        return None
    return {"id": "file_" + hashlib.sha256(rel.encode()).hexdigest()[:12], "path": p, "rel_path": p.relative_to(root).as_posix(), "alone": True}


def ask(root: Path, live_dir: Path, model: Mapping[str, Any], a: str, b: str, peek: bool = False) -> Dict[str, Any]:
    """The comparison if it is ready, or that it is being drawn. `peek` only looks, and starts nothing."""
    root = Path(root).resolve()
    revs = []
    for r in (a, b):
        if r == NOW:
            revs.append(NOW)
            continue
        if not re.fullmatch(r"[0-9a-f]{4,40}", r or ""):
            return {"error": "Pick two versions"}
        full = _text(root, "rev-parse", "--verify", "--quiet", f"{r}^{{commit}}")
        if not full:
            return {"error": "That version isn't on this computer"}
        revs.append(full)
    now = None if model.get("alone") and not Path(model["path"]).is_file() else cad_model.scene_path(live_dir, model["id"]) if not model.get("alone") else Path(model["path"])
    mark = hashlib.sha256(json.dumps(["v3", *revs, model["id"], now.stat().st_mtime_ns if now else 0]).encode()).hexdigest()[:20]
    keep = _folder(live_dir) / f"diff_{mark}.json"
    if keep.is_file():
        return json.loads(keep.read_text(encoding="utf-8"))
    if peek:
        return {"none": True}
    with _LOCK:
        if mark in _WHY:
            return {"error": _WHY.pop(mark)}
        t = _BUSY.get(mark)
        if t is None or not t.is_alive():

            def work() -> None:
                try:
                    with waits.on(live_dir, f"diff:{a}:{b}", kind="compare", size=Path(model["path"]).stat().st_size if Path(model["path"]).is_file() else 0, what=str(model["path"])) as w:
                        got = _result(root, live_dir, model, *revs, w)
                    got.update(a=a, b=b)
                    part = keep.with_suffix(".part")
                    part.write_text(json.dumps(got, separators=(",", ":")), encoding="utf-8")
                    part.replace(keep)
                except Exception as exc:  # noqa: BLE001 - the reason is shown to the person
                    _WHY[mark] = str(exc)[:300] or type(exc).__name__

            t = _BUSY[mark] = threading.Thread(target=work, daemon=True)
            t.start()
    return {"working": True}


__all__ = ["NOW", "ask", "compare", "tree", "version"]
