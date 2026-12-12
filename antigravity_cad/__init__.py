"""Backward-compatibility package shim for `antigravity_cad`.

All SolidCraft B-Rep verification engines now live inside VeriMent at
`cad_adapters/solidcraft/engine/` so collaborators get the entire hardware
design & verification workflow in ONE repository. This thin shim keeps legacy
`import antigravity_cad.*` and `python -m antigravity_cad.*` invocations
working seamlessly without needing a second repository checkout.
"""

from __future__ import annotations

from pathlib import Path

_ENGINE_DIR = Path(__file__).resolve().parent.parent / "cad_adapters" / "solidcraft" / "engine"
__path__ = [str(_ENGINE_DIR)]
__version__ = "0.7.0"
