"""Comments left on parts in the 3D view, for whichever AI is connected.

Each comment is a folder, `<live_dir>/comments/<number>/`:
    comment.json   what the user wrote, where they clicked and what was on screen (never changed afterwards)
    context.json   the CAD file, feature and dimensions behind the click (added when the lookup finishes)
    picture.jpg    what the user was looking at
    events/*.json  replies and status changes, one file each, so two programs can write at once without a lock

Agents get comments through the hooks, the `veriment_review` MCP server, or this command, which works with any agent:
    env-comments list | show N | reply N "text" [--done] | wait [--timeout S]

Standard library only: hooks load this on every tool call.
"""

from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sys
import time
from typing import Any, Dict, List, Optional, Sequence

MAX_TEXT = 8000
MAX_PICTURE_BYTES = 8 * 1024 * 1024
MAX_MARKS = 40
MARKS = {
    "pen": "freehand line", "loop": "loop drawn around", "polyline": "straight-sided line", "polygon": "closed outline around",
    "arrow": "arrow", "rectangle": "rectangle around", "circle": "circle around", "triangle": "triangle around", "text": "label",
}  # what assets/draw.js can draw
COLORS = ("red", "orange", "yellow", "green", "blue", "purple", "white", "black")
STATUSES = ("open", "done", "resolved")  # an agent may say "done"; only the user resolves


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: someone is reading it
            time.sleep(0.01 * (attempt + 1))
    os.replace(tmp, path)


def _read(path: Path) -> Dict[str, Any]:
    for attempt in range(4):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except PermissionError:
            time.sleep(0.005 * (attempt + 1))
        except (OSError, ValueError):
            break
    return {}


def _dir(live_dir: str | Path) -> Path:
    return Path(live_dir) / "comments"


# ---------------------------------------------------------------------------
# What was on screen
# ---------------------------------------------------------------------------


def _line(v: Any, limit: int = 160) -> str:
    return " ".join(str(v if v is not None else "").split())[:limit]


def _nums(v: Any, n: int) -> Optional[List[float]]:
    try:
        out = [round(float(x), 4) for x in v]
    except (TypeError, ValueError):
        return None
    return out if len(out) == n and all(abs(x) < 1e9 for x in out) else None


def _mark(m: Dict[str, Any]) -> Dict[str, Any]:
    """One mark on a drawing: its color and shape, and the parts under it."""
    out: Dict[str, Any] = {"tool": m.get("tool") if m.get("tool") in MARKS else "pen", "color": m.get("color") if m.get("color") in COLORS else "red"}
    for k in ("text", "body", "near"):
        if m.get(k):
            out[k] = _line(m[k])
    if isinstance(m.get("parts"), list):
        out["parts"] = [_line(p) for p in m["parts"][:5]]
    if _nums(m.get("xyz_mm"), 3):
        out["xyz_mm"] = _nums(m["xyz_mm"], 3)
    f = m.get("from") if isinstance(m.get("from"), dict) else {}
    if f.get("body") and _nums(f.get("xyz_mm"), 3):
        out["from"] = {"body": _line(f["body"]), "xyz_mm": _nums(f["xyz_mm"], 3)}
    path = [p for p in (_nums(q, 3) for q in (m["path_mm"][:24] if isinstance(m.get("path_mm"), list) else [])) if p]
    if len(path) > 1:
        out["path_mm"] = path
    return out


def clean_anchor(raw: Any) -> Dict[str, Any]:
    """Keep only the known fields, in known shapes: this text is read by an agent."""
    a = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {k: _line(a[k]) for k in ("scene_id", "scene_label", "scene_kind", "body", "defect") if a.get(k)}
    if _nums(a.get("xyz_mm"), 3):
        out["xyz_mm"] = _nums(a["xyz_mm"], 3)
    cam = a.get("camera") if isinstance(a.get("camera"), dict) else {}
    if _nums(cam.get("position"), 3) and _nums(cam.get("target"), 3):
        out["camera"] = {"position": _nums(cam["position"], 3), "target": _nums(cam["target"], 3)}
    sec = a.get("section") if isinstance(a.get("section"), dict) else {}
    if sec.get("axis") in ("x", "y", "z", "screw"):
        out["section"] = {"axis": sec["axis"], "frac": (_nums([sec.get("frac")], 1) or [0.5])[0], "flipped": bool(sec.get("flipped"))}
    if isinstance(a.get("hidden"), list) and a["hidden"]:
        out["hidden"] = [_line(h) for h in a["hidden"][:40]]
        out["hidden_count"] = len(a["hidden"])
    for k in ("explode", "measured_mm"):
        v = _nums([a.get(k)], 1)
        if v and v[0]:
            out[k] = v[0]
    step = a.get("step") if isinstance(a.get("step"), dict) else {}
    if step.get("title"):
        out["step"] = {"number": int((_nums([step.get("number")], 1) or [0])[0]), "title": _line(step["title"])}
    res = a.get("result") if isinstance(a.get("result"), dict) else {}
    q = a.get("about") if isinstance(a.get("about"), dict) else {}
    if q.get("kind") in ("check", "build", "wiring") and q.get("text"):
        out["about"] = {"kind": q["kind"], "id": _line(q.get("id"), 80), "title": _line(q.get("title")), "text": _line(q["text"], 900)}
    marks = [_mark(m) for m in a["drawing"][:MAX_MARKS] if isinstance(m, dict)] if isinstance(a.get("drawing"), list) else []
    if marks:
        out["drawing"] = marks
    v = _nums([res.get("value")], 1)
    if v:
        out["result"] = {"name": _line(res.get("name"), 60), "value": v[0], "unit": _line(res.get("unit"), 20)}
    return out


def decode_picture(data_url: Any) -> Optional[bytes]:
    """JPEG or PNG bytes from a data URL. None when there is none; ValueError when it is not a picture."""
    if not data_url:
        return None
    head, _, body = str(data_url).partition(",")
    if head not in ("data:image/jpeg;base64", "data:image/png;base64") or len(body) > MAX_PICTURE_BYTES * 4 // 3 + 4:
        raise ValueError("The picture must be a JPEG or PNG under 8 MB")
    try:
        raw = base64.b64decode(body, validate=True)
    except binascii.Error as exc:
        raise ValueError("The picture could not be read") from exc
    if not raw.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        raise ValueError("The picture must be a JPEG or PNG")
    return raw


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def _numbers(live_dir: str | Path) -> List[int]:
    d = _dir(live_dir)
    return sorted(int(p.name) for p in d.iterdir() if p.name.isdigit() and p.is_dir()) if d.is_dir() else []


def create(live_dir: str | Path, *, text: str, anchor: Any = None, picture: Optional[bytes] = None, target_chat: str = "") -> Dict[str, Any]:
    """Store the comment and queue it for the connected agents."""
    text = str(text or "").strip()[:MAX_TEXT]
    if not text:
        raise ValueError("Write something first")
    n = (_numbers(live_dir) or [0])[-1] + 1
    while True:  # making the folder claims the number, even with two writers
        folder = _dir(live_dir) / str(n)
        try:
            folder.mkdir(parents=True)
            break
        except FileExistsError:
            n += 1
    if picture:
        (folder / ("picture.png" if picture.startswith(b"\x89PNG") else "picture.jpg")).write_bytes(picture)
    _write(folder / "comment.json", {
        "number": n, "text": text, "anchor": clean_anchor(anchor), "target_chat": str(target_chat or ""), "created_at_utc": _now(),
    })
    _queue(live_dir, n, text, target_chat)
    return load(live_dir, n) or {}


def _queue(live_dir: str | Path, n: int, text: str, target_chat: str) -> None:
    note_id = f"{int(time.time() * 1000)}_{secrets.token_hex(4)}"
    _write(Path(live_dir) / "steer" / f"{note_id}.json", {
        "id": note_id, "action": "comment", "comment": n, "message": text, "target_chat": str(target_chat or ""),
        "author": "user", "created_at_utc": _now(), "created_ts": time.time(), "status": "pending",
    })


def set_context(live_dir: str | Path, n: int, context: Dict[str, Any]) -> None:
    folder = _dir(live_dir) / str(int(n))
    if folder.is_dir():
        _write(folder / "context.json", context)


def add_event(live_dir: str | Path, n: int, *, author: str, text: str = "", status: str = "", kind: str = "reply") -> Dict[str, Any]:
    """Add a reply or a status change. `author` is "user" or the agent's name."""
    folder = _dir(live_dir) / str(int(n))
    if not (folder / "comment.json").is_file():
        raise ValueError(f"There is no comment #{n}")
    if status and status not in STATUSES:
        raise ValueError(f"Status must be one of {', '.join(STATUSES)}")
    if status == "resolved" and author != "user":
        raise ValueError("Only the user can resolve a comment. Use done")
    text = str(text or "").strip()[:MAX_TEXT]
    if not text and not status and kind == "reply":
        raise ValueError("Write something first")
    if author == "user" and text and not status:
        status = "open"  # the user has more to say, so it isn't finished
    _write(folder / "events" / f"{time.time_ns()}_{secrets.token_hex(3)}.json", {
        "kind": kind, "author": _line(author, 60) or "agent", "text": text, "status": status, "at_utc": _now(),
    })
    if author == "user" and text:
        _queue(live_dir, n, text, str(_read(folder / "comment.json").get("target_chat") or ""))
    return load(live_dir, n) or {}


def picture_path(live_dir: str | Path, n: int) -> Optional[Path]:
    folder = _dir(live_dir) / str(int(n))
    return next((p for p in (folder / "picture.jpg", folder / "picture.png") if p.is_file()), None)


def load(live_dir: str | Path, n: int) -> Optional[Dict[str, Any]]:
    folder = _dir(live_dir) / str(int(n))
    c = _read(folder / "comment.json")
    if not c:
        return None
    events = [_read(p) for p in sorted((folder / "events").glob("*.json"))] if (folder / "events").is_dir() else []
    c["context"] = _read(folder / "context.json")
    c["has_picture"] = picture_path(live_dir, n) is not None
    c["replies"] = [{k: e.get(k, "") for k in ("author", "text", "at_utc")} for e in events if e.get("kind") == "reply" and e.get("text")]
    c["seen_by"] = list(dict.fromkeys(e.get("author", "") for e in events if e.get("kind") == "seen"))
    c["status"] = next((e["status"] for e in reversed(events) if e.get("status")), "open")
    return c


def load_all(live_dir: str | Path) -> List[Dict[str, Any]]:
    return [c for c in (load(live_dir, n) for n in _numbers(live_dir)) if c]


# ---------------------------------------------------------------------------
# What the agent reads
# ---------------------------------------------------------------------------


def _command() -> str:
    exe = Path(sys.executable).with_name("env-comments.exe" if os.name == "nt" else "env-comments")
    return f'"{exe}"' if exe.is_file() else f'"{sys.executable}" -m env_core.comments'


def _xyz(v: Any) -> str:
    return "[" + ", ".join(f"{x:g}" for x in v) + "] mm"


def _say_mark(m: Dict[str, Any]) -> str:
    parts = ", ".join(m.get("parts") or [])
    say = f"{m['color']} {MARKS[m['tool']]}" + (f" \"{m['text']}\"" if m.get("text") else "")
    say += f" from {m['from']['body']} at {_xyz(m['from']['xyz_mm'])}" if m.get("from") else ""
    say += ((" pointing at " if m["tool"] == "arrow" else " " if MARKS[m["tool"]].endswith("around") else " on ") + parts if parts else f", next to {m['near']}" if m.get("near") else ", on empty space") + (f" at {_xyz(m['xyz_mm'])}" if m.get("xyz_mm") else "")
    where = "along" if m["tool"] in ("pen", "loop") else "corners"
    return say + (f", {where} " + " ".join(_xyz(p)[:-3] for p in m["path_mm"]) + " mm" if m.get("path_mm") else "")


def describe(c: Dict[str, Any], live_dir: str | Path) -> str:
    """One comment as plain text, with everything needed to find the spot in CAD."""
    a, x = c.get("anchor") or {}, c.get("context") or {}
    q, marks = a.get("about"), a.get("drawing") or []
    spot = "First mark's" if marks else "Clicked"
    out = [f"Comment #{c['number']} ({c['status']}) from the user on {'a finding' if q else 'a drawing over the 3D model' if marks else 'the 3D model'}:", *(f"> {ln}" for ln in c["text"].splitlines())]
    if q:
        what = {"check": f"check {q['id']} in Checks", "build": f"step {q['id']} in Build (rerun with env-build check)", "wiring": f"harness {q['id']} in Wiring"}[q["kind"]]
        out.append(f"About: {what}, \"{q['title']}\"")
        out.append(f"The finding says: {q['text']}")
    if a.get("body"):
        out.append(f"Part: {a['body']}")
    if x.get("part_file"):
        out.append(f"CAD file: {x['part_file']}, body {x['part_body']}" + (f" (placed in {x['assembly']})" if x.get("assembly") != x["part_file"] else ""))
    for f in (x.get("features") or [])[:4]:
        out.append(f"{spot} face: {x.get('surface') or 'face'}, made by feature {f.get('name')} (id {f.get('id')}, {f.get('type')})")
        dims = [f"{d['label']} = {d['value']}" + (f" (parameter {d['param']})" if d.get("param") else "") for d in f.get("dimensions") or []]
        if dims:
            out.append("Its dimensions: " + "; ".join(dims))
    if x.get("sure") is False:
        out.append("Not certain: several features share this face, and the ones named may not be the one that was meant. Check the picture.")
    if x.get("also_near"):
        out.append("Close to an edge shared with: " + ", ".join(str(f.get("name")) for f in x["also_near"]))
    if x.get("state") == "not_found":
        out.append(f"CAD feature not identified: {x.get('reason')}")
    elif not x and a.get("body"):
        out.append(f"The CAD feature is still being looked up. Run: {_command()} show {c['number']}")
    if a.get("xyz_mm"):
        out.append(f"{spot} point: {_xyz(a['xyz_mm'])} in the assembly" + (f", {_xyz(x['xyz_in_part_mm'])} in the part file" if x.get("xyz_in_part_mm") else ""))
    if marks:
        out.append("What they drew, and the parts under each mark:")
        out += [f"{i}. {_say_mark(m)}" for i, m in enumerate(marks, 1)]
    if a.get("result"):
        out.append(f"Result shown there: {a['result']['name']} {a['result']['value']:g} {a['result']['unit']}".rstrip())
    view = [f"view \"{a['scene_label']}\""] if a.get("scene_label") else []
    if a.get("step"):
        view.append(f"build step {a['step']['number']} \"{a['step']['title']}\"")
    if a.get("section"):
        s = a["section"]
        view.append("cut to screw" if s["axis"] == "screw" else f"section cut on {s['axis'].upper()} at {s['frac'] * 100:.0f}%")
    if a.get("measured_mm"):
        view.append(f"measured {a['measured_mm']:g} mm")
    if a.get("explode"):
        view.append(f"exploded {a['explode'] * 100:.0f}%")
    if a.get("hidden"):
        view.append(f"{a['hidden_count']} parts hidden ({', '.join(a['hidden'][:6])}{', …' if a['hidden_count'] > 6 else ''})")
    if view:
        out.append("On screen: " + "; ".join(view))
    pic = picture_path(live_dir, c["number"])
    if pic:
        out.append(f"{'The drawing. The words above only say where the marks are, so open it' if marks else 'Picture of what the user saw, clicked spot ringed. Open it'} before answering: {pic}")
    for r in c.get("replies") or []:
        out.append(f"{r['author']} replied: {_line(r['text'], 600)}")
    out.append(f'Answer with: {_command()} reply {c["number"]} "what you did"  (add --done when finished; the user then checks and resolves it)')
    return "\n".join(out)


def describe_note(live_dir: str | Path, note: Dict[str, Any], agent: str = "") -> Optional[str]:
    """Text for a queued comment note, and mark it seen. None if the note isn't a comment."""
    if note.get("action") != "comment":
        return None
    try:
        c = load(live_dir, int(note.get("comment") or 0))
        if c is None:
            return None
        if agent:
            add_event(live_dir, c["number"], author=agent, kind="seen")
        return describe(c, live_dir)
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    from env_core.agent_hooks import _consume_steer_notes, detect_hardware_workspace, resolve_project_live_dir

    ap = argparse.ArgumentParser(prog="env-comments", description="Comments the user left on the 3D model. Works with any AI agent.")
    ap.add_argument("--project", default=".", help="Project folder (default: here)")
    ap.add_argument("--agent", default=os.environ.get("VERIMENT_AGENT", "agent"), help="Name shown to the user")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="Unfinished comments, in full")
    p.add_argument("--all", action="store_true", help="Include done and resolved ones")
    p = sub.add_parser("show", help="One comment")
    p.add_argument("number", type=int)
    p = sub.add_parser("reply", help="Answer a comment")
    p.add_argument("number", type=int)
    p.add_argument("text")
    p.add_argument("--done", action="store_true", help="The work is finished and ready for the user to check")
    p = sub.add_parser("wait", help="Wait for the next comment and print it")
    p.add_argument("--timeout", type=float, default=540.0, help="Seconds (default 540)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    ws = detect_hardware_workspace(Path(args.project).resolve())
    live = resolve_project_live_dir(ws["project_root"] if ws else Path(args.project).resolve())
    try:
        if args.cmd == "list":
            found = [c for c in load_all(live) if args.all or c["status"] == "open"]
            print("\n\n".join(describe(c, live) for c in found) or "No open comments.")
        elif args.cmd == "show":
            c = load(live, args.number)
            if c is None:
                raise ValueError(f"There is no comment #{args.number}")
            print(describe(c, live))
        elif args.cmd == "reply":
            c = add_event(live, args.number, author=args.agent if args.agent != "user" else "agent", text=args.text, status="done" if args.done else "")
            print(f"Replied to #{args.number} ({c['status']}).")
        else:
            end = time.monotonic() + args.timeout
            while time.monotonic() < end:
                notes = _consume_steer_notes(live, conv_id="", host=args.agent)
                if notes:
                    print("\n\n".join(notes))
                    return 0
                time.sleep(1.0)
            print("No new comments.")
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
