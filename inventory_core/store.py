"""Git-Managed Standalone Inventory Repository Store (`inventory_core.store`)."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple
import yaml

from inventory_core.schema import (
    DesignPolicy,
    ElevationStatus,
    FollowUpRequest,
    InventoryItem,
    ItemLifecycle,
    LocationNode,
    utc_now_iso,
)


def _atomic_write_yaml(path: Path, payload: Any) -> None:
    text = yaml.safe_dump(payload, sort_keys=False)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.01 * (2 ** attempt))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def init_inventory_repo(
    repo_dir: str | Path,
    *,
    name: str = "Shop Parts Inventory",
    use_git_lfs: bool = False,
    part_number_scheme: str = "none",
    part_number_prefix: str = "PN",
    init_git: bool = True,
) -> Dict[str, Any]:
    """Initialize a standalone Git-managed photo inventory repository outside Veriment."""
    root = Path(repo_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("photos/web", "photos/originals", "inbox", "runs", "overlays"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    gi = root / ".gitignore"
    gi_lines = [
        "# Veriment standalone inventory repo hygiene",
        "runs/",
        "overlays/*.tmp",
        "inbox/*.tmp",
        ".DS_Store",
        "Thumbs.db",
    ]
    if not use_git_lfs:
        gi_lines.append("# Keep Git clones fast; store full-res originals locally or toggle Git LFS")
        gi_lines.append("photos/originals/")
    if not gi.exists():
        gi.write_text("\n".join(gi_lines) + "\n", encoding="utf-8")

    ga = root / ".gitattributes"
    ga_lines = [
        "* text=auto eol=lf",
        "*.yaml text eol=lf",
        "*.yml text eol=lf",
        "*.csv text eol=lf",
    ]
    if use_git_lfs:
        ga_lines.append("photos/originals/** filter=lfs diff=lfs merge=lfs -text")
    if not ga.exists():
        ga.write_text("\n".join(ga_lines) + "\n", encoding="utf-8")

    manifest_path = root / "inventory_manifest.yaml"
    if not manifest_path.exists():
        manifest = {
            "schema_version": 1,
            "name": name,
            "created_at": utc_now_iso(),
            "photo_storage": {
                "web_max_px": 1600,
                "web_jpeg_quality": 82,
                "use_git_lfs_originals": bool(use_git_lfs),
            },
            "part_numbering": {
                "scheme": part_number_scheme,
                "prefix": part_number_prefix,
                "template": "{PREFIX}-{CAT3}-{SEQ:05d}",
                "next_sequence": 100001,
            },
            "staleness_warn_days": 90,
            "photo_hashes": {},
            "external_sync": {"adapter": "native_git", "mappings": {}},
        }
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    for fname, key in (("locations.yaml", "locations"), ("items.yaml", "items"), ("followups.yaml", "followups")):
        fp = root / fname
        if not fp.exists():
            fp.write_text(yaml.safe_dump({key: []}, sort_keys=False), encoding="utf-8")

    readme = root / "README.md"
    if not readme.exists():
        readme.write_text(
            f"# {name}\n\n"
            "Standalone Git-managed hardware parts inventory for **Veriment**.\n\n"
            "- `locations.yaml` — Hierarchical shelves, tool chests, drawers, and bin boxes with photo boxes\n"
            "- `items.yaml` — Parts catalog with Level 1–4 design-use tiers & freshness timestamps\n"
            "- `followups.yaml` — Open container close-ups and cooperative COTS elevation requests\n"
            "- `photos/web/` — Compressed JPEG previews tracked in Git\n"
            "- `inbox/` — Drop phone photos here (or upload over Wi-Fi via `env-inventory --lan`)\n",
            encoding="utf-8",
        )

    git_initialized = False
    has_git = (root / ".git").exists()
    if init_git and not has_git:
        git_exe = shutil.which("git")
        if git_exe:
            try:
                proc = subprocess.run(
                    [git_exe, "init", "-b", "main"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if proc.returncode != 0:
                    proc = subprocess.run(
                        [git_exe, "init"],
                        cwd=str(root),
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15,
                    )
                    if proc.returncode == 0:
                        subprocess.run(
                            [git_exe, "symbolic-ref", "HEAD", "refs/heads/main"],
                            cwd=str(root),
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=10,
                        )
                if proc.returncode == 0 and (root / ".git").exists():
                    git_initialized = True
                    has_git = True
            except Exception:
                pass

    return {
        "repo_root": str(root),
        "manifest_path": str(manifest_path),
        "git_initialized": git_initialized,
        "has_git": has_git,
        "use_git_lfs": use_git_lfs,
    }


class InventoryStore:
    """In-memory transactional view over a standalone Veriment inventory Git repository."""

    def __init__(self, repo_dir: str | Path) -> None:
        self.root = Path(repo_dir).expanduser().resolve()
        if not (self.root / "inventory_manifest.yaml").exists():
            raise FileNotFoundError(
                f"No inventory repository found at {self.root}. Initialize one with `env-inventory init {self.root}`."
            )
        self.manifest: Dict[str, Any] = {}
        self.locations: Dict[str, LocationNode] = {}
        self.items: Dict[str, InventoryItem] = {}
        self.followups: Dict[str, FollowUpRequest] = {}
        self.reload()

    def reload(self) -> None:
        self.manifest = yaml.safe_load((self.root / "inventory_manifest.yaml").read_text(encoding="utf-8")) or {}
        loc_raw = yaml.safe_load((self.root / "locations.yaml").read_text(encoding="utf-8")) or {}
        item_raw = yaml.safe_load((self.root / "items.yaml").read_text(encoding="utf-8")) or {}
        fu_raw = yaml.safe_load((self.root / "followups.yaml").read_text(encoding="utf-8")) or {}

        self.locations = {
            str(d["id"]): LocationNode.from_dict(d)
            for d in (loc_raw.get("locations") or [])
            if isinstance(d, dict) and d.get("id")
        }
        self.items = {
            str(d["id"]): InventoryItem.from_dict(d)
            for d in (item_raw.get("items") or [])
            if isinstance(d, dict) and d.get("id")
        }
        self.followups = {
            str(d["id"]): FollowUpRequest.from_dict(d)
            for d in (fu_raw.get("followups") or [])
            if isinstance(d, dict) and d.get("id")
        }

    def save(self) -> None:
        _atomic_write_yaml(self.root / "inventory_manifest.yaml", self.manifest)
        locs = [self.locations[k].to_dict() for k in sorted(self.locations)]
        _atomic_write_yaml(self.root / "locations.yaml", {"locations": locs})
        its = [self.items[k].to_dict() for k in sorted(self.items)]
        _atomic_write_yaml(self.root / "items.yaml", {"items": its})
        fus = [self.followups[k].to_dict() for k in sorted(self.followups)]
        _atomic_write_yaml(self.root / "followups.yaml", {"followups": fus})

    def resolve_photo(self, rel_path: Optional[str]) -> Optional[Path]:
        if not rel_path:
            return None
        p = Path(rel_path)
        if not p.is_absolute():
            p = (self.root / rel_path).resolve()
        return p if p.exists() and p.is_file() else None

    def get_location_chain(self, location_id: Optional[str]) -> List[LocationNode]:
        """Return ordered hierarchy `[root_area, ..., leaf_container]` without cycles."""
        chain: List[LocationNode] = []
        seen = set()
        cur_id = location_id
        while cur_id and cur_id in self.locations and cur_id not in seen:
            seen.add(cur_id)
            node = self.locations[cur_id]
            chain.append(node)
            cur_id = node.parent_id
        chain.reverse()
        return chain

    def format_location_path(self, location_id: Optional[str]) -> str:
        chain = self.get_location_chain(location_id)
        return " > ".join(n.name for n in chain) if chain else "Unassigned"

    def staleness_days(self, iso_ts: Optional[str], *, now: Optional[datetime] = None) -> int:
        if not iso_ts:
            return 999
        try:
            dt = datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ref = now or datetime.now(timezone.utc)
            return max(0, int((ref - dt).total_seconds() // 86400))
        except Exception:
            return 999

    def staleness_warning(self, item: InventoryItem, *, now: Optional[datetime] = None) -> Optional[str]:
        thresh = int(self.manifest.get("staleness_warn_days") or 90)
        days = self.staleness_days(item.last_verified_at, now=now)
        if item.location_confidence == "possibly_moved":
            return "Marked possibly moved — verify bin physically."
        if days > thresh:
            return f"Unverified for {days} days — confirm part & location before locking design."
        return None

    def search_items(
        self,
        query: str = "",
        *,
        policy: Optional[str] = None,
        category: Optional[str] = None,
        location_id: Optional[str] = None,
        include_inactive: bool = False,
    ) -> List[InventoryItem]:
        q = query.strip().lower()
        # Precompute location chains and formatted paths once per query
        loc_cache: Dict[Optional[str], Tuple[Set[str], str]] = {None: (set(), "unassigned")}
        for lid in self.locations:
            chain = self.get_location_chain(lid)
            loc_cache[lid] = ({n.id for n in chain}, " > ".join(n.name for n in chain).lower() if chain else "unassigned")

        results: List[InventoryItem] = []
        for item in self.items.values():
            if not include_inactive and item.lifecycle in (ItemLifecycle.DISPOSED.value, ItemLifecycle.DONATE_SCRAP.value):
                continue
            if policy and item.design_policy != policy:
                continue
            if category and item.category != category:
                continue
            chain_ids, loc_str = loc_cache.get(item.location_id, (set(), "unassigned"))
            if location_id and location_id not in chain_ids:
                continue
            if q:
                hay = " ".join([
                    item.id,
                    item.part_number,
                    item.name,
                    item.category,
                    item.mpn,
                    item.manufacturer,
                    " ".join(item.tags),
                    " ".join(f"{k}={v}" for k, v in item.key_specs.items()),
                    item.notes,
                    loc_str,
                ]).lower()
                if q not in hay:
                    continue
            results.append(item)
        results.sort(key=lambda i: (i.design_policy, i.name.lower()))
        return results

    def summarize_design_safe_inventory(self) -> Dict[str, Any]:
        active = [
            it for it in self.items.values()
            if it.lifecycle not in (ItemLifecycle.DISPOSED.value, ItemLifecycle.DONATE_SCRAP.value)
        ]
        defaults = [it for it in active if it.design_policy == DesignPolicy.DESIGN_DEFAULT.value]
        cots = [it for it in active if it.design_policy == DesignPolicy.KNOWN_COTS.value]
        proto = [it for it in active if it.design_policy == DesignPolicy.PROTOTYPE_ONLY.value]
        ref = [it for it in active if it.design_policy == DesignPolicy.REFERENCE_ONLY.value]

        metric_fast = [it.name for it in defaults if it.category == "fastener" and it.system_of_units == "metric"]
        imp_fast = [it.name for it in defaults if it.category == "fastener" and it.system_of_units == "imperial"]
        tools = [it for it in active if it.category == "tool"]
        other_def = [it.name for it in defaults if it.category not in ("fastener", "tool")]
        highlights: List[str] = []
        if metric_fast:
            highlights.append(f"Metric fasteners ({len(metric_fast)}: {', '.join(metric_fast[:4])})")
        if imp_fast:
            highlights.append(f"Imperial fasteners ({len(imp_fast)}: {', '.join(imp_fast[:4])})")
        if other_def:
            highlights.append(f"Standard stock ({len(other_def)}: {', '.join(other_def[:4])})")

        open_followups = [f for f in self.followups.values() if f.status != "resolved"]
        elev_reqs = [
            it for it in proto
            if it.elevation_status in (ElevationStatus.REQUESTED.value, ElevationStatus.PHOTO_SUBMITTED.value)
        ]
        return {
            "total_active": len(active),
            "location_count": len(self.locations),
            "design_default_count": len(defaults),
            "design_default_highlights": highlights,
            "known_cots_count": len(cots),
            "prototype_only_count": len(proto),
            "reference_only_count": len(ref),
            "tool_count": len(tools),
            "tool_highlights": [it.name for it in tools[:6]],
            "housekeeping_candidates": len(ref) + len([it for it in proto if it.times_used_in_projects == 0]),
            "open_followups_count": len(open_followups),
            "elevation_active_count": len(elev_reqs),
        }

    def optional_git_commit(self, message: str) -> Dict[str, Any]:
        """Stage tracked inventory changes and commit locally when explicitly asked."""
        if not (self.root / ".git").exists():
            return {"committed": False, "reason": "Not a git repository."}
        git_exe = shutil.which("git")
        if not git_exe:
            return {"committed": False, "reason": "git executable not found."}
        subprocess.run(
            [git_exe, "add", "-A"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        st = subprocess.run(
            [git_exe, "status", "--porcelain"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if not st.stdout.strip():
            return {"committed": False, "reason": "Working tree clean."}
        proc = subprocess.run(
            [git_exe, "commit", "-m", message],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        return {
            "committed": proc.returncode == 0,
            "output": (proc.stdout or proc.stderr).strip(),
        }
