"""Keep what SolidCraft can redraw out of Git.

A `.sc` file is a zip. `cache/` in it holds the drawn shape, about four fifths of the file, which SolidCraft makes again
from the rest. Git gets the file without it. The drawn shape stays on this computer, in the repository's own `.git`
folder, and is put back when Git writes that version of the file out again. On another computer SolidCraft draws it once.

What Git gets is always the same bytes for the same design, and isn't compressed, so Git can store only the difference
between two versions. A file this can't read is passed through untouched.

Git starts this by itself (see `env_core.cad_repo.setup`), so it uses nothing outside Python's standard library.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
from typing import BinaryIO, Dict, List, Optional, Tuple
import zipfile

DROP = "cache/"
KEEP_BYTES = 4 * 1024**3  # drawn shapes kept on this computer. The ones used longest ago go first
STAMP = (1980, 1, 1, 0, 0, 0)
_LAST = {"document.json": 1, "container.json": 2}


def _read(data: bytes) -> Optional[zipfile.ZipFile]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        return z if "document.json" in names and len(set(names)) == len(names) else None
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        return None


def _write(rows: List[Tuple[str, bytes]], packed: bool = False) -> bytes:
    out = io.BytesIO()
    how = zipfile.ZIP_DEFLATED if packed else zipfile.ZIP_STORED
    with zipfile.ZipFile(out, "w", how) as z:
        for name, body in rows:
            info = zipfile.ZipInfo(name, STAMP)
            info.create_system = 3  # the same on Windows
            z.writestr(info, body, how, 6 if packed else None)
    return out.getvalue()


def slim(data: bytes) -> bytes:
    """The design alone, always the same bytes for the same design."""
    z = _read(data)
    if z is None:
        return data
    names = sorted((n for n in z.namelist() if not n.startswith(DROP)), key=lambda n: (_LAST.get(n, 0), n))
    return _write([(n, z.read(n)) for n in names])


def drawn(data: bytes) -> bool:
    """Does this file carry its drawn shape?"""
    z = _read(data)
    return z is not None and any(n.startswith(DROP) for n in z.namelist())


class Store:
    """Drawn shapes on this computer, by the design they belong to."""

    def __init__(self, folder: Path) -> None:
        self.dir = Path(folder)

    def path(self, design: bytes) -> Path:
        return self.dir / f"{hashlib.sha256(design).hexdigest()}.zip"

    def put(self, data: bytes, design: bytes) -> None:
        z = _read(data)
        rows = [(n, z.read(n)) for n in sorted(z.namelist()) if n.startswith(DROP)] if z else []
        p = self.path(design)
        if not rows or p.is_file():
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        part = p.with_suffix(f".{os.getpid()}.part")
        part.write_bytes(_write(rows, packed=True))
        os.replace(part, p)

    def full(self, design: bytes) -> bytes:
        """The design with its drawn shape, or as it is when this computer never drew it."""
        p = self.path(design)
        try:
            shape = _read_any(p.read_bytes())
            os.utime(p)
        except (OSError, zipfile.BadZipFile):
            return design
        z = _read(design)
        if z is None:
            return design
        rows = [(n, z.read(n)) for n in z.namelist() if not n.startswith(DROP)] + [(n, shape.read(n)) for n in shape.namelist()]
        return _write(rows, packed=True)

    def tidy(self) -> None:
        try:
            rows = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in self.dir.glob("*.zip")), reverse=True)
        except OSError:
            return
        total = 0
        for _, size, p in rows:
            total += size
            if total > KEEP_BYTES:
                p.unlink(missing_ok=True)


def _read_any(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(data))


def store(cwd: Optional[str] = None) -> Store:
    d = os.environ.get("GIT_COMMON_DIR") or ""
    if not d:
        d = subprocess.run(["git", "rev-parse", "--git-common-dir"], capture_output=True, text=True, cwd=cwd, check=True).stdout.strip()
    return Store(Path(cwd or ".", d).resolve() / "veriment" / "drawn")


def convert(what: str, data: bytes, at: Store) -> bytes:
    if what == "clean":
        design = slim(data)
        if design is not data:
            try:
                at.put(data, design)
            except OSError:
                pass  # no room for the drawn shape must not stop a commit
        return design
    return at.full(data)


# --- Git's own way of talking to a filter that stays open (gitattributes, "long running filter process") ---------


def _packet(f: BinaryIO) -> Optional[bytes]:
    """One packet, b"" for the end of a list, None when Git has gone."""
    head = f.read(4)
    if len(head) < 4:
        return None
    n = int(head, 16)
    return f.read(n - 4) if n > 4 else b""


def _until_end(f: BinaryIO) -> Optional[List[bytes]]:
    rows = []
    while True:
        p = _packet(f)
        if p is None:
            return None
        if not p:
            return rows
        rows.append(p)


def _send(f: BinaryIO, rows: List[bytes]) -> None:
    for r in rows:
        f.write(b"%04x" % (len(r) + 4) + r)
    f.write(b"0000")


def serve(src: BinaryIO, dst: BinaryIO, at: Store) -> None:
    if _until_end(src) is None:
        return
    _send(dst, [b"git-filter-server\n", b"version=2\n"])
    dst.flush()
    _until_end(src)
    _send(dst, [b"capability=clean\n", b"capability=smudge\n"])
    dst.flush()
    while True:
        head = _until_end(src)
        if head is None:
            break
        asked: Dict[bytes, bytes] = dict(r.rstrip(b"\n").partition(b"=")[::2] for r in head)
        body = _until_end(src)
        if body is None:
            break
        data = b"".join(body)
        try:
            out = convert(asked.get(b"command", b"").decode(), data, at)
        except Exception:  # noqa: BLE001 - a file this can't handle goes through as it is
            out = data
        _send(dst, [b"status=success\n"])
        view = memoryview(out)
        for i in range(0, len(out), 65516):
            chunk = view[i:i + 65516]
            dst.write(b"%04x" % (len(chunk) + 4))
            dst.write(chunk)
        dst.write(b"0000")
        dst.write(b"0000")  # the status hasn't changed
        dst.flush()
    at.tidy()


def main() -> int:
    what = sys.argv[1] if len(sys.argv) > 1 else "process"
    src, dst, at = sys.stdin.buffer, sys.stdout.buffer, store()
    if what == "process":
        serve(src, dst, at)
        return 0
    if what not in ("clean", "smudge"):
        print("usage: sc_git_filter.py process|clean|smudge", file=sys.stderr)
        return 2
    dst.write(convert(what, src.read(), at))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
