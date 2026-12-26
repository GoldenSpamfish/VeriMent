"""KiCad's symbols and footprints without KiCad: `env-pcb-libraries`.

They come as two data packages (10 MB) from Ubuntu's archive and are unpacked into a folder of their own. Nothing is installed
system-wide, and nothing in them runs. Linux only; on Windows and Mac the libraries come with KiCad.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Optional, Sequence
import urllib.request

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


def fetch(into: Optional[Path] = None) -> Path:
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("This needs Debian or Ubuntu. Elsewhere, install KiCad: its libraries come with it")
    into = Path(into) if into else home()
    into.parent.mkdir(parents=True, exist_ok=True)
    problem = ""
    for ver in _versions():
        with tempfile.TemporaryDirectory(dir=into.parent) as tmp:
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
            (got / "VERSION").write_text(ver + "\n", encoding="utf-8")
            if into.exists():
                into.rename(Path(tmp) / "old")  # goes away with the temporary folder
            got.rename(into)
            return into
    raise RuntimeError(f"KiCad's libraries couldn't be fetched: {problem}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="env-pcb-libraries", description="Fetch KiCad's symbols and footprints, without KiCad.")
    ap.add_argument("--again", action="store_true", help="fetch them even if they're here")
    a = ap.parse_args(argv)
    if (home() / "VERSION").is_file() and not a.again:
        print(f"KiCad's libraries {(home() / 'VERSION').read_text().strip()} are in {home()}")
        return 0
    try:
        got = fetch()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"KiCad's libraries {(got / 'VERSION').read_text().strip()} are in {got}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
