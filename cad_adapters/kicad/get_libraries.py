"""KiCad's symbols and footprints without KiCad: `env-pcb-libraries`.

Making a board fetches them the first time, so people who never make one store nothing. They come as two data packages
(10 MB) from Ubuntu's archive and stay in one compressed file, `parts.zip`: a member per library, read when a board uses it.
Nothing is installed system-wide, and nothing in them runs. Linux only; on Windows and Mac the libraries come with KiCad.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import lzma
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple
import urllib.request
import zipfile

BASE = "http://archive.ubuntu.com/ubuntu/pool/universe/k"
KNOWN = "10.0.9-1"
SHA256 = {
    "kicad-symbols": "8ea703995b51c68d2e5a0ffd72b7550ccc48895787444e103749926c5ed64b3b",
    "kicad-footprints": "49c38cc20afce5bb119b0606331acdff6e5431358eac295617f540198382c804",
}


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 - fixed address
        return r.read()


def _versions() -> list[str]:
    """The version whose contents are known first, then the newest of the same generation, for when the archive has moved on."""
    try:
        page = _get(f"{BASE}/kicad-symbols/").decode("utf-8", "replace")
    except OSError:
        return [KNOWN]
    seen = sorted(set(re.findall(r"kicad-symbols_(1\d\.[\d.]+-[\w.]+)_all\.deb", page)), key=lambda v: [int(x) for x in re.findall(r"\d+", v)], reverse=True)
    return list(dict.fromkeys([KNOWN, *seen]))


def home() -> Path:
    opt = Path("/opt/veriment")
    return (opt if opt.is_dir() and os.access(opt, os.W_OK) else Path.home() / ".veriment") / "kicad"


PACK = "parts.zip"


class Pack:
    """The compressed libraries. `symbols/<library>` holds one KiCad file, `footprints/<library>` holds name to text."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as z:
            self.index: Dict[str, Dict[str, List[str]]] = json.loads(lzma.decompress(z.read("index.json")))

    def _text(self, member: str) -> str:
        with zipfile.ZipFile(self.path) as z:
            return lzma.decompress(z.read(member)).decode("utf-8")

    def symbols(self, library: str) -> Optional[str]:
        return self._text(f"symbols/{library}") if library in self.index["symbols"] else None

    @functools.lru_cache(maxsize=8)  # noqa: B019 - one Pack lives as long as the program
    def _prints(self, library: str) -> Dict[str, str]:
        return json.loads(self._text(f"footprints/{library}"))

    def footprint(self, library: str, name: str) -> Optional[Path]:
        """A footprint as the file KiCad's own library has, written out the first time a board uses it."""
        if name not in self.index["footprints"].get(library, ()):
            return None
        f = self.path.parent / "used" / f"{library}.pretty" / f"{name}.kicad_mod"
        if not f.is_file():
            f.parent.mkdir(parents=True, exist_ok=True)
            t = f.with_name(f"{f.name}.{os.getpid()}")
            t.write_text(self._prints(library)[name], encoding="utf-8")
            t.replace(f)
        return f


def squeeze(share: Path, out: Path) -> Path:
    """Put a KiCad `share` folder's symbols and footprints into one compressed file."""
    index: Dict[str, Any] = {"symbols": {}, "footprints": {}}
    texts: List[Tuple[str, str]] = []
    for f in sorted((share / "symbols").glob("*.kicad_sym")):
        text = f.read_text(encoding="utf-8")
        index["symbols"][f.stem] = re.findall(r'^\t\(symbol\s+"([^"]+)"', text, re.M)
        texts.append((f"symbols/{f.stem}", text))
    for d in sorted((share / "footprints").glob("*.pretty")):
        got = {f.stem: f.read_text(encoding="utf-8") for f in sorted(d.glob("*.kicad_mod"))}
        index["footprints"][d.stem] = list(got)
        texts.append((f"footprints/{d.stem}", json.dumps(got, ensure_ascii=False)))
    texts.append(("index.json", json.dumps(index, ensure_ascii=False)))
    t = out.with_name(f"{out.name}.{os.getpid()}")
    try:
        # Level 2 is 3 s for all of it. Python's own zip setting takes 45 s and saves only 2 MB more
        with zipfile.ZipFile(t, "w", zipfile.ZIP_STORED) as z, ThreadPoolExecutor() as pool:
            for (name, _), raw in zip(texts, pool.map(lambda q: lzma.compress(q[1].encode("utf-8"), preset=2), texts)):
                z.writestr(name, raw)
        t.replace(out)
    finally:
        t.unlink(missing_ok=True)
    return out


@contextlib.contextmanager
def _alone(folder: Path) -> Iterator[None]:
    """Two boards made at once fetch the libraries once."""
    import fcntl  # Linux only, like the rest of this

    with open(folder / ".fetching", "w", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


@functools.lru_cache(maxsize=2)
def _open(path: str, _stamp: float) -> Pack:
    return Pack(Path(path))


def pack(get: bool = False) -> Optional[Pack]:
    """The compressed libraries here. With `get`, they are fetched if they aren't. `VERIMENT_FETCH=off` stops that."""
    for own in dict.fromkeys((home(), Path("/opt/veriment/kicad"), Path.home() / ".veriment" / "kicad")):
        if (own / PACK).is_file():
            return _open(str(own / PACK), (own / PACK).stat().st_mtime)
    if not get or os.environ.get("VERIMENT_FETCH", "").lower() in ("off", "0", "no") or not shutil.which("dpkg-deb"):
        return None
    print("Getting KiCad's parts library. This happens once, for the first board (10 MB)", file=sys.stderr, flush=True)
    fetch()
    return pack()


def fetch(into: Optional[Path] = None, again: bool = False) -> Path:
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("This needs Debian or Ubuntu. Elsewhere, install KiCad: its libraries come with it")
    into = Path(into) if into else home()
    into.mkdir(parents=True, exist_ok=True)
    with _alone(into):
        if (into / PACK).is_file() and not again:
            return into
        problem = ""
        for ver in _versions():
            with tempfile.TemporaryDirectory(dir=into) as tmp:
                try:
                    for name, want in SHA256.items():
                        raw = _get(f"{BASE}/{name}/{name}_{ver}_all.deb")
                        if ver == KNOWN and hashlib.sha256(raw).hexdigest() != want:
                            raise RuntimeError(f"{name} {ver} isn't the file it should be, so it wasn't used")
                        deb = Path(tmp) / f"{name}.deb"
                        deb.write_bytes(raw)
                        subprocess.run(["dpkg-deb", "-x", str(deb), f"{tmp}/x"], check=True, capture_output=True)
                except OSError as exc:
                    problem = str(exc)
                    continue
                got = Path(tmp) / "x" / "usr" / "share" / "kicad"
                if not (got / "symbols" / "Device.kicad_sym").is_file() or not (got / "footprints" / "Resistor_SMD.pretty").is_dir():
                    problem = f"{ver} is laid out differently"
                    continue
                squeeze(got, into / PACK)
                if (got / "template").is_dir():
                    shutil.copytree(got / "template", into / "template", dirs_exist_ok=True)
                old = (into / "VERSION").is_file()
                (into / "VERSION").write_text(ver + "\n", encoding="utf-8")
                for name in ("symbols", "footprints", "used") if old else ():  # what an earlier Veriment unpacked here
                    if (into / name).is_dir():
                        (into / name).rename(Path(tmp) / f"old_{name}")
                return into
        raise RuntimeError(f"KiCad's libraries couldn't be fetched: {problem}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-libraries", description="Fetch KiCad's symbols and footprints, without KiCad.")
    ap.add_argument("--again", action="store_true", help="fetch them even if they're here")
    a = ap.parse_args(argv)
    if (home() / PACK).is_file() and not a.again:
        print(f"KiCad's libraries {(home() / 'VERSION').read_text().strip()} are in {home()}")
        return 0
    try:
        got = fetch(again=a.again)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"KiCad's libraries {(got / 'VERSION').read_text().strip()} are in {got}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
