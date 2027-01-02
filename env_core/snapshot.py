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
from concurrent.futures import ThreadPoolExecutor
import hashlib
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
SCRIPTS = ("three_viewer.min.js", "draw.js", "comments.js", "views.js", "routes.js", "method.js", "wait.js", "labels.js", "board.js", "diff3d.js", "dimensions.js", "modes.js", "plan.js", "bugs.js", "motion.js", "inspect.js", "build3d.js", "soft.js", "play.js", "art.js", "tools3d.js", "guide_markdown.js")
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
const pull=async(f,d)=>{ // a download that stops halfway is asked for again, so nobody waits for ever
  for(let k=1;;k++){
    const c=new AbortController();let w=0;const feed=()=>{clearTimeout(w);w=setTimeout(()=>c.abort(),15000*k);};
    try{feed();const r=await real(f,{signal:c.signal});if(!r.ok||!r.body)return r;const q=r.body.getReader(),all=[];if(d){d.got=0;d.t=performance.now();}
      for(;;){const x=await q.read();if(x.done)break;feed();all.push(x.value);if(d)d.got+=x.value.length;}
      if(d)d.done=true;return new Response(new Blob(all),{status:r.status,headers:{'Content-Type':'application/json'}});
    }catch(e){if(k>2){if(d)d.done=true;return reply({error:'The download stopped. Reload the page to try again.'},504);}}finally{clearTimeout(w);}
  }
};
const counted=(f,u)=>{
  if(!(SIZE[f]>300000))return pull(f);
  const v=/cad_diff.*[?&]a=([^&]+)&b=([^&]+)/.exec(u);
  return pull(f,loads[f]={key:v?'diff:'+v[1]+':'+v[2]:u.includes('/assembly')?'plan':u.endsWith('/scene')?'model':u.includes('/board/')?'board':f,size:SIZE[f],got:0,t:performance.now(),done:false});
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
  if(f&&f[0]==='#'){small=small||pull('data/small.json').then((r)=>r.json());const s=(await small)[f.slice(1)];return new Response(s,{headers:{'Content-Type':'application/json'}});}
  return f?counted(f,u):reply({error:u.includes('/cad_diff')?'This pair isn’t in the copy. The live workbench can compare any two.':u.includes('/assembly')?'This copy only has the plan for your own tools. The live workbench checks every kit.':'not in this copy'},404);
};
}
</script>"""
NOTE = '<div id="snapNote" role="status" style="position:fixed;right:12px;bottom:46px;z-index:9;max-width:min(420px,60vw);background:var(--glass);color:var(--ink2);border:1px solid var(--line);border-radius:8px;padding:5px 12px;font:13px/1.4 system-ui,sans-serif;pointer-events:none;transition:opacity .6s">__TEXT__</div><script>setTimeout(()=>{document.getElementById("snapNote").style.opacity=0},12000)</script>'
SMALL = 400_000  # bytes
SKIP = {"__pycache__", "node_modules", "venv"}
LEAK = re.compile(r"(?:/home/|/root/|/Users/|[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/))[^\s\"'<>:]*")


class _Ask:
    def __init__(self, port: int) -> None:
        self.at = f"http://127.0.0.1:{port}"

    def raw(self, u: str, body: Optional[bytes] = None) -> bytes:
        q = urllib.request.Request(self.at + u, data=body, headers={"Origin": self.at, "Content-Type": "application/json"} if body is not None else {})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=300) as r:
            return r.read()

    def ready(self, u: str, what: str, limit: float = 900.0) -> bytes:
        """Some answers are worked out in the background. Wait for them."""
        end, nap = time.time() + limit, 0.05
        while True:
            b = self.raw(u)
            if b'"working"' not in b[:60] and b'"thinking"' not in b[:400]:
                return b
            if time.time() > end:
                raise TimeoutError(f"{what} took too long")
            time.sleep(nap)
            nap = min(1.0, nap * 1.5)


def export(project: Path | Sequence[Path], out: Path, *, lite: bool = False, versions: int = 12, note: str = "", tryout: bool = False, say: Any = print, few: bool = False, fresh: bool = False, every_tool: bool = False) -> Dict[str, Any]:
    """Write the folder. Returns the file count and size. Projects that haven't changed since last time are taken from then, unless `fresh`."""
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
        return _export(_Ask(h.port), list(zip(every, ids)), Path(out).resolve(), lite, versions, note or ("Try things. It all resets when you reload." if tryout else "A copy to look at. Nothing here changes the project."), say, few, tryout, fresh, every_tool)
    finally:
        h.stop()


def _export(ask: _Ask, projects: Sequence[tuple[Path, str]], out: Path, lite: bool, versions: int, note: str, say: Any, few: bool = False, tryout: bool = False, fresh: bool = False, every_tool: bool = False) -> Dict[str, Any]:
    if out.exists():
        if any(out.iterdir()) and not (out / "assets" / "modes.js").is_file():
            raise FileExistsError(f"{out} already has other files in it")
        shutil.rmtree(out)
    for d in ("assets", "data", "docs", "img"):
        (out / d).mkdir(parents=True)
    files: Dict[str, str] = {}
    models: Dict[str, str] = {}
    entries = []
    many = len(projects) > 1

    def one(q: tuple[Path, str]) -> tuple[str, Dict[str, Any], Dict[str, str]]:
        project, pid = q
        sub = f"{re.sub(r'[^A-Za-z0-9_-]+', '-', pid)}/" if many else ""
        tell = (lambda s: say(f"{project.name}: {s}")) if many else say
        return _kept(ask, project, pid, out, sub, lite, versions, tell, fresh or tryout, every_tool or tryout)

    with ThreadPoolExecutor(max(1, min(4, os.cpu_count() or 1))) as ex:  # most of the time goes to SolidCraft, in its own process
        for (_, pid), (mid, entry, got) in zip(projects, ex.map(one, projects)):
            models[pid] = mid
            entries.append(entry)
            files.update(got)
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
        for u, n in files.items():
            if (out / n).stat().st_size < SMALL:
                small[n], files[u] = (out / n).read_text(encoding="utf-8"), "#" + n
                (out / n).unlink()
        (out / "data" / "small.json").write_text(json.dumps(small, separators=(",", ":")), encoding="utf-8")
    shim = ('<script src="assets/tryout.js"></script>' if tryout else "") + SHIM
    if tryout:
        shutil.copy(HERE / "assets" / "tryout.js", out / "assets" / "tryout.js")
    for k, v in (("__FILES__", files), ("__MODEL__", models), ("__SIZES__", {n: (out / n).stat().st_size for n in files.values() if n[0] != "#"})):
        shim = shim.replace(k, json.dumps(v))
    page = page.replace(old, "`img/${q.slice(-1).map(" if len(projects) == 1 else "`img/${pid.replace(/[^A-Za-z0-9_-]+/g,'-')}/${q.slice(-1).map(").replace("<head>", "<head>" + shim, 1)
    at = page.rindex("</body>")
    (out / "index.html").write_text(page[:at] + NOTE.replace("__TEXT__", note) + page[at:], encoding="utf-8")
    left = sorted({m.group(0) for f in out.rglob("*") if f.suffix in (".json", ".html") for m in LEAK.finditer(f.read_text(encoding="utf-8", errors="replace"))})
    if left:
        raise RuntimeError(f"Private folder names are still in the copy: {left[:3]}")
    every = [f for f in out.rglob("*") if f.is_file()]
    return {"files": len(every), "mb": round(sum(f.stat().st_size for f in every) / 1e6, 1), "index": str(out / "index.html"), "id": projects[0][1]}


def _state(project: Path, live: Path, *more: Any) -> str:
    """Changes when anything a project's saved answers come from does: its files, the CAD it links to, comments, tools, Veriment itself."""
    from env_core import cad_context, cad_model, project_git, user_profile

    seen = []
    for d, dirs, names in os.walk(project):
        dirs[:] = sorted(x for x in dirs if x not in SKIP and not x.startswith("."))
        seen += [Path(d) / n for n in sorted(names)]
    linked, look = set(), [m["path"] for m in cad_model.find_models(project)[:1] if str(m["path"]).endswith(".sc")]
    while look:
        for f in cad_context.linked_files(look.pop()).values():
            if f not in linked:
                linked.add(f)
                look += [f] if f.is_file() else []
    home = user_profile.get_veriment_home()
    seen += [*sorted(linked), *(home / n for n in ("tools.yaml", "profile.yaml")), *sorted(HERE.glob("*.py")), HERE / "workbench.html", *sorted(f for d in ("comments", "edits") for f in (live / d).rglob("*")), *sorted(live.glob("*scene*"))]
    git = [project_git._git(project, *q) for q in (("log", "-1", "--format=%H", "--", "."), ("status", "--porcelain", "--", "."))]
    h = hashlib.sha256(json.dumps([str(project), *git, *more]).encode())
    for f in seen:
        try:
            s = f.stat()
        except OSError:
            continue
        h.update(f"{f}|{s.st_size}|{s.st_mtime_ns}\n".encode())
    return h.hexdigest()[:24]


def _kept(ask: _Ask, project: Path, pid: str, out: Path, sub: str, lite: bool, versions: int, say: Any, fresh: bool, every_tool: bool) -> tuple[str, Dict[str, Any], Dict[str, str]]:
    """One project's part of the page. The last one is kept, and used again when nothing it depends on has changed."""
    from env_core.live_viewer import register_project

    live = Path(register_project(project)["live_dir"])
    keep = live / "page_part" / re.sub(r"[^A-Za-z0-9_-]+", "-", pid)  # projects in one repository share the folder above
    what = (sub, lite, versions, every_tool)
    t0 = time.time()
    try:
        old = json.loads((keep / "part.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if fresh or old.get("state") != _state(project, live, *what):
        stage = keep.with_name(f"{keep.name}.{os.getpid()}")
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        got: Dict[str, str] = {}
        try:
            before = _state(project, live, *what)
            mid, entry = _one(ask, project, pid, stage, sub, lite, versions, say, got, every_tool)
            same = before == _state(project, live, *what)  # a file saved meanwhile: use it now, but don't keep it
            old = {"state": before if same else "", "model": mid, "entry": entry, "files": got}
            (stage / "part.json").write_text(json.dumps(old), encoding="utf-8")
            shutil.rmtree(keep, ignore_errors=True)
            stage.replace(keep)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        say(f"done in {time.time() - t0:.0f} s")
    else:
        say("nothing changed, used the last one")
        for u in ("/cad_tree", "/changes"):  # these also list what happened elsewhere in the repository
            u = f"/api/project/{pid}{u}"
            (keep / old["files"][u]).write_text(_paths(ask.raw(u).decode(), project, sub), encoding="utf-8")
    for d in ("vimg", "docs", "img", "data", "make"):
        if (keep / d).is_dir():
            shutil.copytree(keep / d, out / d, dirs_exist_ok=True)
    return old["model"], old["entry"], old["files"]


def _one(ask: _Ask, project: Path, pid: str, out: Path, sub: str, lite: bool, versions: int, say: Any, files: Dict[str, str], every_tool: bool = True) -> tuple[str, Dict[str, Any]]:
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
            for _ in range(3600):
                s = json.loads(ask.raw(f"{P}/model/{i}"))
                if s["state"] == "ready":
                    break
                if s["state"] == "error":
                    raise RuntimeError(f"The 3D model couldn't be drawn: {s.get('error')}")
                time.sleep(0.25)
        got[f"{P}/model/{i}"] = ask.raw(f"{P}/model/{i}").decode()
        got[f"{P}/model/{i}/scene"] = ask.raw(f"{P}/model/{i}/scene").decode()
    for u in ("/overview", "/specs", "/build", "/edits", "/comments", "/heartbeat", "/sync", "/changes", "/views", "/cad_tree", "/make", "/folders", "/goals", "/blockouts"):
        got[P + u] = ask.raw(P + u).decode()
    for f in (f for r in json.loads(got[P + "/make"]).get("parts") or [] for f in r.get("files") or [] if f.endswith(".svg")):
        got[f"{P}/make_file/{f}"] = ask.raw(f"{P}/make_file/{f}").decode()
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
        for style in ("",) if lite or not every_tool else ("", "power", "hand", "shop", "robot"):
            got[f"{P}/assembly?model={mid}&style={style}"] = ask.ready(f"{P}/assembly?model={mid}&style={style}", "The build plan").decode()
        tree = json.loads(got[P + "/cad_tree"])["commits"]
        cad = [c for c in tree if c["cad"] or len(c["from"]) > 1][:versions]
        pairs = [(c["from"][0], c["id"]) for c in cad if c["from"]] + [(c["id"], "now") for c in [c for c in cad if c["cad"]][:3] if not lite]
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
        t = _paths(t, project, sub)
        name = "data/" + sub + (re.sub(r"[^a-z0-9]+", "-", u.replace(P, "").lower()).strip("-") or f"r{i}") + ".json"
        (out / name).write_text(t, encoding="utf-8")
        files[u] = name
    return mid, entry


def _paths(t: str, project: Path, sub: str) -> str:
    """An answer whose pictures and pages are files of the copy."""
    t = re.sub(r'/api/project/[^"/]+/view_image/(?:[^"/]+/)*([^"/]+)', rf"vimg/{sub}\1", _clean(t, project))
    t = re.sub(r'/api/project/[^"/]+/view_page/([^"]+)', rf"docs/{sub}view-\1.html", t)
    t = re.sub(r'/api/project/[^"/]+/(?:raw_html|canvas2d)/([^"]+)', rf"docs/{sub}\1.html", t)
    return re.sub(r'/api/project/[^"/]+/blockout_image/([^"/]+)', rf"vimg/{sub}blockout-\1", t)


def _clean(t: str, project: Path) -> str:
    """Folder names on this computer are nobody's business."""
    for root, short in ((str(project), project.name), (str(project).replace("\\", "\\\\"), project.name), (str(Path.home()), "~")):
        t = t.replace(root, short)
    return LEAK.sub(lambda m: re.split(r"[\\/]+", m.group(0).rstrip("\\/"))[-1], t)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="env-snapshot", description="A copy of the workbench that opens without a server.")
    ap.add_argument("project", nargs="*", default=["."], help="one project folder, or several for one page")
    ap.add_argument("--out", default="workbench-page")
    ap.add_argument("--lite", action="store_true", help="leave out the long reports and the other tool styles")
    ap.add_argument("--few-files", action="store_true", help="keep the short answers in one file, for places that take files one by one")
    ap.add_argument("--versions", type=int, default=12, help="how many CAD versions can be compared with the one before (default 12). The last three also with now")
    ap.add_argument("--note", default="", help="the line shown when it opens")
    ap.add_argument("--try", dest="tryout", action="store_true", help="Requirements, blockouts and folders can be changed in the page. Nothing is kept")
    ap.add_argument("--fresh", action="store_true", help="work everything out again, also for projects that haven't changed")
    ap.add_argument("--every-tool", action="store_true", help="also check the build plan with every other tool kit. Slow for a big model")
    a = ap.parse_args(argv)
    t0 = time.time()
    try:
        r = export([Path(p) for p in a.project], Path(a.out), lite=a.lite, versions=a.versions, note=a.note, few=a.few_files, tryout=a.tryout, fresh=a.fresh, every_tool=a.every_tool)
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
    print(f"{r['files']} files, {r['mb']} MB, in {time.time() - t0:.0f} s. Open {r['index']} through a web server, or hand the folder to Claude to show as a page.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
