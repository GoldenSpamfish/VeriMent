"""Put two people's changes to one CAD part together, when they changed different things.

A `.sc` file is a list of features and dimensions. If one person changed the length and another moved a hole, both changes
fit in one part. This combines them and lets SolidCraft rebuild the result. It refuses when both changed the same feature or
dimension, when both added features, or when the rebuilt part has a failed feature, an open solid, or a different number of
solids than either change explains. A refusal names what clashes, because only a person can settle that.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from env_core import sc_git_filter

IGNORE = {"next_id", "next_component_color_index"}  # counters: the larger one is right
_NONE = object()


class Clash(ValueError):
    """Both changed the same thing. Shown to the user as is."""

    def __init__(self, what: Sequence[str]) -> None:
        self.what = list(dict.fromkeys(what))
        some = ", ".join(self.what[:4]) + (f" and {len(self.what) - 4} more" if len(self.what) > 4 else "")
        super().__init__(f"Both of you changed {some}, so somebody has to choose.")


def _doc(data: bytes) -> Tuple[Dict[str, Any], Dict[str, bytes]]:
    z = sc_git_filter._read(data)
    if z is None:
        raise ValueError("That isn't a SolidCraft design")
    return json.loads(z.read("document.json")), {n: z.read(n) for n in z.namelist() if n != "document.json" and not n.startswith(sc_git_filter.DROP)}


def _keyed(rows: Any) -> Optional[str]:
    if not isinstance(rows, list) or not rows or not all(isinstance(x, dict) for x in rows):
        return None
    for k in ("id", "name"):
        ids = [json.dumps(x.get(k)) for x in rows]
        if "null" not in ids and len(set(ids)) == len(ids):
            return k
    return None


def _call(section: str, item: Any, key: Any) -> str:
    if isinstance(item, dict):
        name = item.get("name") or item.get("type") or key
        if section == "params" and item.get("comment"):
            return f"{name} ({item['comment']})"
        return str(name)
    return str(key)


def _merge(section: str, base: Mapping[Any, Any], ours: Mapping[Any, Any], theirs: Mapping[Any, Any], bad: List[str], took: Set[str]) -> Dict[Any, Any]:
    out: Dict[Any, Any] = {}
    # the longer list leads, so features one side added keep their place in the order of building
    lead, other = (theirs, ours) if any(k not in base for k in theirs) else (ours, theirs)
    for k in list(lead) + [k for k in other if k not in lead]:
        b, a, t = base.get(k, _NONE), ours.get(k, _NONE), theirs.get(k, _NONE)
        if a == t:
            pick = a
        elif a == b:
            pick = t
            took.add(_call(section, t if t is not _NONE else b, k))
        elif t == b:
            pick = a
        else:
            bad.append("the shape by adding features to it" if b is _NONE and section == "features" else _call(section, a if a is not _NONE else b, k))
            continue
        if pick is not _NONE:
            out[k] = pick
    return out


def documents(base: Dict[str, Any], ours: Dict[str, Any], theirs: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """(`combined`, `names of what came from the other side`). Raises Clash."""
    bad: List[str] = []
    took: Set[str] = set()
    out: Dict[str, Any] = {}
    for sec in dict.fromkeys([*ours, *theirs]):
        b, a, t = base.get(sec, _NONE), ours.get(sec, _NONE), theirs.get(sec, _NONE)
        if sec == "name" and a is not _NONE:  # SolidCraft takes it from the file name
            out[sec] = a
        elif sec in IGNORE and isinstance(a, int) and isinstance(t, int):
            out[sec] = max(a, t)
        elif a == t or t == b:
            pick = a
            if pick is not _NONE:
                out[sec] = pick
        elif a == b:
            if t is not _NONE:
                out[sec] = t
            k = _keyed(t) if isinstance(t, list) else None
            if k and isinstance(b, list):
                was = {json.dumps(x.get(k)): x for x in b if isinstance(x, dict)}
                took |= {_call(sec, x, x[k]) for x in t if was.get(json.dumps(x[k])) != x}
        elif isinstance(a, dict) and isinstance(t, dict) and isinstance(b if b is not _NONE else {}, dict):
            b = {} if b is _NONE else b
            if all(isinstance(v, dict) for v in [*a.values(), *t.values()]) and sec == "appearances":  # one level deeper: colors by body
                out[sec] = {k: _merge(sec, b.get(k) or {}, a.get(k) or {}, t.get(k) or {}, bad, took) for k in dict.fromkeys([*a, *t])}
            else:
                out[sec] = _merge(sec, b, a, t, bad, took)
        else:
            key = _keyed(a)
            if not key or _keyed(t) != key or not (b is _NONE or b == [] or _keyed(b) == key):
                bad.append(f"the {sec}")
                continue
            pack = lambda rows: {json.dumps(x[key]): x for x in (rows if isinstance(rows, list) else [])}  # noqa: E731
            out[sec] = list(_merge(sec, pack(b), pack(a), pack(t), bad, took).values())
    if bad:
        raise Clash(bad)
    return out, sorted(took)


def _shape(path: Path) -> Dict[str, Any]:
    from env_core import part_edit

    with tempfile.TemporaryDirectory(prefix="veriment_merge_", ignore_cleanup_errors=True) as td:
        snap = part_edit._snapshot(path, Path(td) / "s.json", {})
    return {"bodies": part_edit._measure(snap)[0], "failures": snap.get("failures") or []}


def _bodies(ours: Set[str], theirs: Set[str], base: Set[str]) -> Set[str]:
    return (ours & theirs) | (ours - base) | (theirs - base)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.veriment_tmp")
    try:
        tmp.write_bytes(data)
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt >= 5:
                    raise
                time.sleep(0.005 * (attempt + 1))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _merge_extra_members(fb: Mapping[str, bytes], fa: Mapping[str, bytes], ft: Mapping[str, bytes]) -> Dict[str, bytes]:
    """3-way merge of non-`document.json` zip archive members, raising Clash on concurrent edits."""
    merged: Dict[str, bytes] = {}
    clashes: List[str] = []
    for name in sorted(set(fa) | set(ft)):
        if name == "container.json":
            continue
        b, a, t = fb.get(name), fa.get(name), ft.get(name)
        if a == t:
            if a is not None:
                merged[name] = a
        elif a == b:
            if t is not None:
                merged[name] = t
        elif t == b:
            if a is not None:
                merged[name] = a
        else:
            clashes.append(name)
    if clashes:
        raise Clash(clashes)
    return merged


def combine(base: bytes, ours: bytes, theirs: bytes, beside: Path) -> Tuple[bytes, Dict[str, Any]]:
    """The combined file and what happened. `beside` is where the part lives, because its links start there."""
    (db, fb), (da, fa), (dt, ft) = _doc(base), _doc(ours), _doc(theirs)
    doc, took = documents(db, da, dt)
    parts = _merge_extra_members(fb, fa, ft)
    data = sc_git_filter._write(
        [(n, b) for n, b in sorted(parts.items())]
        + [
            ("document.json", json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode()),
            ("container.json", fa.get("container.json", b'{"format":"solidcraft-container/1"}')),
        ]
    )
    nonce = f"{os.getpid()}.{time.time_ns()}"
    tmp = {k: beside.with_name(f".{beside.stem}.{k}.{nonce}.veriment_edit.sc") for k in ("base", "ours", "theirs", "both")}
    try:
        for k, d in (("base", base), ("ours", ours), ("theirs", theirs), ("both", data)):
            tmp[k].write_bytes(d)
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {k: ex.submit(_shape, p) for k, p in tmp.items()}
            s = {k: fut.result() for k, fut in futs.items()}
    except ValueError as exc:
        raise ValueError(f"The two changes don't fit in one part. {exc}") from None
    finally:
        for p in tmp.values():
            p.unlink(missing_ok=True)
    got = s["both"]["bodies"]
    if len(s["both"]["failures"]) > max(len(s["ours"]["failures"]), len(s["theirs"]["failures"])):
        f = s["both"]["failures"][0]
        raise ValueError(f"With both changes in, {f.get('feature_name') or f.get('name') or 'a feature' if isinstance(f, dict) else 'a feature'} can't be built")
    want = _bodies(set(s["ours"]["bodies"]), set(s["theirs"]["bodies"]), set(s["base"]["bodies"]))
    if set(got) != want:
        raise ValueError("With both changes in, the part falls into other pieces than before")
    opened = [n for n, b in got.items() if not b["closed"] and all(s[k]["bodies"].get(n, {}).get("closed", True) for k in ("ours", "theirs"))]
    if opened:
        raise ValueError(f"With both changes in, {opened[0]} is no longer a closed solid")
    vol = lambda k: sum(b["volume_mm3"] for b in s[k]["bodies"].values())  # noqa: E731
    apart = (vol("ours") - vol("base")) + (vol("theirs") - vol("base"))
    both = vol("both") - vol("base")
    return data, {"took": took, "volume_mm3": round(both, 1), "expected_mm3": round(apart, 1), "touching": abs(both - apart) > max(1.0, 0.01 * abs(apart))}


def _said(name: str, info: Mapping[str, Any]) -> str:
    t = info["took"]
    s = f"{name} now has both changes. From the other side: {', '.join(t[:5])}{f' and {len(t) - 5} more' if len(t) > 5 else ''}."
    if info["touching"]:
        s += " The two changes meet each other, so look at the part before you send it."
    return s


def _backup(p: Path) -> None:
    from cad_adapters.solidcraft.engine.collab import snapshot_design

    snapshot_design(p, tag="pre_combine")


def combine_staged(root: Path, rel: str) -> Dict[str, Any]:
    """During a Git merge that stopped at this file: use Git's three versions of it."""
    from env_core import cad_repo

    root = Path(root).resolve()
    t = cad_repo.top(root)
    p = cad_repo._part(root, rel)
    if t is None:
        raise cad_repo.CadError("This project has no Git history")
    key = p.relative_to(t).as_posix()
    three = [cad_repo._git(t, "show", f":{n}:{key}") for n in (1, 2, 3)]
    if not all(three):
        raise cad_repo.CadError(f"Git isn't in the middle of a merge that stopped at {p.name}")
    try:
        data, info = combine(*three, p)
    except (Clash, ValueError) as exc:
        raise cad_repo.CadError(str(exc)) from None
    _backup(p)
    _atomic_write_bytes(p, data)
    cad_repo._git(t, "add", "--", key)
    return {"files": [rel], "said": _said(p.name, info), "warnings": []}


def combine_update(root: Path, live_dir: Path, rel: str = "") -> Dict[str, Any]:
    """An update that is blocked because a part changed on both sides: combine it (or every blocked part), then take the update."""
    from env_core import cad_repo, sync

    repo = sync.Repo(root).need()
    sync.refresh(repo)
    plan = sync._plan(repo, live_dir)
    both = [k for k in plan["blocked"] if k.lower().endswith(".sc")]
    if not both:
        raise cad_repo.CadError("Nothing changed on both sides any more")
    other = [repo.local(k) for k in plan["blocked"] if k not in both]
    if other:
        raise cad_repo.CadError(f"{', '.join(other[:3])} changed on both sides too, and isn't a CAD part")
    if rel:
        req_key = repo.key(rel)
        if req_key not in both:
            raise cad_repo.CadError(f"{Path(rel).name} did not change on both sides")
        extra_blocked = [repo.local(k) for k in both if k != req_key]
        if extra_blocked:
            raise cad_repo.CadError(
                f"Other CAD parts also changed on both sides ({', '.join(extra_blocked[:3])}); combine them or run without a single part filter."
            )
        both = [req_key]
    base = sync._git(repo.top, "merge-base", plan["head"], plan["theirs"]).strip()
    made, said = {}, []
    for k in both:
        p = repo.path(k)
        cad_repo.guard(root, p)
        three = [cad_repo._git(repo.top, "cat-file", "blob", f"{r}:{k}") for r in (base, plan["theirs"])]
        if not all(three) or not p.is_file():
            raise cad_repo.CadError(f"{p.name} was removed on one side, so there is nothing to combine")
        try:
            made[k], info = combine(three[0], p.read_bytes(), three[1], p)
        except (Clash, ValueError) as exc:
            raise cad_repo.CadError(f"{p.name}: {exc}") from None
        said.append(_said(p.name, info))
    got = sync._get(repo, live_dir, made)
    return {"files": got["files"], "warnings": said + got["warnings"]}


__all__ = ["Clash", "combine", "combine_staged", "combine_update", "documents"]
