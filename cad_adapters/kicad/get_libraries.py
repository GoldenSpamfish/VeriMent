"""KiCad's symbols and footprints without KiCad: `env-pcb-libraries`.

Making a board fetches them the first time, so people who never make one store nothing. They come as two data packages
(~10 MB) over HTTPS and stay in one compressed file, `parts.zip`: a member per library, read when a board uses it.
Nothing is installed system-wide, and nothing in them runs. Works cross-platform on Windows, macOS, and Linux via
pure-Python `.deb` (`ar` + `tarfile`/`lzma`/`zstd`) extraction, and falls back gracefully to `catalog.py` when offline.
"""

from __future__ import annotations

import bz2
from concurrent.futures import ThreadPoolExecutor
import contextlib
import functools
import gzip
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple
import urllib.request
import zipfile

BASE = "https://archive.ubuntu.com/ubuntu/pool/universe/k"
MIRRORS: Tuple[str, ...] = (
    "https://archive.ubuntu.com/ubuntu/pool/universe/k",
    "https://mirrors.edge.kernel.org/ubuntu/pool/universe/k",
)
KNOWN = "10.0.9-1"
SHA256 = {
    "kicad-symbols": "8ea703995b51c68d2e5a0ffd72b7550ccc48895787444e103749926c5ed64b3b",
    "kicad-footprints": "49c38cc20afce5bb119b0606331acdff6e5431358eac295617f540198382c804",
}
PACK = "parts.zip"


def _get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Veriment-EDA/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed HTTPS address
        return r.read()


def _versions(base: str = BASE) -> list[str]:
    """The version whose contents are known first, then the newest of the same generation, for when the archive has moved on."""
    try:
        page = _get(f"{base}/kicad-symbols/", timeout=30).decode("utf-8", "replace")
    except OSError:
        return [KNOWN]
    seen = sorted(
        set(re.findall(r"kicad-symbols_(1\d\.[\d.]+-[\w.]+)_all\.deb", page)),
        key=lambda v: [int(x) for x in re.findall(r"\d+", v)],
        reverse=True,
    )
    return list(dict.fromkeys([KNOWN, *seen]))


def home() -> Path:
    opt = Path("/opt/veriment")
    if os.name != "nt" and opt.is_dir() and os.access(opt, os.W_OK):
        return opt / "kicad"
    return Path.home() / ".veriment" / "kicad"


# ==============================================================================
# Pure-Python Cross-Platform `.deb` (`ar` + `data.tar.*`) Extractor
# ==============================================================================

def iter_ar_members(stream: io.BufferedIOBase) -> Iterator[Tuple[str, int, io.BufferedIOBase]]:
    """Yield `(member_name, size_bytes, stream_positioned_at_data)` from a Unix `ar` archive (`.deb`)."""
    magic = stream.read(8)
    if magic != b"!<arch>\n":
        raise ValueError("Not a valid Debian .deb (ar) archive")
    while True:
        hdr = stream.read(60)
        if not hdr:
            break
        if len(hdr) < 60:
            raise ValueError("Truncated ar member header in .deb archive")
        name = hdr[:16].decode("ascii", "replace").strip().rstrip("/")
        size = int(hdr[48:58].decode("ascii").strip())
        pos = stream.tell()
        yield name, size, stream
        # Advance past member payload + 2-byte alignment padding
        next_pos = pos + size + (size & 1)
        stream.seek(next_pos)


class _BoundedStream(io.RawIOBase):
    """Read-only bounded slice view over an open binary stream (avoids materializing large `.deb` members in RAM)."""

    def __init__(self, stream: io.BufferedIOBase, size: int) -> None:
        self._stream = stream
        self._remaining = max(0, int(size))

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        if self._remaining <= 0:
            return 0
        n = min(len(b), self._remaining)
        chunk = self._stream.read(n)
        if not chunk:
            self._remaining = 0
            return 0
        got = len(chunk)
        b[:got] = chunk
        self._remaining -= got
        return got

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b""
        n = self._remaining if size is None or size < 0 else min(int(size), self._remaining)
        chunk = self._stream.read(n)
        if not chunk:
            self._remaining = 0
            return b""
        self._remaining -= len(chunk)
        return chunk


class _PopenZstdCloser:
    """Cleanly close a streaming `zstd -dc` subprocess and its feeder thread."""

    def __init__(self, proc: subprocess.Popen[bytes], feeder: threading.Thread) -> None:
        self._proc = proc
        self._feeder = feeder

    def close(self) -> None:
        try:
            if self._proc.stdout is not None:
                self._proc.stdout.close()
        except Exception:
            pass
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
            self._proc.wait(timeout=5)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        try:
            self._feeder.join(timeout=2)
        except Exception:
            pass


def _open_deb_data_tar(deb_path: Path) -> Tuple[tarfile.TarFile, List[Any]]:
    """Open `data.tar.*` inside a `.deb` archive purely in Python with constant-memory streaming."""
    closers: List[Any] = []
    f = deb_path.open("rb")
    closers.append(f)
    try:
        for name, size, stream in iter_ar_members(f):
            if not name.startswith("data.tar"):
                continue
            bounded = io.BufferedReader(_BoundedStream(stream, size), buffer_size=262144)
            closers.append(bounded)
            if name.endswith(".xz"):
                raw_stream: Any = lzma.LZMAFile(bounded, mode="rb")
                closers.append(raw_stream)
                tf = tarfile.open(fileobj=raw_stream, mode="r|")
                closers.append(tf)
                return tf, closers
            if name.endswith(".gz"):
                raw_stream = gzip.GzipFile(fileobj=bounded, mode="rb")
                closers.append(raw_stream)
                tf = tarfile.open(fileobj=raw_stream, mode="r|")
                closers.append(tf)
                return tf, closers
            if name.endswith(".bz2"):
                raw_stream = bz2.BZ2File(bounded, mode="rb")
                closers.append(raw_stream)
                tf = tarfile.open(fileobj=raw_stream, mode="r|")
                closers.append(tf)
                return tf, closers
            if name.endswith(".zst"):
                # Stream zstd decompression without materializing the archive in RAM:
                # 1. Python 3.14+ stdlib compression.zstd.ZstdFile
                # 2. `zstandard` streaming reader
                # 3. `zstd -dc` subprocess pipe
                zstd_stream: Any = None
                try:
                    from compression import zstd as _zstd  # type: ignore[import-not-found]
                    zstd_stream = _zstd.ZstdFile(bounded, mode="rb")
                    closers.append(zstd_stream)
                except Exception:
                    try:
                        import zstandard  # type: ignore[import-not-found]
                        dctx = zstandard.ZstdDecompressor()
                        zstd_stream = dctx.stream_reader(bounded, closefd=False)
                        closers.append(zstd_stream)
                    except Exception:
                        zstd_bin = shutil.which("zstd")
                        if zstd_bin:
                            proc = subprocess.Popen(
                                [zstd_bin, "-dc"],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                            )

                            def _feed(src: io.BufferedReader, dst: Any) -> None:
                                try:
                                    while True:
                                        buf = src.read(262144)
                                        if not buf:
                                            break
                                        dst.write(buf)
                                except Exception:
                                    pass
                                finally:
                                    try:
                                        dst.close()
                                    except Exception:
                                        pass

                            feeder = threading.Thread(target=_feed, args=(bounded, proc.stdin), daemon=True)
                            feeder.start()
                            closers.append(_PopenZstdCloser(proc, feeder))
                            zstd_stream = proc.stdout
                if zstd_stream is None:
                    raise RuntimeError(
                        "Debian archive uses zstd compression; install `zstandard` (`pip install zstandard`) or `zstd`"
                    )
                tf = tarfile.open(fileobj=zstd_stream, mode="r|")
                closers.append(tf)
                return tf, closers
            tf = tarfile.open(fileobj=bounded, mode="r|")
            closers.append(tf)
            return tf, closers
    except Exception:
        for c in reversed(closers):
            try:
                c.close()
            except Exception:
                pass
        raise
    for c in reversed(closers):
        try:
            c.close()
        except Exception:
            pass
    raise ValueError(f"No data.tar.* payload found inside {deb_path.name}")


def extract_deb(
    deb_path: Path,
    dest_dir: Path,
    *,
    member_filter: Optional[Callable[[str], bool]] = None,
) -> int:
    """Extract files from a `.deb` archive into `dest_dir` purely in Python (no `dpkg-deb` needed)."""
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    extracted = 0
    try:
        tf, closers = _open_deb_data_tar(deb_path)
    except RuntimeError:
        # Fallback to dpkg-deb if present (e.g. Ubuntu zstd without Python zstandard package)
        if member_filter is None and shutil.which("dpkg-deb"):
            subprocess.run(["dpkg-deb", "-x", str(deb_path), str(dest_root)], check=True, capture_output=True)
            return 1
        raise
    try:
        for member in tf:
            if not member.isfile():
                continue
            rel = member.name.lstrip("./").replace("\\", "/")
            if not rel or ".." in rel.split("/"):
                continue
            if member_filter is not None and not member_filter(rel):
                continue
            target = (dest_root / rel).resolve()
            if dest_root not in target.parents and target != dest_root:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            if src is not None:
                with target.open("wb") as out_f:
                    shutil.copyfileobj(src, out_f)
                extracted += 1
    finally:
        for c in reversed(closers):
            try:
                c.close()
            except Exception:
                pass
    return extracted


# ==============================================================================
# Compressed Library Pack & Cross-Platform File Lock
# ==============================================================================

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
        with zipfile.ZipFile(t, "w", zipfile.ZIP_STORED) as z, ThreadPoolExecutor() as pool:
            for (name, _), raw in zip(texts, pool.map(lambda q: lzma.compress(q[1].encode("utf-8"), preset=2), texts)):
                z.writestr(name, raw)
        t.replace(out)
    finally:
        t.unlink(missing_ok=True)
    return out


@contextlib.contextmanager
def _alone(folder: Path) -> Iterator[None]:
    """Cross-platform exclusive file lock so two concurrent builds fetch the libraries once."""
    folder.mkdir(parents=True, exist_ok=True)
    lock_path = folder / ".fetching"
    with lock_path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    fcntl.flock(f, fcntl.LOCK_UN)
                except OSError:
                    pass


@functools.lru_cache(maxsize=2)
def _open(path: str, _stamp: float) -> Pack:
    return Pack(Path(path))


def pack(get: bool = False) -> Optional[Pack]:
    """The compressed libraries here. With `get`, they are fetched if they aren't. `VERIMENT_FETCH=off` stops that."""
    for own in dict.fromkeys((home(), Path("/opt/veriment/kicad"), Path.home() / ".veriment" / "kicad")):
        if (own / PACK).is_file():
            return _open(str(own / PACK), (own / PACK).stat().st_mtime)
    if not get or os.environ.get("VERIMENT_FETCH", "").lower() in ("off", "0", "no"):
        return None
    print("Getting KiCad's parts library. This happens once, for the first board (~10 MB)", file=sys.stderr, flush=True)
    try:
        fetch()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Offline/library fetch unavailable ({exc}); falling back to built-in catalog.", file=sys.stderr, flush=True)
        return None
    return pack()


def fetch(into: Optional[Path] = None, again: bool = False, *, allow_unverified: bool = False) -> Path:
    """Fetch KiCad symbol and footprint packages over HTTPS and pack them into `parts.zip` (Windows/macOS/Linux)."""
    into = Path(into) if into else home()
    into.mkdir(parents=True, exist_ok=True)
    with _alone(into):
        if (into / PACK).is_file() and not again:
            return into
        problem = ""
        for base in MIRRORS:
            versions = _versions(base)
            for ver in versions:
                if ver != KNOWN and not allow_unverified:
                    # Only accept known SHA256-verified releases unless explicitly allowed
                    continue
                with tempfile.TemporaryDirectory(dir=into) as tmp:
                    try:
                        for name, want in SHA256.items():
                            raw = _get(f"{base}/{name}/{name}_{ver}_all.deb")
                            digest = hashlib.sha256(raw).hexdigest()
                            if ver == KNOWN and digest != want:
                                raise RuntimeError(f"{name} {ver} SHA256 mismatch (got {digest[:16]}...)")
                            deb = Path(tmp) / f"{name}.deb"
                            deb.write_bytes(raw)
                            extract_deb(deb, Path(tmp) / "x")
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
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
                    for name in ("symbols", "footprints", "used") if old else ():
                        if (into / name).is_dir():
                            (into / name).rename(Path(tmp) / f"old_{name}")
                    return into
        raise RuntimeError(f"KiCad's libraries couldn't be fetched: {problem}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-libraries", description="Fetch KiCad's symbols and footprints, without KiCad.")
    ap.add_argument("--again", action="store_true", help="fetch them even if they're here")
    ap.add_argument("--allow-unverified", action="store_true", help="allow newer upstream releases not in the pinned SHA256 table")
    a = ap.parse_args(argv)
    if (home() / PACK).is_file() and not a.again:
        ver = (home() / "VERSION").read_text(encoding="utf-8").strip() if (home() / "VERSION").is_file() else "cached"
        print(f"KiCad's libraries {ver} are in {home()}")
        return 0
    try:
        got = fetch(again=a.again, allow_unverified=a.allow_unverified)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"KiCad's libraries {(got / 'VERSION').read_text(encoding='utf-8').strip()} are in {got}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
