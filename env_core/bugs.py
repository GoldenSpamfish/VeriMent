"""Something in Veriment is wrong: write it down, and get it fixed for everybody (`env-bug`).

A report is a small file in the user's Veriment folder. It holds what the person wrote, the Veriment version, the system and
any error the workbench showed. It never holds project files, and folder names are taken out, because the place it may end up
is public. Nothing is sent from here: the person sends it, or their agent opens a pull request after they said yes.

A fix works for the person who made it straight away. `env-bug use` puts it into the Veriment they use, on a branch called
`my-fixes`, and `env-bug update` brings in the newest Veriment and keeps their fixes. Nobody has to merge anything first.

`env-bug start` gives an agent its own copy of Veriment to fix it in, so the one in use isn't changed. The rules for agents
are in docs/FIXING_BUGS.md.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence
from urllib.parse import urlencode

from env_core.user_profile import GITHUB_REPO_URL

REPO = Path(__file__).resolve().parents[1]
GUIDE = "docs/FIXING_BUGS.md"
MINE = "my-fixes"  # the branch of the Veriment in use, once it has a fix of its own
_SEG = r"[^\s\\/\r\n\"'<>|,;:=?()]+(?: [^\s\\/\r\n\"'<>|,;:=?()]+)*"
_PATH_WIN_BS = re.compile(rf"(?:file://)?[A-Za-z]:(?:\\\\|\\)(?:{_SEG}(?:\\\\|\\))+([^\s\\/\r\n\"'<>|,;:=?()]+)")
_PATH_SLASH = re.compile(rf"(?:file://)?(?:/home/|/root/|/Users/|/mnt/|/tmp/|/private/|/var/folders/|[A-Za-z]:/)(?:{_SEG}/)*([^\s\\/\r\n\"'<>|,;:=?()]+)")
_PATH = re.compile(r"(?:file://)?(?:/home/|/root\b|/Users/|/mnt/|/tmp/|/private/|/var/folders/|[A-Za-z]:(?:\\\\|\\|/))[^\s\"'<>|,;)]*")
_SECRET = re.compile(r"\b(?:gh[pousr]_|github_pat_|sk-|xox[abpr]-|AKIA)[A-Za-z0-9_-]{8,}")
_BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{6,}", re.I)
_TOKEN_QS = re.compile(r"([?&](?:token|access_token|auth|key)=)[^&\s\"'<>]+", re.I)
_COOKIE_TOK = re.compile(r"\b(veriment_(?:wb_)?token=)[^\s;\"'<>]+", re.I)
_LOCAL_OR_LAN_URL = re.compile(
    r"https?://(?:"
    r"127\.0\.0\.1|localhost|\[::1\]"
    r"|10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")(?::\d+)?",
    re.I,
)
_LAN_IP = re.compile(
    r"(?<![\d.])(?:"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r")(?::\d+)?(?![\d.])"
)
_KEYS = ("what", "should", "tab", "browser")


def _home() -> Path:
    from env_core.live_viewer import resolve_veriment_home

    return resolve_veriment_home() / "bugs"


def _git(*a: str, cwd: Path = REPO) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)


def clean(text: Any, names: Sequence[str] = ()) -> str:
    """Take out folders, web addresses on this computer/LAN, keys/tokens and the project's name."""
    t = str(text or "").replace("\r", "").strip()
    t = _SECRET.sub("[key]", t)
    t = _BEARER.sub("Bearer [redacted]", t)
    t = _TOKEN_QS.sub(r"\1[redacted]", t)
    t = _COOKIE_TOK.sub(r"\1[redacted]", t)
    t = _LOCAL_OR_LAN_URL.sub("", t)
    t = _LAN_IP.sub("[host]", t)
    try:
        home_str = str(Path.home())
        for prefix in {home_str, home_str.replace("\\", "/")}:
            if prefix and len(prefix) > 3:
                t = re.sub(re.escape(prefix), "~", t, flags=re.I)
    except OSError:
        pass
    t = _PATH_WIN_BS.sub(lambda m: m.group(1) or "folder", t)
    t = _PATH_SLASH.sub(lambda m: m.group(1) or "folder", t)
    t = _PATH.sub(lambda m: re.split(r"[\\/]+", m.group(0).rstrip("\\/"))[-1] or "folder", t)
    t = re.sub(r"/api/project/[^/\s\"']+", "/api/project/x", t)
    for n in sorted({n for n in names if n and len(n) > 2}, key=len, reverse=True):
        t = re.sub(re.escape(n), "the project", t, flags=re.I)
    return t


def version() -> str:
    try:
        r = _git("log", "-1", "--format=%h, %cs")
        if r.returncode:
            return "unknown"
        return r.stdout.strip() + (", with local changes" if _git("status", "--porcelain", "-uno").stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def load_all() -> List[Dict[str, Any]]:
    out = []
    for p in _home().glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and p.stem.isdigit():
            out.append({**d, "number": int(p.stem)})
    return sorted(out, key=lambda d: d["number"])


def load(n: int) -> Dict[str, Any]:
    d = next((d for d in load_all() if d["number"] == int(n)), None)
    if d is None:
        raise ValueError(f"There is no report {n}")
    return d


def new(what: str, should: str = "", tab: str = "", browser: str = "", errors: Sequence[Any] = (), names: Sequence[str] = ()) -> Dict[str, Any]:
    """Write a report. `names` are words to take out of errors, such as the project's name. What the person typed keeps its words."""
    if not str(what or "").strip():
        raise ValueError("Say what went wrong")
    home = _home()
    home.mkdir(parents=True, exist_ok=True)
    d = {
        "what": clean(what)[:4000], "should": clean(should)[:2000], "tab": clean(tab, names)[:80], "browser": clean(browser)[:200],
        "errors": [clean(e, names)[:600] for e in list(errors)[-5:] if str(e or "").strip()],
        "version": version(), "system": f"{platform.system()} {platform.release()}, Python {platform.python_version()}", "when": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }
    n = max([b["number"] for b in load_all()] or [0]) + 1
    while True:
        try:
            with open(home / f"{n}.json", "x", encoding="utf-8") as f:
                json.dump(d, f, indent=1, ensure_ascii=False)
            return {**d, "number": n}
        except FileExistsError:
            n += 1


def details(b: Mapping[str, Any]) -> str:
    """The part nobody has to type."""
    rows = [("Veriment", b.get("version")), ("System", b.get("system")), ("Browser", b.get("browser")), ("Tab", b.get("tab"))]
    out = [f"{k}: {v}" for k, v in rows if v]
    return "\n".join(out + [f"Error: {e}" for e in b.get("errors") or []])


def text(b: Mapping[str, Any]) -> str:
    return f"{b['what']}\n\nWhat should have happened: {b.get('should') or 'not said'}\n\n{details(b)}"


def url(b: Mapping[str, Any]) -> str:
    """GitHub's form with the report filled in. The person reads it there and sends it."""
    what = clean(b["what"])
    right = clean(b.get("should") or "")
    det = clean(details(b))
    title = (what.splitlines()[0] if what else "Report")[:80]
    return f"{GITHUB_REPO_URL}/issues/new?" + urlencode({"template": "problem.yml", "title": title, "what": what[:2500], "right": right[:1200], "details": det[:1500]})


def ask(b: Mapping[str, Any]) -> str:
    """What the person's own agent is told."""
    return (f"Something in Veriment itself is wrong. Report {b['number']}:\n{text(b)}\n\n"
            f"Fix it by the rules in Veriment's {GUIDE} (env-bug guide prints them). Start with: env-bug start {b['number']}. "
            "Show me the fix. When I say yes, make it work here with env-bug use, and ask me separately about GitHub. It is public, so nothing from my project goes in.")


def start(n: int, source: str = GITHUB_REPO_URL + ".git", into: Optional[Path] = None) -> Dict[str, str]:
    """A separate copy of the newest Veriment on its own branch, so the one in use isn't changed."""
    b = load(n)
    if _git("rev-parse", "--git-dir").returncode:
        raise ValueError(f"This Veriment wasn't installed with git, so it can't be fixed here. Send the report instead: env-bug send {n}")
    slug = "-".join(re.findall(r"[a-z0-9]+", b["what"].lower())[:6])[:40].strip("-") or "report"
    branch = f"fix/{slug}-{n}"
    to = Path(into) if into else REPO.parent / "veriment-fixes" / f"{slug}-{n}"
    if to.exists():
        return {"folder": str(to), "branch": branch, "new": ""}
    r = _git("fetch", "--quiet", source, "main")
    if r.returncode:
        raise ValueError(f"Couldn't get the newest Veriment: {r.stderr.strip()[-300:]}")
    to.parent.mkdir(parents=True, exist_ok=True)
    r = _git("worktree", "add", "--quiet", "-b", branch, str(to), "FETCH_HEAD")
    if r.returncode:
        raise ValueError(f"Couldn't make a copy to work in: {r.stderr.strip()[-300:]}")
    return {"folder": str(to), "branch": branch, "new": "yes"}


def _named(n: int) -> str:
    b = next((x for x in _git("branch", "--list", "fix/*", "--format=%(refname:short)").stdout.split() if x.endswith(f"-{int(n)}")), "")
    if not b:
        raise ValueError(f"There is no fix for report {n} yet. Begin one with: env-bug start {n}")
    return b


def _ready() -> str:
    """The branch in use, if nothing in it is half done."""
    if _git("rev-parse", "--git-dir").returncode:
        raise ValueError("This Veriment wasn't installed with git, so it can't take a fix. Install it with git clone")
    if _git("status", "--porcelain", "-uno").stdout.strip():
        raise ValueError("The Veriment in use has changes that aren't committed. Commit them or put them away first")
    return _git("branch", "--show-current").stdout.strip()


def _join(ref: str, say: str) -> None:
    """Merge into the Veriment in use, or leave it exactly as it was."""
    who = [] if _git("config", "user.email").stdout.strip() else ["-c", "user.name=Veriment", "-c", "user.email=veriment@localhost"]
    r = _git(*who, "merge", "--no-ff", "--no-edit", "-m", say, ref)
    if r.returncode:
        files = _git("diff", "--name-only", "--diff-filter=U").stdout.split()
        _git("merge", "--abort")
        raise ValueError(f"It changes the same lines as something you have, in {', '.join(files) or 'some files'}. Nothing was changed. Ask your AI to combine them")


def use(n: int) -> Dict[str, Any]:
    """Put a fix into the Veriment this person uses. Nothing goes to GitHub."""
    branch, was = _named(n), _ready()
    at = next((l.split(" ", 1)[1] for w in _git("worktree", "list", "--porcelain").stdout.split("\n\n") if f"branch refs/heads/{branch}" in w for l in w.splitlines() if l.startswith("worktree ")), "")
    if at and _git("status", "--porcelain", cwd=Path(at)).stdout.strip():
        raise ValueError(f"The fix in {at} isn't committed yet")
    if not _git("merge-base", "--is-ancestor", branch, "HEAD").returncode:
        return {"branch": was, "new": False, "install": False}
    if was != MINE:
        r = _git("switch", MINE) if not _git("rev-parse", "--verify", "--quiet", f"refs/heads/{MINE}").returncode else _git("switch", "-c", MINE)
        if r.returncode:
            raise ValueError(f"Couldn't change to the {MINE} branch: {r.stderr.strip()[-300:]}")
    old = _git("rev-parse", "HEAD").stdout.strip()
    try:
        _join(branch, f"Use my fix for report {int(n)}")
    except ValueError:
        if was and was != MINE:
            _git("switch", was)
        raise
    return {"branch": MINE, "new": True, "install": bool(_git("diff", "--name-only", old, "HEAD", "--", "pyproject.toml").stdout.strip())}


def undo(n: int) -> None:
    """Take a fix back out of the Veriment in use. The fix itself stays on its own branch."""
    _ready()
    c = _git("log", "--merges", "--format=%H", f"--grep=^Use my fix for report {int(n)}$", "-1").stdout.strip()
    if not c:
        raise ValueError(f"The fix for report {n} isn't in use")
    who = [] if _git("config", "user.email").stdout.strip() else ["-c", "user.name=Veriment", "-c", "user.email=veriment@localhost"]
    if _git(*who, "revert", "--no-edit", "-m", "1", c).returncode:
        _git("revert", "--abort")
        raise ValueError("Something newer builds on that fix, so it can't simply be taken out. Nothing was changed")


def update(source: str = GITHUB_REPO_URL + ".git") -> Dict[str, Any]:
    """The newest Veriment, with this person's own fixes kept."""
    was = _ready()
    r = _git("fetch", "--quiet", source, "main")
    if r.returncode:
        raise ValueError(f"Couldn't get the newest Veriment: {r.stderr.strip()[-300:]}")
    old = _git("rev-parse", "HEAD").stdout.strip()
    if not _git("merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD").returncode:
        return {"branch": was, "new": False, "install": False}
    if _git("merge", "--ff-only", "--quiet", "FETCH_HEAD").returncode:
        _join("FETCH_HEAD", "Newest Veriment, with my fixes")
    return {"branch": was, "new": True, "install": bool(_git("diff", "--name-only", old, "HEAD", "--", "pyproject.toml").stdout.strip())}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-bug", description="Something in Veriment is wrong: write it down, and get it fixed for everybody.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new", help="Write a report. Nothing is sent")
    p.add_argument("what", help="what happened")
    p.add_argument("--should", default="", help="what should have happened, and how you know")
    p.add_argument("--error", action="append", default=[], help="an error message. Repeat for more")
    sub.add_parser("list", help="Reports on this computer")
    for name, about in (("show", "One report"), ("send", "A link to GitHub's form, filled in for the person to send"), ("start", "A separate copy of Veriment to fix it in"), ("use", "Put your fix into the Veriment you use. Nobody has to merge it"), ("undo", "Take your fix back out")):
        sub.add_parser(name, help=about).add_argument("number", type=int)
    sub.add_parser("update", help="Get the newest Veriment and keep your own fixes")
    sub.add_parser("guide", help="The rules for fixing one")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if a.cmd == "new":
            b = new(a.what, a.should, errors=a.error)
            print(f"Report {b['number']} written. Nothing was sent.\n  Fix it:  env-bug start {b['number']}\n  Send it: env-bug send {b['number']}")
        elif a.cmd == "list":
            print("\n".join(f"{b['number']:3}  {b['when']}  {b['what'].splitlines()[0][:90]}" for b in load_all()) or "No reports.")
        elif a.cmd == "show":
            print(text(load(a.number)))
        elif a.cmd == "send":
            print(f"Give this link to the person. They read the form and send it themselves. It is public.\n{url(load(a.number))}")
        elif a.cmd == "guide":
            print((REPO / GUIDE).read_text(encoding="utf-8"))
        elif a.cmd in ("use", "update"):
            s = use(a.number) if a.cmd == "use" else update()
            print(("Your fix is in use." if a.cmd == "use" else "You have the newest Veriment, with your own fixes kept.") if s["new"] else "Already in use." if a.cmd == "use" else "You already have the newest.")
            if s["install"]:
                print("Run pip install -e . in Veriment's folder, because its commands or packages changed.")
            if s["new"]:
                print("Restart the workbench to see it.")
        elif a.cmd == "undo":
            undo(a.number)
            print("Taken out. The fix is still on its own branch. Restart the workbench.")
        else:
            s = start(a.number)
            print(f"{'Made' if s['new'] else 'Already there'}: {s['folder']}  (branch {s['branch']})\nWork only in that folder, and run its tests from there: python -m pytest -q tests\nWhen it works and the person says yes: env-bug use {a.number}\nRules: env-bug guide")
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
