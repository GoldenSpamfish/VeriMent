"""A copy of the workbench that needs no server: a folder with one page to open, host anywhere, or hand to Claude (`env-snapshot`).

    env-snapshot MyProject --out page          # everything
    env-snapshot Drone Cell --out page         # several projects in one page. The menu at the top switches between them
    env-snapshot MyProject --out page --lite   # the model, wiring, build plan and views, without the long reports

Everything works except saving: turning parts, wiring, build steps, checks and version comparisons. In a chat with no desktop
app this is how a person sees the project. The page asks the usual questions and gets answers from files saved here, so it
is always the same workbench. It holds the whole project, so treat the folder like the project itself.
"""

from __future__ import annotations

import argparse
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote
import urllib.request

HERE = Path(__file__).resolve().parent
SCRIPTS = ("three_viewer.min.js", "draw.js", "comments.js", "views.js", "routes.js", "method.js", "wait.js", "labels.js", "board.js", "diff3d.js", "dimensions.js", "modes.js", "plan.js", "bugs.js", "motion.js", "inspect.js", "build3d.js", "play.js", "art.js", "tools3d.js", "guide_markdown.js")
SHIM = """<script>
/* A copy without a server: answers the workbench's questions from saved files. */
{
window.__VERIMENT_SNAPSHOT__=true;
const FILES=__FILES__;const MODELS=__MODEL__;
const real=window.fetch.bind(window);
const reply=(o,s=200)=>new Response(JSON.stringify(o),{status:s,headers:{'Content-Type':'application/json'}});
let t=0;
const notice=()=>{const n=document.getElementById('snapNote');if(!n)return;n.style.opacity=1;n.textContent='This is a copy to look at. Saving needs the real workbench.';clearTimeout(t);t=setTimeout(()=>{n.style.opacity=0;},6000);};
const ticks={};
/* Count a large download as it comes in, so the page can say how long is left. */
let small=null; // the short answers, kept together in one file
const SIZE=__SIZES__;const loads=window.__VERIMENT_LOADS__={};
const counted=async(f,u)=>{
  const r=await real(f);if(!(SIZE[f]>300000)||!r.body||!r.ok)return r;
  const v=/cad_diff.*[?&]a=([^&]+)&b=([^&]+)/.exec(u);
  const d=loads[f]={key:v?'diff:'+v[1]+':'+v[2]:u.includes('/assembly')?'plan':u.endsWith('/scene')?'model':f,size:SIZE[f],got:0,t:performance.now(),done:false};
  return new Response(r.body.pipeThrough(new TransformStream({transform(c,q){d.got+=c.length;q.enqueue(c);},flush(){d.done=true;}})),{status:r.status,headers:r.headers});
};
window.fetch=async(u,o={})=>{
  u=String(u&&u.url||u).replace('&peek=1','');
  if(!u.startsWith('/api/'))return real(u,o);
  const T=window.__VERIMENT_TRY__,id=T&&u.match('^/api/project/([^/]+)/');
  if(id){const r=await T(u,(o.method||'GET')!=='GET'?JSON.parse(o.body||'{}'):null,k=>real(FILES[`/api/project/${id[1]}/${k}`]).then(x=>x.json()));if(r!==undefined)return reply(r,r.status||200);}
  if((o.method||'GET')!=='GET'){
    if(u.endsWith('/progress')){const b=JSON.parse(o.body);const p=u.split('/')[3];const all=ticks[p]||(ticks[p]={});const g=all[b.guide]||(all[b.guide]={});if(b.done)g[b.step]=true;else delete g[b.step];return reply({progress:all});}
    if(!u.endsWith('/locate'))notice();
    return reply({error:'snapshot'},503);
  }
  if(u.endsWith('/progress'))return reply({progress:ticks[u.split('/')[3]]||{}});
  const bare=u.split('?')[0];const MODEL=MODELS[decodeURIComponent(bare.split('/')[3]||'')]||'';
  const f=u.includes('/cad_diff')?FILES[u]:FILES[u]||FILES[bare+'?model='+MODEL]||FILES[bare+'?model=']||FILES[bare];
  if(f&&f[0]==='#'){small=small||real('data/small.json').then((r)=>r.json());const s=(await small)[f.slice(1)];return new Response(s,{headers:{'Content-Type':'application/json'}});}
  return f?counted(f,u):reply({error:u.includes('/cad_diff')?'This pair isn’t in the copy. The live workbench can compare any two.':'not in this copy'},404);
};
}
</script>"""
NOTE = '<div id="snapNote" role="status" style="position:fixed;right:12px;bottom:46px;z-index:9;max-width:min(420px,60vw);background:var(--glass);color:var(--ink2);border:1px solid var(--line);border-radius:8px;padding:5px 12px;font:13px/1.4 system-ui,sans-serif;pointer-events:none;transition:opacity .6s">__TEXT__</div><script>setTimeout(()=>{document.getElementById("snapNote").style.opacity=0},12000)</script>'
SMALL = 400_000  # bytes
LEAK = re.compile(r"(?:/home/|/root/|/Users/|[A-Za-z]:(?:\\\\|\\|/)(?:Users|Code|Projects|Work|Repos|home)(?:\\\\|\\|/))[^\s\"'<>:]*")


class _Ask:
    def __init__(self, port: int) -> None:
        self.at = f"http://127.0.0.1:{port}"

    def raw(self, u: str, body: Optional[bytes] = None) -> bytes:
        q = urllib.request.Request(self.at + u, data=body, headers={"Origin": self.at, "Content-Type": "application/json"} if body is not None else {})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=300) as r:
            return r.read()

    def ready(self, u: str, what: str, limit: float = 900.0) -> bytes:
        """Some answers are worked out in the background. Wait for them."""
        end = time.time() + limit
        while True:
            b = self.raw(u)
            if b'"working"' not in b[:60] and b'"thinking"' not in b[:400]:
                return b
            if time.time() > end:
                raise TimeoutError(f"{what} took too long")
            time.sleep(1.0)


def export(project: Path | Sequence[Path], out: Path, *, lite: bool = False, versions: int = 12, note: str = "", tryout: bool = False, say: Any = print, few: bool = False) -> Dict[str, Any]:
    """Write the folder. Returns the file count and size."""
    from env_core.live_viewer import register_project
    from env_core.workbench_server import start_workbench_server

    every = [Path(p).resolve() for p in ([project] if isinstance(project, (str, Path)) else project)]
    ids = [register_project(p)["id"] for p in every]
    if len(set(ids)) != len(ids):
        raise RuntimeError("The same project is in the list twice")
    if tryout and len(ids) > 1:
        raise RuntimeError("--try takes one project")
    h = start_workbench_server(port=18700 + os.getpid() % 200, write_lock=False, background=True)
    try:
        return _export(_Ask(h.port), list(zip(every, ids)), Path(out).resolve(), lite, versions, note or ("Try things. It all resets when you reload." if tryout else "A copy to look at. Nothing here changes the project."), say, few, tryout)
    finally:
        h.stop()


def _export(ask: _Ask, projects: Sequence[tuple[Path, str]], out: Path, lite: bool, versions: int, note: str, say: Any, few: bool = False, tryout: bool = False) -> Dict[str, Any]:
    if out.exists():
        if any(out.iterdir()) and not (out / "assets" / "modes.js").is_file():
            raise FileExistsError(f"{out} already has other files in it")
        shutil.rmtree(out)
    for d in ("assets", "data", "docs", "img"):
        (out / d).mkdir(parents=True)
    files: Dict[str, str] = {}
    models: Dict[str, str] = {}
    entries = []
    for project, pid in projects:
        if len(projects) > 1:
            say(f"{project.name}:")
        models[pid], entry = _one(ask, project, pid, out, f"{re.sub(r'[^A-Za-z0-9_-]+', '-', pid)}/" if len(projects) > 1 else "", lite, versions, say, files)
        entries.append(entry)
    (out / "data" / "api-projects.json").write_text(json.dumps({"projects": entries}), encoding="utf-8")
    files["/api/projects"] = "data/api-projects.json"
    for s in SCRIPTS:
        shutil.copy(HERE / "assets" / s, out / "assets" / s)
    page = (HERE / "workbench.html").read_text(encoding="utf-8").replace("'/assets/", "'assets/")
    old = "`/api/project/${U(pid)}/doc_image/${q.map("
    if old not in page:
        raise RuntimeError("workbench.html changed how it finds guide pictures. Update snapshot.py")
    if few and not tryout:  # the page to try reads its files by name
        small = {}
        to_unlink: set[Path] = set()
        for u, n in list(files.items()):
            p = out / n
            if n in small:
                files[u] = "#" + n
                continue
            if p.is_file() and p.stat().st_size < SMALL:
                small[n], files[u] = p.read_text(encoding="utf-8"), "#" + n
                to_unlink.add(p)
        for p in to_unlink:
            p.unlink(missing_ok=True)
        (out / "data" / "small.json").write_text(json.dumps(small, separators=(",", ":")), encoding="utf-8")
    shim = ('<script src="assets/tryout.js"></script>' if tryout else "") + SHIM
    if tryout:
        shutil.copy(HERE / "assets" / "tryout.js", out / "assets" / "tryout.js")
    for k, v in (("__FILES__", files), ("__MODEL__", models), ("__SIZES__", {n: (out / n).stat().st_size for n in files.values() if n[0] != "#"})):
        shim = shim.replace(k, json.dumps(v))
    page = page.replace(old, "`img/${q.slice(-1).map(" if len(projects) == 1 else "`img/${pid.replace(/[^A-Za-z0-9_-]+/g,'-')}/${q.slice(-1).map(").replace("<head>", "<head>" + shim, 1)
    at = page.rindex("</body>")
    (out / "index.html").write_text(page[:at] + NOTE.replace("__TEXT__", html.escape(note)) + page[at:], encoding="utf-8")
    left = sorted({m.group(0) for f in out.rglob("*") if f.suffix in (".json", ".html") for m in LEAK.finditer(f.read_text(encoding="utf-8", errors="replace"))})
    if left:
        raise RuntimeError(f"Private folder names are still in the copy: {left[:3]}")
    every = [f for f in out.rglob("*") if f.is_file()]
    return {"files": len(every), "mb": round(sum(f.stat().st_size for f in every) / 1e6, 1), "index": str(out / "index.html"), "id": projects[0][1]}


def _one(ask: _Ask, project: Path, pid: str, out: Path, sub: str, lite: bool, versions: int, say: Any, files: Dict[str, str]) -> tuple[str, Dict[str, Any]]:
    """Save one project's answers under `sub`, and add them to `files`. Returns its model and its line in the project menu."""
    from env_core import blockouts, cad_model

    P = f"/api/project/{pid}"
    got: Dict[str, str] = {}
    models = cad_model.find_models(project)
    mid = models[0]["id"] if models else ""
    for i in [mid] * bool(mid) + [m["id"] for m in blockouts.models(project)]:
        if b'"ready"' not in ask.raw(f"{P}/model/{i}"):
            say("Drawing the 3D model. The first time takes a minute or two." if i == mid else f"Drawing {i.replace('cad_blockout_', '')}")
            ask.raw(f"{P}/model/{i}/build", b"{}")
            for _ in range(600):
                s = json.loads(ask.raw(f"{P}/model/{i}"))
                if s["state"] == "ready":
                    break
                if s["state"] == "error":
                    raise RuntimeError(f"The 3D model couldn't be drawn: {s.get('error')}")
                time.sleep(1.0)
        got[f"{P}/model/{i}"] = ask.raw(f"{P}/model/{i}").decode()
        got[f"{P}/model/{i}/scene"] = ask.raw(f"{P}/model/{i}/scene").decode()
    for u in ("/overview", "/specs", "/build", "/edits", "/comments", "/heartbeat", "/sync", "/changes", "/views", "/cad_tree", "/make", "/folders", "/goals", "/blockouts"):
        got[P + u] = ask.raw(P + u).decode()
    for f in (f for r in json.loads(got[P + "/make"]).get("parts") or [] for f in r.get("files") or [] if f.endswith(".svg")):
        got[f"{P}/make_file/{f}"] = ask.raw(f"{P}/make_file/{quote(f)}").decode()
    make = json.loads(got[P + "/make"])
    ship = [f for r in make.get("parts") or [] if r["kind"] in ("cnc", "sheet") for f in r.get("files") or [] if not f.endswith(".svg")] + [make[k] for k in ("wire_pdf", "wire_csv") if make.get(k)]
    ship += [f for b in make.get("boards") or [] for f in b.get("files") or [] if f.endswith((".zip", ".csv"))]
    make["shipped"], make["shipped_in"] = [], "make/" + sub
    for f in ship:  # real files for the page's buttons, as long as they're small
        data = ask.raw(f"{P}/make_file/{quote(f)}")
        if len(data) < 400_000:
            to = out / "make" / (sub + f)
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(data)
            make["shipped"].append(f)
    make["buying"] = {**make.get("buying", {}), "prefer": []}  # the shops somebody likes are theirs
    got[P + "/make"] = json.dumps(make)
    for u in ("/tree", "/checks", "/wiring"):
        got[f"{P}{u}?model="] = ask.raw(f"{P}{u}?model={mid}").decode()
    if mid:
        got[f"{P}/motion?model={mid}"] = ask.raw(f"{P}/motion?model={mid}").decode()
        for style in ("",) if lite else ("", "power", "hand", "shop", "robot"):
            got[f"{P}/assembly?model={mid}&style={style}"] = ask.ready(f"{P}/assembly?model={mid}&style={style}", "The build plan").decode()
        tree = json.loads(got[P + "/cad_tree"])["commits"]
        cad = [c for c in tree if c["cad"] or len(c["from"]) > 1][:versions]
        pairs = [(c["from"][0], c["id"]) for c in cad if c["from"]] + [(c["id"], "now") for c in cad if c["cad"] and not lite]
        for a, b in pairs:
            u = f"{P}/cad_diff?model={mid}&a={a}&b={b}"
            say(f"Comparing {a} with {b}")
            got[u] = ask.ready(u, "Drawing an older version").decode()
    for s in (json.loads(got[P + "/overview"]).get("live") or {}).get("scenes") or []:
        if s["scene_id"] != mid:
            got[f"{P}/scene/{s['scene_id']}"] = ask.raw(f"{P}/scene/{quote(s['scene_id'])}").decode()
    entry = next(p for p in json.loads(ask.raw("/api/projects"))["projects"] if p["id"] == pid)
    entry = {**entry, "root": entry["name"], "live_dir": "", "domain": "" if entry.get("domain") == "general" else entry.get("domain", "")}
    sync = json.loads(got[P + "/sync"])
    got[P + "/sync"] = json.dumps({**sync, "me": {"who": "You", "computer": "this page"}})

    for d in ("vimg", "docs", "img", "data"):
        (out / d / sub).mkdir(parents=True, exist_ok=True)
    for u in set(re.findall(r'"(/api/project/[^"]+/view_image/[^"]+)"', got[P + "/views"])):
        (out / "vimg" / sub / u.rsplit("/", 1)[1]).write_bytes(ask.raw(u))
    for b in json.loads(got[P + "/blockouts"])["options"]:
        if b["picture_url"]:
            (out / "vimg" / sub / f"blockout-{b['id']}").write_bytes(ask.raw(b["picture_url"]))
    pages = {}
    for v in json.loads(got[P + "/views"])["views"]:
        if v.get("board_url"):
            say(f"Reading {v['title']}")
            b = json.loads(ask.raw(P + v["board_url"]))
            b.pop("step_url", None)
            got[P + v["board_url"]] = json.dumps(b, separators=(",", ":"))
        if v.get("play_url"):
            got[P + v["play_url"]] = ask.raw(P + v["play_url"]).decode()
        if v.get("page_url"):
            pages[f"view-{v['id']}.html"] = v["page_url"]
    for u in {} if lite else {u for t in got.values() for u in re.findall(r'"(/api/project/[^"]+/raw_html/[^"]+)"', t)}:
        pages[u.rsplit("/", 1)[1] + ".html"] = u
    for name, u in pages.items():
        t = ask.raw(u).decode("utf-8", "replace")
        for m in set(re.findall(r'(?:src|href)="assets/([^"/]+\.(?:png|jpg|webp|json))"', t)):
            f = next(iter(project.glob(f"reports/**/assets/{m}")), None)
            if f:
                (out / "docs" / sub / "assets").mkdir(parents=True, exist_ok=True)
                shutil.copy(f, out / "docs" / sub / "assets" / m)
        (out / "docs" / sub / name).write_text(_clean(t, project), encoding="utf-8")
    guides = json.loads(got[P + "/build"]).get("markdown_guides") or []
    for g in guides[:1]:
        for m in set(re.findall(r"!\[[^\]]*\]\(([^)]+)\)", g.get("content") or "")):
            try:
                (out / "img" / sub / Path(m).name).write_bytes(ask.raw(f"{P}/doc_image/{quote(m)}"))
            except OSError:
                continue

    for i, (u, t) in enumerate(sorted(got.items())):
        t = re.sub(r'/api/project/[^"/]+/view_image/(?:[^"/]+/)*([^"/]+)', rf"vimg/{sub}\1", _clean(t, project))
        t = re.sub(r'/api/project/[^"/]+/view_page/([^"]+)', rf"docs/{sub}view-\1.html", t)
        t = re.sub(r'/api/project/[^"/]+/(?:raw_html|canvas2d)/([^"]+)', rf"docs/{sub}\1.html", t)
        t = re.sub(r'/api/project/[^"/]+/blockout_image/([^"/]+)', rf"vimg/{sub}blockout-\1", t)
        name = "data/" + sub + (re.sub(r"[^a-z0-9]+", "-", u.replace(P, "").lower()).strip("-") or f"r{i}") + ".json"
        (out / name).write_text(t, encoding="utf-8")
        files[u] = name
    return mid, entry


def _clean(t: str, project: Path) -> str:
    """Folder names on this computer are nobody's business."""
    home = Path.home().resolve()
    proj_res = Path(project).resolve()
    pairs = [
        (str(proj_res), proj_res.name),
        (str(proj_res).replace("\\", "\\\\"), proj_res.name),
        (proj_res.as_posix(), proj_res.name),
        (str(project), project.name),
        (str(project).replace("\\", "\\\\"), project.name),
        (project.as_posix(), project.name),
        (str(home), "~"),
        (str(home).replace("\\", "\\\\"), "~"),
        (home.as_posix(), "~"),
    ]
    for root_s, short in pairs:
        if root_s:
            t = t.replace(root_s, short)
    return LEAK.sub(lambda m: re.split(r"[\\/]+", m.group(0).rstrip("\\/"))[-1], t)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-snapshot", description="A copy of the workbench that opens without a server.")
    ap.add_argument("project", nargs="*", default=["."], help="one project folder, or several for one page")
    ap.add_argument("--out", default="workbench-page")
    ap.add_argument("--lite", action="store_true", help="leave out the long reports and the other tool styles")
    ap.add_argument("--few-files", action="store_true", help="keep the short answers in one file, for places that take files one by one")
    ap.add_argument("--versions", type=int, default=12, help="how many CAD versions can be compared (default 12)")
    ap.add_argument("--note", default="", help="the line shown when it opens")
    ap.add_argument("--try", dest="tryout", action="store_true", help="Requirements, blockouts and folders can be changed in the page. Nothing is kept")
    a = ap.parse_args(argv)
    try:
        r = export([Path(p) for p in a.project], Path(a.out), lite=a.lite, versions=a.versions, note=a.note, few=a.few_files, tryout=a.tryout)
    except (RuntimeError, OSError, TimeoutError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    from env_core import requirement_checks

    for q in a.project:
        for p in requirement_checks.problems(Path(q)):
            print(f"fix: {f'{Path(q).name}: ' if len(a.project) > 1 else ''}{p}", file=sys.stderr)
    from env_core import project_git

    for top in {project_git.repo_of(Path(q)) for q in a.project} - {None}:
        n = len((project_git._git(top, "status", "--porcelain") or "").splitlines())
        if n:
            print(f"note: {top.name} has {n} changed files that aren't in a version yet. Commit them", file=sys.stderr)
    print(f"{r['files']} files, {r['mb']} MB. Open {r['index']} through a web server, or hand the folder to Claude to show as a page.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
