"""Tool-Aware Assembleability, Wire-Routing & Fastener Torque Checker (`env_core.assembleability`).

Replaces single-cylinder "40 mm hex rod" checks with real physical workshop tool envelopes,
fastener thread-forming ergonomics, wire-handling/post-feed crimping trade-offs, and
build-manual torque handoff tables:

  1. Real 3D Tool Envelopes (`TOOL_CATALOG`):
     - Slim electric screwdriver, full cordless drill/driver, slim 4 mm & 1/4" bit extensions,
       flexible drill extension (curved escape), manual precision driver, ball-end angled hex,
       low-profile right-angle bit ratchet / mini socket wrench (with 30° radial swing sweep),
       and short-arm hex L-key (with 60° radial swing sweep).
     - Detects trench / overhead collisions where a drill body is too long even when a short
       bit fits, and identifies the easiest tool that physically clears all obstacles.
  2. Thread-Forming / FDM Plastic Ergonomics:
     - Flags self-tapping screws or machine screws direct-tapped into FDM plastic when power
       tools are blocked and only a manual L-key/ratchet fits.
  3. Wire Routing & Connector Termination Trade-Offs:
     - Grades each wire corridor as `fingers` (preferred) vs `tweezers` (OK) vs `fish_wire` (warn),
       and explicitly conveys `pre_crimped_pass` vs `post_feed_crimp` (doable, adds bench friction).
  4. Fastener Torque & Manual Handoff (`recommend_fastener_torque`):
     - Emits exact recommended torque (`N·m`), drive bit size, threadlocker policy, and operator
       notes ready to feed directly into `build_guide.template.html`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import math
import re
import time as _time
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

import numpy as np
import trimesh

_EMPTY_FSET: FrozenSet[str] = frozenset()
_RE_METRIC_DIA = re.compile(r"^(?:M|BT)(\d+(?:\.\d+)?)\b")
_RE_FRAC_DIA = re.compile(r"^(\d+)/(\d+)(?:-\d+)?\b")
_RE_NUM_DIA = re.compile(r"^#(\d+)(?:-\d+)?\b")
_RE_CA_MAT = re.compile(r"(?:^|[^a-z])ca(?:[^a-z]|$)|cyano|superglue")


# ==============================================================================
# 1. Real Workshop Tool Catalog (mm, realistic commercial envelopes)
# ==============================================================================

@dataclass(frozen=True)
class ToolProfile:
    tool_id: str
    label: str
    category: str                  # "power" | "power_ext" | "manual" | "right_angle" | "angled"
    is_power: bool
    ergonomic_score: int           # 100 = effortless power driver, lower = slower/higher friction
    # Inline axial segments along +axis_dir from fastener entry face: (z0_mm, z1_mm, dia_mm)
    axial_segments: Tuple[Tuple[float, float, float], ...]
    # Optional radial swing handle for manual L-keys / right-angle ratchets:
    # (handle_z_center_mm, handle_len_mm, handle_dia_mm, min_clear_arc_deg)
    radial_handle: Optional[Tuple[float, float, float, float]] = None
    # Optional stationary 90-deg radial power body (right-angle drill attachment / industrial angle nutrunner):
    # (body_z_center_mm, body_len_mm, body_dia_mm) — needs just 1 clear radial corridor (0 deg swing!)
    fixed_radial_body: Optional[Tuple[float, float, float]] = None
    # Optional perpendicular pistol grip + battery pack for cordless drills:
    # (grip_z_center_mm, grip_len_mm, grip_dia_mm, batt_len_mm, batt_h_mm)
    pistol_grip: Optional[Tuple[float, float, float, float, float]] = None
    # Optional off-axis cone (e.g. ball-end hex at 18 deg or flexible extension bending 35..65 deg)
    tilt_deg: float = 0.0
    flex_bend_radius_mm: float = 0.0
    torque_derate: float = 1.0     # < 1.0 for ball-end hex / flex shaft
    max_torque_nm: float = 25.0    # Hard shaft/clutch torque ceiling (e.g., 1.8 N·m for 4mm micro shank!)
    re_index_deg: float = 0.0      # Minimum swing angle to re-engage next flat/tooth (60° hex L-key, 5° 72T ratchet)
    shop_tier: str = "standard"    # "standard" | "specialty_maker" | "industrial"
    cost_hint: str = ""            # Clear callout shown to engineer when design requires this tool
    notes: str = ""


TOOL_CATALOG: Tuple[ToolProfile, ...] = (
    ToolProfile(
        tool_id="electric_screwdriver",
        label="Slim Electric Screwdriver (4mm/1/4\")",
        category="power",
        is_power=True,
        ergonomic_score=100,
        axial_segments=((0.8, 36.0, 7.0), (36.0, 175.0, 34.0)),
        max_torque_nm=2.2,
        shop_tier="standard",
        notes="Fastest low-torque driver (Vessel / Bosch GO / Fanttik class; max ~2.2 N·m).",
    ),
    ToolProfile(
        tool_id="cordless_drill",
        label="Cordless Drill / Driver",
        category="power",
        is_power=True,
        ergonomic_score=96,
        axial_segments=((0.8, 46.0, 11.5), (46.0, 215.0, 54.0)),
        pistol_grip=(160.0, 118.0, 36.0, 82.0, 40.0),
        max_torque_nm=35.0,
        shop_tier="standard",
        notes="High torque for M4–M6 & self-tappers; long body & pistol grip block tight trenches.",
    ),
    ToolProfile(
        tool_id="industrial_angle_nutrunner",
        label="Industrial 90° Clutch Nutrunner",
        category="right_angle_power",
        is_power=True,
        ergonomic_score=94,
        axial_segments=((0.8, 12.0, 6.2), (12.0, 34.0, 22.0)),
        fixed_radial_body=(23.0, 280.0, 26.0),
        max_torque_nm=25.0,
        shop_tier="industrial",
        cost_hint="industrial right-angle electric clutch driver (~$500–$2k)",
        notes="Ultra-slim 34 mm angle bevel head (with stubby bit) + 26 mm inline clutch neck (Atlas Copco / Kilews class); industrial shop opt-in.",
    ),
    ToolProfile(
        tool_id="micro_4mm_ext_125",
        label="4mm Micro-Bit Extender (125mm, Ø6.2mm)",
        category="power_ext",
        is_power=True,
        ergonomic_score=91,
        axial_segments=((0.8, 22.0, 4.4), (22.0, 46.0, 6.2), (46.0, 128.0, 4.6), (128.0, 265.0, 34.0)),
        max_torque_nm=1.8,
        shop_tier="specialty_maker",
        cost_hint="~$8 4mm micro-bit shaft extender (low torque <=1.8 N·m)",
        notes="Ultra-slim Ø6.2 mm micro collar reaches tight M2–M3 pockets; low torque limit (<=1.8 N·m, not for M4/M5).",
    ),
    ToolProfile(
        tool_id="drill_ext_slim_100",
        label="Drill + Single-Piece Long 100mm Bit (Ø7mm)",
        category="power_ext",
        is_power=True,
        ergonomic_score=90,
        axial_segments=((0.8, 102.0, 7.2), (102.0, 270.0, 54.0)),
        pistol_grip=(215.0, 118.0, 36.0, 82.0, 40.0),
        max_torque_nm=15.0,
        shop_tier="specialty_maker",
        cost_hint="~$10 long 100 mm 1/4\" power hex bit (no collar)",
        notes="One-piece 100 mm hex bit (no fat locking sleeve) reaches deep narrow pockets at full drill torque.",
    ),
    ToolProfile(
        tool_id="drill_ext_quarter_150",
        label="Drill + 1/4\" Quick-Release Extender (150mm, Ø15mm collar)",
        category="power_ext",
        is_power=True,
        ergonomic_score=87,
        axial_segments=((0.8, 18.0, 7.2), (18.0, 44.0, 14.8), (44.0, 165.0, 10.5), (165.0, 330.0, 54.0)),
        pistol_grip=(275.0, 118.0, 36.0, 82.0, 40.0),
        max_torque_nm=25.0,
        shop_tier="specialty_maker",
        cost_hint="~$12 1/4\" quick-release bit extender (150 mm, Ø15 mm locking sleeve)",
        notes="High torque (M3–M6); watch Ø14.8 mm quick-release collar near tip in tight counterbores.",
    ),
    ToolProfile(
        tool_id="drill_ext_quarter_300",
        label="Drill + 1/4\" Long Extender (300mm, Ø15mm collar)",
        category="power_ext",
        is_power=True,
        ergonomic_score=84,
        axial_segments=((0.8, 18.0, 7.2), (18.0, 44.0, 14.8), (44.0, 315.0, 10.5), (315.0, 480.0, 54.0)),
        pistol_grip=(425.0, 118.0, 36.0, 82.0, 40.0),
        max_torque_nm=25.0,
        shop_tier="specialty_maker",
        cost_hint="~$15 300 mm 1/4\" bit extender",
        notes="Bridges across full printer frames or deep enclosures with full torque; requires Ø15 mm sleeve clearance.",
    ),
    ToolProfile(
        tool_id="right_angle_drill_attachment",
        label="90° Right-Angle Drill Attachment + Drill",
        category="right_angle_power",
        is_power=True,
        ergonomic_score=86,
        axial_segments=((0.8, 14.0, 6.5), (14.0, 44.0, 30.0)),
        fixed_radial_body=(28.0, 295.0, 42.0),
        max_torque_nm=30.0,
        shop_tier="specialty_maker",
        cost_hint="~$25 right-angle drill adapter (needs radial room for attached drill!)",
        notes="44 mm bevel head + stubby bit + 135 mm adapter grip + ~160 mm attached cordless drill along 1 clear radial corridor.",
    ),
    ToolProfile(
        tool_id="drill_ball_end_100",
        label="Drill + Long 100mm Ball-End Bit (20° Angled)",
        category="power_ext",
        is_power=True,
        ergonomic_score=85,
        axial_segments=((0.8, 102.0, 6.6), (102.0, 265.0, 54.0)),
        pistol_grip=(212.0, 118.0, 36.0, 82.0, 40.0),
        tilt_deg=20.0,
        torque_derate=0.65,
        max_torque_nm=2.4,
        shop_tier="specialty_maker",
        cost_hint="~$10 long 100 mm ball-end 1/4\" hex drill bit (low torque <=2.4 N·m)",
        notes="Powered low-torque angled driving past mild overhangs/lips; cap torque <=2.4 N·m.",
    ),
    ToolProfile(
        tool_id="manual_hex_driver",
        label="Manual Precision Hex / Screwdriver",
        category="manual",
        is_power=False,
        ergonomic_score=82,
        axial_segments=((0.8, 76.0, 6.2), (76.0, 172.0, 24.0)),
        max_torque_nm=4.5,
        shop_tier="standard",
        notes="Clean tactile torque control for M2–M4 machine screws; tiring on many self-tappers.",
    ),
    ToolProfile(
        tool_id="precision_rc_hex_driver",
        label="Precision Straight-Shank Hex Driver (Ø3.6mm blade)",
        category="manual",
        is_power=False,
        ergonomic_score=80,
        axial_segments=((0.8, 95.0, 3.6), (95.0, 188.0, 18.0)),
        max_torque_nm=2.5,
        shop_tier="specialty_maker",
        cost_hint="~$12 knurled RC/precision straight-shank hex driver (Ø3.6 mm blade, 188 mm long)",
        notes="Ultra-thin Ø3.6 mm blade reaches tiny deep counterbores where bit collars can't enter; trades for 188 mm overall length.",
    ),
    ToolProfile(
        tool_id="long_hex_driver_150",
        label="Extra-Long 150mm Hex Driver (Ø5.2mm)",
        category="manual",
        is_power=False,
        ergonomic_score=76,
        axial_segments=((0.8, 152.0, 5.2), (152.0, 248.0, 24.0)),
        max_torque_nm=3.5,
        shop_tier="specialty_maker",
        cost_hint="~$12 extra-long 150 mm hex driver / T-handle",
        notes="Reaches deep Ø6 mm blind access tunnels where 1/4\" bit holders (Ø7.2 mm+) cannot enter.",
    ),
    ToolProfile(
        tool_id="ball_end_t_handle_150",
        label="Long 150mm Ball-End T-Handle (22° Angled)",
        category="angled",
        is_power=False,
        ergonomic_score=72,
        axial_segments=((0.8, 155.0, 4.5), (155.0, 182.0, 22.0)),
        tilt_deg=22.0,
        torque_derate=0.60,
        max_torque_nm=2.4,
        shop_tier="specialty_maker",
        cost_hint="~$10 long 150 mm ball-end T-handle hex key (low torque <=2.4 N·m)",
        notes="Slim Ø4.5 mm × 155 mm shaft reaches deep angled screws at low torque; avoids multi-cycle L-key re-indexing.",
    ),
    ToolProfile(
        tool_id="flex_drill_extension",
        label="Drill + Flexible Shaft Extension",
        category="power_ext",
        is_power=True,
        ergonomic_score=74,
        axial_segments=((0.8, 28.0, 11.5),),
        flex_bend_radius_mm=48.0,
        torque_derate=0.75,
        max_torque_nm=4.5,
        shop_tier="specialty_maker",
        cost_hint="~$15 flexible drill shaft extension",
        notes="Bends out of straight-blocked trenches (needs ~48 mm bend clearance); two-handed, <=4.5 N·m.",
    ),
    ToolProfile(
        tool_id="right_angle_ratchet",
        label="Low-Profile Right-Angle Bit Ratchet (72T)",
        category="right_angle",
        is_power=False,
        ergonomic_score=66,
        axial_segments=((0.8, 23.0, 14.5),),
        radial_handle=(14.0, 92.0, 14.0, 25.0),
        re_index_deg=5.0,
        max_torque_nm=18.0,
        shop_tier="specialty_maker",
        cost_hint="~$18 low-profile 72-tooth bit ratchet",
        notes="Fits tight trenches (23 mm overhead); 5° ratchet click needs zero removal/re-insertion.",
    ),
    ToolProfile(
        tool_id="ball_end_hex_angled",
        label="Ball-End Hex Driver (18° Angled)",
        category="angled",
        is_power=False,
        ergonomic_score=60,
        axial_segments=((0.8, 88.0, 6.2), (88.0, 180.0, 24.0)),
        tilt_deg=18.0,
        torque_derate=0.60,
        max_torque_nm=3.0,
        shop_tier="standard",
        notes="Clears mild overhangs; max torque derated 40% (risk of stripping small hex sockets).",
    ),
    ToolProfile(
        tool_id="hex_l_key_short",
        label="Short-Arm Hex L-Key",
        category="right_angle",
        is_power=False,
        ergonomic_score=48,
        axial_segments=((0.8, 18.0, 5.5),),
        radial_handle=(14.5, 65.0, 6.5, 70.0),
        re_index_deg=60.0,
        max_torque_nm=14.0,
        shop_tier="standard",
        notes="Lowest overhead (18 mm), but 60° hex re-index requires >=70° clear swing (>=95°+ preferred to avoid 15° micro-turns).",
    ),
)

_SHOP_TIER_ALLOW: Dict[str, Tuple[str, ...]] = {
    "hobby": ("standard",),
    "maker": ("standard", "specialty_maker"),
    "industrial": ("standard", "specialty_maker", "industrial"),
}

TOOL_BY_ID: Dict[str, ToolProfile] = {t.tool_id: t for t in TOOL_CATALOG}


# ==============================================================================
# 2. Fastener Torque & Assembly Manual Handoff Table
# ==============================================================================

_DRIVE_BIT_BY_METRIC: Dict[str, str] = {
    "M2": "1.5 mm hex",
    "M2.5": "2.0 mm hex",
    "M3": "2.5 mm hex",
    "M4": "3.0 mm hex",
    "M5": "4.0 mm hex",
    "M6": "5.0 mm hex",
    "BT2": "PH1 / T6",
    "BT3": "2.0 mm hex / PH1",
}

# (size, engagement) -> (nominal_nm, lo_nm, hi_nm, threadlocker, note)
_TORQUE_TABLE: Dict[Tuple[str, str], Tuple[float, float, float, str, str]] = {
    ("M2", "machine_metal"): (0.35, 0.28, 0.42, "Loctite 222 (purple)", "Light seating only"),
    ("M2.5", "machine_metal"): (0.70, 0.55, 0.85, "Loctite 243 (blue)", "Snug into tapped metal"),
    ("M3", "machine_metal"): (1.20, 1.00, 1.40, "Loctite 243 (blue)", "Standard 8.8/A2-70 into Al/steel"),
    ("M4", "machine_metal"): (2.80, 2.40, 3.20, "Loctite 243 (blue)", "Use torque driver on structural joints"),
    ("M5", "machine_metal"): (5.50, 4.80, 6.20, "Loctite 243 (blue)", "Structural frame fastener"),
    ("M6", "machine_metal"): (9.50, 8.20, 10.8, "Loctite 243 (blue)", "Heavy structural fastener"),
    ("M2", "heat_set_insert"): (0.22, 0.18, 0.28, "NONE (crazes plastic)", "Stop immediately when seated"),
    ("M2.5", "heat_set_insert"): (0.42, 0.35, 0.50, "NONE (crazes plastic)", "Avoid pulling insert out of boss"),
    ("M3", "heat_set_insert"): (0.65, 0.50, 0.80, "NONE (crazes plastic)", "Brass insert in PETG/ASA/ABS"),
    ("M4", "heat_set_insert"): (1.20, 0.95, 1.45, "NONE (crazes plastic)", "Brass insert in PETG/ASA/ABS"),
    ("M5", "heat_set_insert"): (2.10, 1.70, 2.50, "NONE (crazes plastic)", "Large heat-set insert"),
    ("M2.5", "machine_direct_plastic"): (0.30, 0.22, 0.38, "NONE", "Power driver low clutch (1-2); slow RPM to avoid melting"),
    ("M3", "machine_direct_plastic"): (0.45, 0.35, 0.55, "NONE", "Direct-tap FDM plastic: low-speed power driver, stop on seat"),
    ("M4", "machine_direct_plastic"): (0.85, 0.65, 1.05, "NONE", "Direct-tap FDM plastic: power driver clutch 2-3"),
    ("M3", "self_tapping_plastic"): (0.50, 0.38, 0.62, "NONE", "Thread-forming screw: power driver low speed, do not over-tighten"),
    ("BT3", "self_tapping_plastic"): (0.48, 0.36, 0.60, "NONE", "BT3 plastic thread-former: power driver clutch 1-2"),
    ("M4", "self_tapping_plastic"): (0.90, 0.70, 1.10, "NONE", "Thread-forming screw in plastic: power driver clutch 2-3"),
}


def _parse_fastener_dia_mm(sz: str) -> float:
    m = _RE_METRIC_DIA.match(sz)
    if m:
        return max(0.5, float(m.group(1)))
    frac = _RE_FRAC_DIA.match(sz)
    if frac and int(frac.group(2)) > 0:
        return max(0.5, (int(frac.group(1)) / int(frac.group(2))) * 25.4)
    num = _RE_NUM_DIA.match(sz)
    if num:
        return max(0.5, (0.060 + 0.013 * int(num.group(1))) * 25.4)
    return 3.0


def recommend_fastener_torque(
    size: str = "M3",
    thread_engagement: str = "machine_metal",
    drive: str = "hex_socket",
) -> Dict[str, Any]:
    """Return structured torque, bit size, threadlocker, and operator note for assembly manuals."""
    sz = str(size or "M3").strip().upper()
    eng = str(thread_engagement or "machine_metal").strip().lower()
    row = _TORQUE_TABLE.get((sz, eng))
    if row is None:
        # Clean scaling fallback from M3
        base = _TORQUE_TABLE.get(("M3", eng), _TORQUE_TABLE[("M3", "machine_metal")])
        m = _parse_fastener_dia_mm(sz)
        scale = (m / 3.0) ** 2.6
        row = (round(base[0] * scale, 2), round(base[1] * scale, 2), round(base[2] * scale, 2), base[3], base[4])

    bit = _DRIVE_BIT_BY_METRIC.get(sz, "hex bit")
    if drive and drive.lower() != "hex_socket":
        bit = f"{drive} ({sz})"
    return {
        "size": sz,
        "thread_engagement": eng,
        "drive_bit": bit,
        "torque_nm": row[0],
        "torque_range_nm": [row[1], row[2]],
        "threadlocker": row[3],
        "operator_note": row[4],
    }


# ==============================================================================
# 3. 3D Geometric Tool-Envelope Collision Checking
# ==============================================================================

def _cross3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Direct 3-vector cross product avoiding NumPy's moveaxis/normalize_axis_tuple overhead."""
    a0, a1, a2 = float(a[0]), float(a[1]), float(a[2])
    b0, b1, b2 = float(b[0]), float(b[1]), float(b[2])
    return np.array(
        (a1 * b2 - a2 * b1, a2 * b0 - a0 * b2, a0 * b1 - a1 * b0),
        dtype=np.float64,
    )


def _norm3(v: np.ndarray) -> float:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    return math.sqrt(x * x + y * y + z * z)


def _orthonormal_frame_floats(
    a0: float, a1: float, a2: float
) -> Tuple[float, float, float, float, float, float, float, float, float]:
    n = math.sqrt(a0 * a0 + a1 * a1 + a2 * a2)
    if n < 1e-12:
        a0, a1, a2 = 0.0, 0.0, 1.0
    else:
        inv_n = 1.0 / n
        a0 *= inv_n
        a1 *= inv_n
        a2 *= inv_n
    if abs(a0) < 0.85:
        u0, u1, u2 = 0.0, a2, -a1
    else:
        u0, u1, u2 = -a2, 0.0, a0
    un = math.sqrt(u0 * u0 + u1 * u1 + u2 * u2)
    inv_un = (1.0 / un) if un > 1e-12 else 1e12
    u0 *= inv_un
    u1 *= inv_un
    u2 *= inv_un
    v0 = a1 * u2 - a2 * u1
    v1 = a2 * u0 - a0 * u2
    v2 = a0 * u1 - a1 * u0
    return u0, u1, u2, v0, v1, v2, a0, a1, a2


def _orthonormal_frame(axis_dir: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    u0, u1, u2, v0, v1, v2, a0, a1, a2 = _orthonormal_frame_floats(
        float(axis_dir[0]), float(axis_dir[1]), float(axis_dir[2])
    )
    return (
        np.array((u0, u1, u2), dtype=np.float64),
        np.array((v0, v1, v2), dtype=np.float64),
        np.array((a0, a1, a2), dtype=np.float64),
    )


@lru_cache(maxsize=512)
def _local_cylinder_points(
    z0: float,
    z1: float,
    r: float,
    n_r: int,
    n_ang: int,
) -> np.ndarray:
    """Cached canonical local-frame (M, 3) ring-major cylinder sample points."""
    zs = np.linspace(z0, z1, n_r, dtype=np.float64)
    ths = np.linspace(0.0, 2.0 * math.pi, n_ang, endpoint=False, dtype=np.float64)
    pts = np.empty((n_r, n_ang + 1, 3), dtype=np.float64)
    pts[:, 0, 0] = 0.0
    pts[:, 0, 1] = 0.0
    pts[:, 1:, 0] = np.cos(ths) * r
    pts[:, 1:, 1] = np.sin(ths) * r
    pts[:, :, 2] = zs[:, None]
    out = np.ascontiguousarray(pts.reshape(-1, 3))
    out.setflags(write=False)
    return out


def _orthonormal_frames_batch(dirs: np.ndarray) -> np.ndarray:
    """Vectorized exact batch equivalent of `_orthonormal_frame_floats` for `(K, 3)` axes -> `(K, 3, 3)` row matrices."""
    dirs = np.asarray(dirs, dtype=np.float64)
    k = len(dirs)
    norms = np.sqrt(np.einsum("ij,ij->i", dirs, dirs))
    ax = np.where((norms < 1e-12)[:, None], np.array((0.0, 0.0, 1.0)), dirs / np.maximum(norms, 1e-12)[:, None])
    use_x = np.abs(ax[:, 0]) < 0.85
    u = np.empty((k, 3), dtype=np.float64)
    u[:, 0] = np.where(use_x, 0.0, -ax[:, 2])
    u[:, 1] = np.where(use_x, ax[:, 2], 0.0)
    u[:, 2] = np.where(use_x, -ax[:, 1], ax[:, 0])
    un = np.sqrt(np.einsum("ij,ij->i", u, u))
    u *= np.where(un > 1e-12, 1.0 / np.maximum(un, 1e-12), 1e12)[:, None]
    rots = np.empty((k, 3, 3), dtype=np.float64)
    rots[:, 0, :] = u
    rots[:, 1, 0] = ax[:, 1] * u[:, 2] - ax[:, 2] * u[:, 1]
    rots[:, 1, 1] = ax[:, 2] * u[:, 0] - ax[:, 0] * u[:, 2]
    rots[:, 1, 2] = ax[:, 0] * u[:, 1] - ax[:, 1] * u[:, 0]
    rots[:, 2, :] = ax
    return rots


def _sample_cylinder_points(
    origin: np.ndarray,
    axis: np.ndarray,
    z0: float,
    z1: float,
    dia: float,
    *,
    n_rings: int = 8,
    n_ang: int = 10,
    margin_mm: float = 0.25,
) -> np.ndarray:
    """Cached canonical local-frame cylinder sampler transformed in one BLAS matmul (exact ring ordering)."""
    u0, u1, u2, v0, v1, v2, a0, a1, a2 = _orthonormal_frame_floats(
        float(axis[0]), float(axis[1]), float(axis[2])
    )
    r = max(0.3, 0.5 * dia + margin_mm)
    n_r = max(3, n_rings)
    local = _local_cylinder_points(float(z0), float(z1), float(r), n_r, int(n_ang))
    rot = np.empty((3, 3), dtype=np.float64)
    rot[0, 0], rot[0, 1], rot[0, 2] = u0, u1, u2
    rot[1, 0], rot[1, 1], rot[1, 2] = v0, v1, v2
    rot[2, 0], rot[2, 1], rot[2, 2] = a0, a1, a2
    out = local @ rot
    out += origin
    return out


def _sample_cylinder_points_batch(
    origin: np.ndarray,
    dirs: np.ndarray,
    z0: float,
    z1: float,
    dia: float,
    *,
    n_rings: int = 8,
    n_ang: int = 6,
    margin_mm: float = 0.25,
    rots: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Vectorized batched cylinder sampler for `(K, 3)` directions sharing one `origin` -> `(K, M, 3)`."""
    r = max(0.3, 0.5 * dia + margin_mm)
    n_r = max(3, n_rings)
    local = _local_cylinder_points(float(z0), float(z1), float(r), n_r, int(n_ang))
    if rots is None:
        rots = _orthonormal_frames_batch(dirs)
    out = np.matmul(local[None, :, :], rots)
    out += origin[None, None, :]
    return out


@lru_cache(maxsize=256)
def _local_box_points(lx: float, ly: float, lz: float, pitch_mm: float) -> np.ndarray:
    """Cached canonical local-frame (M, 3) OBB shell + center-plane sample points."""
    nx = max(3, int(math.ceil(lx / pitch_mm)) + 1)
    ny = max(3, int(math.ceil(ly / pitch_mm)) + 1)
    nz = max(3, int(math.ceil(lz / pitch_mm)) + 1)
    xs = np.linspace(-0.5 * lx, 0.5 * lx, nx, dtype=np.float64)
    ys = np.linspace(-0.5 * ly, 0.5 * ly, ny, dtype=np.float64)
    zs = np.linspace(-0.5 * lz, 0.5 * lz, nz, dtype=np.float64)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    mask = (
        (gx == xs[0]) | (gx == xs[-1])
        | (gy == ys[0]) | (gy == ys[-1])
        | (gz == zs[0]) | (gz == zs[-1])
        | (gx == xs[nx // 2])
    )
    out = np.ascontiguousarray(np.column_stack((gx[mask], gy[mask], gz[mask])))
    out.setflags(write=False)
    return out


def _sample_box_points(
    center: np.ndarray,
    x_dir: np.ndarray,
    y_dir: np.ndarray,
    z_dir: np.ndarray,
    lx: float,
    ly: float,
    lz: float,
    *,
    pitch_mm: float = 8.0,
) -> np.ndarray:
    """Sample a 3D oriented bounding box surface + core grid so grips/batteries never skip thin walls."""
    local = _local_box_points(float(lx), float(ly), float(lz), float(pitch_mm))
    rot = np.array((x_dir, y_dir, z_dir), dtype=np.float64)
    out = local @ rot
    out += center
    return out


_FLEX_TH = np.linspace(0.0, 0.5 * math.pi, 22, dtype=np.float64)
_FLEX_COS_TH = np.cos(_FLEX_TH)
_FLEX_SIN_TH = np.sin(_FLEX_TH)
_FLEX_ONE_MINUS_COS = 1.0 - _FLEX_COS_TH
_FLEX_RING_COS = np.array((math.cos(0.0), math.cos(1.57), math.cos(3.14), math.cos(4.71)), dtype=np.float64) * 5.6
_FLEX_RING_SIN = np.array((math.sin(0.0), math.sin(1.57), math.sin(3.14), math.sin(4.71)), dtype=np.float64) * 5.6
_FLEX_TH.setflags(write=False)
_FLEX_COS_TH.setflags(write=False)
_FLEX_SIN_TH.setflags(write=False)
_FLEX_ONE_MINUS_COS.setflags(write=False)
_FLEX_RING_COS.setflags(write=False)
_FLEX_RING_SIN.setflags(write=False)


def _sample_flex_arc_points(
    origin: np.ndarray,
    ax: np.ndarray,
    rad_dir: np.ndarray,
    z_start: float,
    r_bend: float,
) -> np.ndarray:
    """Vectorized quarter-turn flexible shaft arc sampler matching exact ring ordering."""
    cs = origin[None, :] + (z_start + r_bend * _FLEX_SIN_TH)[:, None] * ax[None, :] + (r_bend * _FLEX_ONE_MINUS_COS)[:, None] * rad_dir[None, :]
    tangs = _FLEX_COS_TH[:, None] * ax[None, :] + _FLEX_SIN_TH[:, None] * rad_dir[None, :]
    tn = np.sqrt(np.einsum("ij,ij->i", tangs, tangs))
    inv_tn = np.where(tn < 1e-12, 0.0, 1.0 / np.maximum(tn, 1e-12))
    tangs = np.where((tn < 1e-12)[:, None], np.array((0.0, 0.0, 1.0)), tangs * inv_tn[:, None])
    use_x = np.abs(tangs[:, 0]) < 0.85
    tu = np.empty_like(tangs)
    tu[:, 0] = np.where(use_x, 0.0, -tangs[:, 2])
    tu[:, 1] = np.where(use_x, tangs[:, 2], 0.0)
    tu[:, 2] = np.where(use_x, -tangs[:, 1], tangs[:, 0])
    tun = np.sqrt(np.einsum("ij,ij->i", tu, tu))
    tu /= np.maximum(tun, 1e-12)[:, None]
    # tv = cross(tangs, tu)
    tv = np.empty_like(tangs)
    tv[:, 0] = tangs[:, 1] * tu[:, 2] - tangs[:, 2] * tu[:, 1]
    tv[:, 1] = tangs[:, 2] * tu[:, 0] - tangs[:, 0] * tu[:, 2]
    tv[:, 2] = tangs[:, 0] * tu[:, 1] - tangs[:, 1] * tu[:, 0]
    out = np.empty((22, 5, 3), dtype=np.float64)
    out[:, 0, :] = cs
    out[:, 1:, :] = cs[:, None, :] + _FLEX_RING_COS[None, :, None] * tu[:, None, :] + _FLEX_RING_SIN[None, :, None] * tv[:, None, :]
    return out.reshape(110, 3)


class _MeshXYGridAccel:
    """2D XY spatial-grid accelerator for fast zero-dependency +Z ray-parity point-in-mesh checks.

    Built once per obstacle mesh (~15 ms even on 100k-tri CAD STLs) and cached on the mesh object
    so subsequent fastener/tool probes test ~20 local triangles instead of 100,000+ (~100x faster).
    Low-poly meshes (<=48 valid triangles, e.g. boxes/plates) use a zero-overhead direct path.
    """

    def __init__(self, mesh: trimesh.Trimesh, grid_n: int = 32) -> None:
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        faces = np.asarray(mesh.faces)
        if len(verts) == 0 or len(faces) == 0:
            self.bmin = np.zeros(3, dtype=np.float64)
            self.bmax = np.zeros(3, dtype=np.float64)
            self._bm0 = self._bm1 = self._bm2 = 0.0
            self._bx0 = self._bx1 = self._bx2 = 0.0
            self._bm0_p = self._bm1_p = self._bm2_p = -1e-4
            self._bx0_p = self._bx1_p = self._bx2_p = 1e-4
            self.grid_n = 1
            self.v0 = np.empty((0, 3), dtype=np.float64)
            self._direct = True
            self._is_exact_aabb = False
            self._n_valid = 0
            self._all_zmax = -np.inf
            return

        self.bmin = verts.min(axis=0)
        self.bmax = verts.max(axis=0)
        bm0, bm1, bm2 = float(self.bmin[0]), float(self.bmin[1]), float(self.bmin[2])
        bx0, bx1, bx2 = float(self.bmax[0]), float(self.bmax[1]), float(self.bmax[2])
        self._bm0, self._bm1, self._bm2 = bm0, bm1, bm2
        self._bx0, self._bx1, self._bx2 = bx0, bx1, bx2
        self._bm0_p, self._bm1_p, self._bm2_p = bm0 - 1e-4, bm1 - 1e-4, bm2 - 1e-4
        self._bx0_p, self._bx1_p, self._bx2_p = bx0 + 1e-4, bx1 + 1e-4, bx2 + 1e-4
        self._is_exact_aabb = False

        v0 = verts[faces[:, 0]]
        v1 = verts[faces[:, 1]]
        v2 = verts[faces[:, 2]]
        e1x, e1y, e1z = v1[:, 0] - v0[:, 0], v1[:, 1] - v0[:, 1], v1[:, 2] - v0[:, 2]
        e2x, e2y, e2z = v2[:, 0] - v0[:, 0], v2[:, 1] - v0[:, 1], v2[:, 2] - v0[:, 2]
        det = e1x * e2y - e1y * e2x
        valid = np.abs(det) > 1e-12
        self.v0 = v0[valid]
        n_valid = len(self.v0)
        self._n_valid = n_valid
        if n_valid == 0:
            self.grid_n = 1
            self._direct = True
            self._all_zmax = -np.inf
            return

        e1x_v, e1y_v, e1z_v = e1x[valid], e1y[valid], e1z[valid]
        e2x_v, e2y_v, e2z_v = e2x[valid], e2y[valid], e2z[valid]
        inv_det = 1.0 / det[valid]
        v1_v = v1[valid]
        v2_v = v2[valid]
        tri_zmax = np.maximum(np.maximum(self.v0[:, 2], v1_v[:, 2]), v2_v[:, 2])
        self._all_zmax = float(tri_zmax.max())

        # Exact mathematical solid axis-aligned box detection (100% equivalent to +Z ray-parity!)
        if (
            n_valid == 4
            and len(faces) == 12
            and (bx0 - bm0) > 1e-4 and (bx1 - bm1) > 1e-4 and (bx2 - bm2) > 1e-4
        ):
            on_x = (np.abs(verts[:, 0] - bm0) < 1e-6) | (np.abs(verts[:, 0] - bx0) < 1e-6)
            on_y = (np.abs(verts[:, 1] - bm1) < 1e-6) | (np.abs(verts[:, 1] - bx1) < 1e-6)
            on_z = (np.abs(verts[:, 2] - bm2) < 1e-6) | (np.abs(verts[:, 2] - bx2) < 1e-6)
            if bool(on_x.all() and on_y.all() and on_z.all()):
                tri_areas = 0.5 * np.abs(det[valid])
                z_all_top = (np.abs(self.v0[:, 2] - bx2) < 1e-6) & (np.abs(v1_v[:, 2] - bx2) < 1e-6) & (np.abs(v2_v[:, 2] - bx2) < 1e-6)
                z_all_bot = (np.abs(self.v0[:, 2] - bm2) < 1e-6) & (np.abs(v1_v[:, 2] - bm2) < 1e-6) & (np.abs(v2_v[:, 2] - bm2) < 1e-6)
                box_xy = (bx0 - bm0) * (bx1 - bm1)
                if (
                    abs(float(tri_areas[z_all_top].sum()) - box_xy) < 1e-4 * max(1.0, box_xy)
                    and abs(float(tri_areas[z_all_bot].sum()) - box_xy) < 1e-4 * max(1.0, box_xy)
                ):
                    self._is_exact_aabb = True
                    self.grid_n = 1
                    self._direct = True
                    return

        a0 = e2y_v * inv_det
        a1 = -e2x_v * inv_det
        b0 = -e1y_v * inv_det
        b1 = e1x_v * inv_det
        v0x = self.v0[:, 0]
        v0y = self.v0[:, 1]
        v0z = self.v0[:, 2]
        cu = -(v0x * a0 + v0y * a1)
        cv = -(v0x * b0 + v0y * b1)

        # Direct zero-binning fast path for low-poly meshes (e.g. boxes have only 4 non-vertical triangles!)
        if n_valid <= 48 or grid_n <= 1:
            self.grid_n = 1
            self._direct = True
            self._s_v0z = np.ascontiguousarray(v0z)
            self._s_e1z = np.ascontiguousarray(e1z_v)
            self._s_e2z = np.ascontiguousarray(e2z_v)
            self._s_cu = np.ascontiguousarray(cu)
            self._s_cv = np.ascontiguousarray(cv)
            self._s_Mu = np.ascontiguousarray(np.vstack((a0, a1)))
            self._s_Mv = np.ascontiguousarray(np.vstack((b0, b1)))
            return

        self._direct = False
        self.grid_n = grid_n
        self.tmin_x = np.minimum(np.minimum(v0x, v1_v[:, 0]), v2_v[:, 0])
        self.tmax_x = np.maximum(np.maximum(v0x, v1_v[:, 0]), v2_v[:, 0])
        self.tmin_y = np.minimum(np.minimum(v0y, v1_v[:, 1]), v2_v[:, 1])
        self.tmax_y = np.maximum(np.maximum(v0y, v1_v[:, 1]), v2_v[:, 1])

        self.x0 = bm0 - 1e-2
        self.y0 = bm1 - 1e-2
        self.inv_dx = grid_n / max(1e-4, (bx0 - bm0) + 2e-2)
        self.inv_dy = grid_n / max(1e-4, (bx1 - bm1) + 2e-2)

        ix0 = np.clip(np.floor((self.tmin_x - self.x0) * self.inv_dx).astype(np.int32), 0, grid_n - 1)
        ix1 = np.clip(np.floor((self.tmax_x - self.x0) * self.inv_dx).astype(np.int32), 0, grid_n - 1)
        iy0 = np.clip(np.floor((self.tmin_y - self.y0) * self.inv_dy).astype(np.int32), 0, grid_n - 1)
        iy1 = np.clip(np.floor((self.tmax_y - self.y0) * self.inv_dy).astype(np.int32), 0, grid_n - 1)

        # Fully vectorized CSR binning (0 Python loops over triangles -> ~20x faster on 1M+ tri meshes!)
        single = (ix0 == ix1) & (iy0 == iy1)
        s_idx = np.flatnonzero(single).astype(np.int32)
        s_cells = (iy0[s_idx] * grid_n + ix0[s_idx]).astype(np.int32)

        m_idx = np.flatnonzero(~single).astype(np.int32)
        if len(m_idx) > 0:
            nx = (ix1[m_idx] - ix0[m_idx] + 1).astype(np.int32)
            ny = (iy1[m_idx] - iy0[m_idx] + 1).astype(np.int32)
            cnt = (nx * ny).astype(np.int64)
            total_m = int(cnt.sum())
            starts = np.cumsum(cnt) - cnt
            off = np.arange(total_m, dtype=np.int64) - np.repeat(starts, cnt)
            nx_rep = np.repeat(nx, cnt)
            cx = np.repeat(ix0[m_idx], cnt) + (off % nx_rep)
            cy = np.repeat(iy0[m_idx], cnt) + (off // nx_rep)
            m_cells = (cy * grid_n + cx).astype(np.int32)
            m_tids = np.repeat(m_idx, cnt).astype(np.int32)
            all_tids = np.concatenate((s_idx, m_tids))
            all_cells = np.concatenate((s_cells, m_cells))
        else:
            all_tids = s_idx
            all_cells = s_cells

        n_cells = grid_n * grid_n
        order = np.argsort(all_cells, kind="mergesort")
        sorted_tids = all_tids[order]
        self._sorted_tids = sorted_tids
        counts = np.bincount(all_cells, minlength=n_cells)
        self._cell_ends = np.cumsum(counts, dtype=np.int64)
        self._cell_starts = self._cell_ends - counts
        # Pre-gather contiguous per-cell SoA arrays + pre-multiplied affine barycentric matrices
        self._s_v0z = np.ascontiguousarray(v0z[sorted_tids])
        self._s_e1z = np.ascontiguousarray(e1z_v[sorted_tids])
        self._s_e2z = np.ascontiguousarray(e2z_v[sorted_tids])
        self._s_cu = np.ascontiguousarray(cu[sorted_tids])
        self._s_cv = np.ascontiguousarray(cv[sorted_tids])
        self._s_Mu = np.ascontiguousarray(np.vstack((a0[sorted_tids], a1[sorted_tids])))
        self._s_Mv = np.ascontiguousarray(np.vstack((b0[sorted_tids], b1[sorted_tids])))
        # Per-cell Z ceiling: points strictly above cell_zmax have 0 upward +Z ray hits (O(1) cull!)
        self._cell_zmax = np.full(n_cells, -np.inf, dtype=np.float64)
        non_empty = np.flatnonzero(counts > 0)
        if len(non_empty) > 0:
            s_zmax = tri_zmax[sorted_tids]
            self._cell_zmax[non_empty] = np.maximum.reduceat(s_zmax, self._cell_starts[non_empty])

    def _eval_cell_hits_xy(self, qxy: np.ndarray, qz: np.ndarray, cs: int, ce: int) -> Optional[np.ndarray]:
        """Evaluate exact +Z odd-even parity for query batch `(qxy, qz)` against contiguous slice `[cs:ce]`."""
        u = qxy @ self._s_Mu[:, cs:ce]
        u += self._s_cu[cs:ce]
        in_tri = (u >= 0.0) & (u <= 1.0)
        if not in_tri.any():
            return None
        v = qxy @ self._s_Mv[:, cs:ce]
        v += self._s_cv[cs:ce]
        in_tri &= (v >= 0.0)
        in_tri &= ((u + v) <= 1.0)
        if not in_tri.any():
            return None
        # Sparse z_hit evaluation strictly on the ~1% hit pairs (avoids dense (P, T) float64 matrices!)
        pi, ti = np.nonzero(in_tri)
        t_abs = cs + ti
        z_hit = self._s_v0z[t_abs] + u[pi, ti] * self._s_e1z[t_abs] + v[pi, ti] * self._s_e2z[t_abs]
        above = z_hit > qz[pi]
        if not above.any():
            return None
        parity = np.bincount(pi[above], minlength=len(qz))
        return (parity & 1) == 1

    def _eval_cell_hits(self, qb: np.ndarray, cs: int, ce: int) -> Optional[np.ndarray]:
        """Evaluate exact +Z odd-even parity for query batch `qb` against contiguous cell slice `[cs:ce]`."""
        return self._eval_cell_hits_xy(qb[:, :2], qb[:, 2], cs, ce)

    def _filter_candidates(self, pts: np.ndarray) -> np.ndarray:
        px = pts[:, 0]
        py = pts[:, 1]
        pz = pts[:, 2]
        in_box = (
            (px >= self._bm0_p) & (px <= self._bx0_p)
            & (py >= self._bm1_p) & (py <= self._bx1_p)
            & (pz >= self._bm2_p) & (pz < self._all_zmax)
        )
        return np.flatnonzero(in_box)

    def contains(self, pts: np.ndarray) -> np.ndarray:
        n_pts = len(pts)
        if n_pts == 0 or self._n_valid == 0:
            return np.zeros(n_pts, dtype=bool)
        if self._is_exact_aabb:
            px = pts[:, 0]
            py = pts[:, 1]
            pz = pts[:, 2]
            return (
                (px >= self._bm0 - 1.37e-4) & (px <= self._bx0 - 1.37e-4)
                & (py >= self._bm1 - 2.11e-4) & (py <= self._bx1 - 2.11e-4)
                & (pz >= self._bm2) & (pz < self._bx2)
            )
        out = np.zeros(n_pts, dtype=bool)
        cand_idx = self._filter_candidates(pts)
        n_cand = len(cand_idx)
        if n_cand == 0:
            return out

        q_sub = pts[cand_idx]
        qxy = np.empty((n_cand, 2), dtype=np.float64)
        qxy[:, 0] = q_sub[:, 0] + 1.37e-4
        qxy[:, 1] = q_sub[:, 1] + 2.11e-4
        qz = q_sub[:, 2]

        if self._direct:
            cell_hits = self._eval_cell_hits_xy(qxy, qz, 0, self._n_valid)
            if cell_hits is not None:
                out[cand_idx] = cell_hits
            return out

        gn = self.grid_n
        gx = np.clip(np.floor((qxy[:, 0] - self.x0) * self.inv_dx).astype(np.int32), 0, gn - 1)
        gy = np.clip(np.floor((qxy[:, 1] - self.y0) * self.inv_dy).astype(np.int32), 0, gn - 1)
        cell_ids = gy * gn + gx

        c_starts = self._cell_starts
        c_ends = self._cell_ends
        c_zmax = self._cell_zmax

        cid0 = int(cell_ids[0])
        if n_cand == 1 or bool((cell_ids == cid0).all()):
            cs = int(c_starts[cid0])
            ce = int(c_ends[cid0])
            if ce > cs and float(qz.min()) < float(c_zmax[cid0]):
                cell_hits = self._eval_cell_hits_xy(qxy, qz, cs, ce)
                if cell_hits is not None:
                    out[cand_idx] = cell_hits
            return out

        # Group query points by 2D grid cell so each cell evaluates a contiguous zero-copy triangle slice
        order = np.argsort(cell_ids)
        sorted_c = cell_ids[order]
        splits = np.flatnonzero(np.diff(sorted_c)) + 1
        starts = np.concatenate(([0], splits))
        ends = np.concatenate((splits, [n_cand]))
        hits = np.zeros(n_cand, dtype=bool)

        for s, e in zip(starts.tolist(), ends.tolist()):
            cid = int(sorted_c[s])
            cs = int(c_starts[cid])
            ce = int(c_ends[cid])
            if ce <= cs:
                continue
            q_loc_idx = order[s:e]
            qzb = qz[q_loc_idx]
            if float(qzb.min()) >= float(c_zmax[cid]):
                continue
            cell_hits = self._eval_cell_hits_xy(qxy[q_loc_idx], qzb, cs, ce)
            if cell_hits is not None:
                hits[q_loc_idx] = cell_hits

        out[cand_idx] = hits
        return out

    def contains_first(self, pts: np.ndarray) -> Optional[int]:
        """Early-exit variant returning the earliest point index inside the mesh (or None)."""
        n_pts = len(pts)
        if n_pts == 0 or self._n_valid == 0:
            return None
        if self._is_exact_aabb:
            px = pts[:, 0]
            m = (px >= self._bm0 - 1.37e-4) & (px <= self._bx0 - 1.37e-4)
            if not m.any():
                return None
            py = pts[:, 1]
            m &= (py >= self._bm1 - 2.11e-4) & (py <= self._bx1 - 2.11e-4)
            if not m.any():
                return None
            pz = pts[:, 2]
            m &= (pz >= self._bm2) & (pz < self._bx2)
            if m.any():
                return int(np.argmax(m))
            return None
        cand_idx = self._filter_candidates(pts)
        n_cand = len(cand_idx)
        if n_cand == 0:
            return None

        q_sub = pts[cand_idx]
        qxy = np.empty((n_cand, 2), dtype=np.float64)
        qxy[:, 0] = q_sub[:, 0] + 1.37e-4
        qxy[:, 1] = q_sub[:, 1] + 2.11e-4
        qz = q_sub[:, 2]

        if self._direct:
            cell_hits = self._eval_cell_hits_xy(qxy, qz, 0, self._n_valid)
            if cell_hits is not None and cell_hits.any():
                return int(cand_idx[int(np.argmax(cell_hits))])
            return None

        gn = self.grid_n
        gx = np.clip(np.floor((qxy[:, 0] - self.x0) * self.inv_dx).astype(np.int32), 0, gn - 1)
        gy = np.clip(np.floor((qxy[:, 1] - self.y0) * self.inv_dy).astype(np.int32), 0, gn - 1)
        cell_ids = gy * gn + gx

        c_starts = self._cell_starts
        c_ends = self._cell_ends
        c_zmax = self._cell_zmax

        cid0 = int(cell_ids[0])
        if n_cand == 1 or bool((cell_ids == cid0).all()):
            cs = int(c_starts[cid0])
            ce = int(c_ends[cid0])
            if ce > cs and float(qz.min()) < float(c_zmax[cid0]):
                cell_hits = self._eval_cell_hits_xy(qxy, qz, cs, ce)
                if cell_hits is not None and cell_hits.any():
                    return int(cand_idx[int(np.argmax(cell_hits))])
            return None

        order = np.argsort(cell_ids, kind="mergesort")
        sorted_c = cell_ids[order]
        splits = np.flatnonzero(np.diff(sorted_c)) + 1
        starts = np.concatenate(([0], splits))
        ends = np.concatenate((splits, [n_cand]))

        # Visit cells in ascending order of earliest query index; stop once no remaining cell can beat best_hit!
        first_pos = order[starts]
        cell_visit = np.argsort(first_pos)
        best_local = n_cand
        for ci in cell_visit.tolist():
            if int(first_pos[ci]) >= best_local:
                break
            s = int(starts[ci])
            e = int(ends[ci])
            cid = int(sorted_c[s])
            cs = int(c_starts[cid])
            ce = int(c_ends[cid])
            if ce <= cs:
                continue
            q_loc_idx = order[s:e]
            qzb = qz[q_loc_idx]
            if float(qzb.min()) >= float(c_zmax[cid]):
                continue
            cell_hits = self._eval_cell_hits_xy(qxy[q_loc_idx], qzb, cs, ce)
            if cell_hits is not None and cell_hits.any():
                cand_local = int(q_loc_idx[int(np.argmax(cell_hits))])
                if cand_local < best_local:
                    best_local = cand_local
        return int(cand_idx[best_local]) if best_local < n_cand else None


def _get_mesh_accel(mesh: trimesh.Trimesh) -> _MeshXYGridAccel:
    acc = mesh.metadata.get("_veriment_xy_accel")
    if acc is None:
        nf = len(mesh.faces)
        gn = 64 if nf > 8000 else (32 if nf > 256 else 8)
        acc = _MeshXYGridAccel(mesh, grid_n=gn)
        mesh.metadata["_veriment_xy_accel"] = acc
    return acc


def _mesh_fingerprint(mesh: trimesh.Trimesh) -> str:
    """Fast (<0.5 ms), exact full-vertex content fingerprint for dirty-body detection across CAD iterations."""
    v = np.ascontiguousarray(mesh.vertices, dtype=np.float32)
    f = np.ascontiguousarray(mesh.faces, dtype=np.uint32)
    h = hashlib.blake2b(digest_size=12)
    h.update(f"{len(v)}:{len(f)}".encode("ascii"))
    if len(v) > 0:
        h.update(v.tobytes())
    if len(f) > 0:
        step_f = max(1, len(f) // 2048)
        h.update(f[::step_f].tobytes())
    return h.hexdigest()


def _changed_triangles_aabb(
    prev_v: np.ndarray,
    prev_f: np.ndarray,
    curr_v: np.ndarray,
    curr_f: np.ndarray,
    pad_mm: float = 2.0,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Compute 100%-conservative AABB enclosing ALL geometry differences between two triangle meshes.

    Works on BOTH identical-topology parametric edits (~1 ms) and arbitrary B-Rep re-tessellations
    (~10 ms via exact quantized triangle-vertex hashing) with zero false negatives.
    """
    if len(prev_f) == 0 and len(curr_f) == 0:
        return None
    if len(prev_f) == 0:
        return curr_v.min(axis=0).astype(np.float64) - pad_mm, curr_v.max(axis=0).astype(np.float64) + pad_mm
    if len(curr_f) == 0:
        return prev_v.min(axis=0).astype(np.float64) - pad_mm, prev_v.max(axis=0).astype(np.float64) + pad_mm

    # Fast exact path when face topology matches
    if prev_f.shape == curr_f.shape and prev_v.shape == curr_v.shape and np.array_equal(prev_f, curr_f):
        moved = np.any(np.abs(curr_v - prev_v) > 1e-4, axis=1)
        if not np.any(moved):
            return None
        dirty_tris = moved[curr_f].any(axis=1)
        idx_u = np.unique(curr_f[dirty_tris])
        pts = np.vstack([prev_v[idx_u], curr_v[idx_u]])
        return pts.min(axis=0).astype(np.float64) - pad_mm, pts.max(axis=0).astype(np.float64) + pad_mm

    # General B-Rep re-tessellation path: exact per-triangle quantized vertex hash diff
    def _tri_hashes(v_arr: np.ndarray, f_arr: np.ndarray) -> np.ndarray:
        q = np.rint(v_arr * 20.0).astype(np.int64)
        vh = (
            (q[:, 0] * np.int64(73856093))
            ^ (q[:, 1] * np.int64(19349663))
            ^ (q[:, 2] * np.int64(83492791))
        )
        th = np.sort(vh[f_arr], axis=1)
        return (
            (th[:, 0] * np.int64(2654435761))
            ^ (th[:, 1] * np.int64(2246822519))
            ^ (th[:, 2] * np.int64(3266489917))
        )

    hp = _tri_hashes(prev_v, prev_f)
    hc = _tri_hashes(curr_v, curr_f)
    diff_c = ~np.isin(hc, hp)
    diff_p = ~np.isin(hp, hc)
    if not np.any(diff_c) and not np.any(diff_p):
        return None
    pts_list: List[np.ndarray] = []
    if np.any(diff_c):
        pts_list.append(curr_v[np.unique(curr_f[diff_c])])
    if np.any(diff_p):
        pts_list.append(prev_v[np.unique(prev_f[diff_p])])
    pts = np.vstack(pts_list)
    return pts.min(axis=0).astype(np.float64) - pad_mm, pts.max(axis=0).astype(np.float64) + pad_mm


def _catalog_max_extents() -> Tuple[float, float, float]:
    min_ax = -115.0  # Covers right_angle_drill_attachment roll=180 deg hanging battery (-109 mm) + back-nut
    max_ax = 490.0
    max_rad = 333.0  # Covers right_angle_drill_attachment battery diagonal hypot(301, 137)=330.7 mm + margin
    for tp in TOOL_CATALOG:
        for seg in tp.axial_segments:
            max_ax = max(max_ax, float(seg[1]) + 10.0)
            max_rad = max(max_rad, float(seg[2]) * 0.5 + 10.0)
        if tp.fixed_radial_body:
            max_ax = max(max_ax, float(tp.fixed_radial_body[0]) + float(tp.fixed_radial_body[2]) + 10.0)
            max_rad = max(max_rad, float(tp.fixed_radial_body[1]) + float(tp.fixed_radial_body[2]) * 0.5 + 10.0)
        if tp.radial_handle:
            max_rad = max(max_rad, float(tp.radial_handle[1]) + float(tp.radial_handle[2]) * 0.5 + 10.0)
        if tp.pistol_grip:
            max_ax = max(max_ax, float(tp.pistol_grip[0]) + float(tp.pistol_grip[2]) + 10.0)
            max_rad = max(max_rad, float(tp.pistol_grip[1]) + float(tp.pistol_grip[3]) * 0.5 + 10.0)
    return min_ax, max_ax, max_rad


_MIN_SWEPT_AXIAL_MM, _MAX_SWEPT_AXIAL_MM, _MAX_SWEPT_RADIAL_MM = _catalog_max_extents()

# Exact conservative union of cylinders for the smart open fast-path (electric_screwdriver + cordless_drill + manual_hex_driver, >=1.5 mm margin)
_OPEN_FAST_CYLINDERS: Tuple[Tuple[float, float, float], ...] = (
    (-0.5, 37.5, 7.5),     # Bit shafts (max r=6.0 + 1.5)
    (34.5, 47.5, 20.0),    # electric_screwdriver body start (r=18.5 + 1.5)
    (44.5, 216.5, 29.0),   # cordless_drill barrel (r=27.25 + 1.75)
    (101.5, 190.5, 166.0), # cordless_drill pistol grip + battery pack (r=164.3 + 1.7)
)


def _fastener_swept_aabb(origin: np.ndarray, axis: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Conservative AABB enclosing ALL tool envelopes (axial reach + radial handles/swings + back-nut)."""
    ax = axis / max(_norm3(axis), 1e-12)
    p0 = origin + ax * _MIN_SWEPT_AXIAL_MM
    p1 = origin + ax * _MAX_SWEPT_AXIAL_MM
    perp_ext = _MAX_SWEPT_RADIAL_MM * np.sqrt(np.maximum(0.0, 1.0 - ax * ax))
    return np.minimum(p0, p1) - perp_ext - 2.0, np.maximum(p0, p1) + perp_ext + 2.0


def _aabb_intersects_cylinder(
    dmin: np.ndarray,
    dmax: np.ndarray,
    origin: np.ndarray,
    ax: np.ndarray,
    z_lo: float,
    z_hi: float,
    radius: float,
) -> bool:
    """100%-conservative (exact for axis-aligned axes) AABB-vs-finite-cylinder intersection test.

    Eliminates the sqrt(2) corner over-approximation of AABB-vs-AABB checks on radial tool sweeps
    while guaranteeing ZERO false negatives for arbitrary 3D fastener axes.
    """
    bm0, bm1, bm2 = float(dmin[0]), float(dmin[1]), float(dmin[2])
    bx0, bx1, bx2 = float(dmax[0]), float(dmax[1]), float(dmax[2])
    o0, o1, o2 = float(origin[0]), float(origin[1]), float(origin[2])
    u0, u1, u2, v0, v1, v2, a0, a1, a2 = _orthonormal_frame_floats(float(ax[0]), float(ax[1]), float(ax[2]))

    # 1. Exact axial projection slab [z_lo, z_hi]
    t_min = (a0 * (bm0 if a0 >= 0.0 else bx0) - a0 * o0) + (a1 * (bm1 if a1 >= 0.0 else bx1) - a1 * o1) + (a2 * (bm2 if a2 >= 0.0 else bx2) - a2 * o2)
    t_max = (a0 * (bx0 if a0 >= 0.0 else bm0) - a0 * o0) + (a1 * (bx1 if a1 >= 0.0 else bm1) - a1 * o1) + (a2 * (bx2 if a2 >= 0.0 else bm2) - a2 * o2)
    if t_max < z_lo or t_min > z_hi:
        return False

    # 2. Exact perpendicular distance lower bound in orthonormal (u, v) frame (EXACT for axis-aligned ax!)
    u_min = (u0 * (bm0 if u0 >= 0.0 else bx0) - u0 * o0) + (u1 * (bm1 if u1 >= 0.0 else bx1) - u1 * o1) + (u2 * (bm2 if u2 >= 0.0 else bx2) - u2 * o2)
    u_max = (u0 * (bx0 if u0 >= 0.0 else bm0) - u0 * o0) + (u1 * (bx1 if u1 >= 0.0 else bm1) - u1 * o1) + (u2 * (bx2 if u2 >= 0.0 else bm2) - u2 * o2)
    du = u_min if u_min > 0.0 else (-u_max if u_max < 0.0 else 0.0)
    v_min = (v0 * (bm0 if v0 >= 0.0 else bx0) - v0 * o0) + (v1 * (bm1 if v1 >= 0.0 else bx1) - v1 * o1) + (v2 * (bm2 if v2 >= 0.0 else bx2) - v2 * o2)
    v_max = (v0 * (bx0 if v0 >= 0.0 else bm0) - v0 * o0) + (v1 * (bx1 if v1 >= 0.0 else bm1) - v1 * o1) + (v2 * (bx2 if v2 >= 0.0 else bm2) - v2 * o2)
    dv = v_min if v_min > 0.0 else (-v_max if v_max < 0.0 else 0.0)
    r2 = radius * radius
    if du * du + dv * dv > r2:
        return False

    # 3. 45-deg rotated perpendicular frame (tightens arbitrary non-axis-aligned tilted axes too, still 100% conservative)
    if abs(a0) < 0.999999 and abs(a1) < 0.999999 and abs(a2) < 0.999999:
        inv_s2 = 0.7071067811865475
        p0, p1, p2 = (u0 + v0) * inv_s2, (u1 + v1) * inv_s2, (u2 + v2) * inv_s2
        q0, q1, q2 = (u0 - v0) * inv_s2, (u1 - v1) * inv_s2, (u2 - v2) * inv_s2
        p_min = (p0 * (bm0 if p0 >= 0.0 else bx0) - p0 * o0) + (p1 * (bm1 if p1 >= 0.0 else bx1) - p1 * o1) + (p2 * (bm2 if p2 >= 0.0 else bx2) - p2 * o2)
        p_max = (p0 * (bx0 if p0 >= 0.0 else bm0) - p0 * o0) + (p1 * (bx1 if p1 >= 0.0 else bm1) - p1 * o1) + (p2 * (bx2 if p2 >= 0.0 else bm2) - p2 * o2)
        dp = p_min if p_min > 0.0 else (-p_max if p_max < 0.0 else 0.0)
        q_min = (q0 * (bm0 if q0 >= 0.0 else bx0) - q0 * o0) + (q1 * (bm1 if q1 >= 0.0 else bx1) - q1 * o1) + (q2 * (bm2 if q2 >= 0.0 else bx2) - q2 * o2)
        q_max = (q0 * (bx0 if q0 >= 0.0 else bm0) - q0 * o0) + (q1 * (bx1 if q1 >= 0.0 else bm1) - q1 * o1) + (q2 * (bx2 if q2 >= 0.0 else bm2) - q2 * o2)
        dq = q_min if q_min > 0.0 else (-q_max if q_max < 0.0 else 0.0)
        if dp * dp + dq * dq > r2:
            return False
    return True


def _fastener_hit_by_dirty_aabb(
    f: Dict[str, Any],
    origin: np.ndarray,
    ax: np.ndarray,
    dmin: np.ndarray,
    dmax: np.ndarray,
    *,
    use_open_envelope: bool,
) -> bool:
    """Return True iff `dirty_aabb` intersects the fastener's conservative evaluated tool envelope."""
    if f.get("back_nut") == "loose" and f.get("back_nut_origin_xyz") is not None:
        bn_org = np.asarray(f["back_nut_origin_xyz"], dtype=np.float64)
        if _aabb_intersects_cylinder(dmin, dmax, bn_org, -ax, -1.0, 30.0, 13.0):
            return True
    if use_open_envelope:
        for z_lo, z_hi, rad in _OPEN_FAST_CYLINDERS:
            if _aabb_intersects_cylinder(dmin, dmax, origin, ax, z_lo, z_hi, rad):
                return True
        return False
    return _aabb_intersects_cylinder(dmin, dmax, origin, ax, _MIN_SWEPT_AXIAL_MM, _MAX_SWEPT_AXIAL_MM, _MAX_SWEPT_RADIAL_MM)


# Prepared obstacle entry: (name, accel, bmin_x, bmin_y, bmin_z, bmax_x, bmax_y, bmax_z)
_PrepObs = Tuple[str, _MeshXYGridAccel, float, float, float, float, float, float]


def _prepare_obstacles(obstacles: Dict[str, trimesh.Trimesh] | Sequence[_PrepObs]) -> List[_PrepObs]:
    """Extract cached accel + scalar bounds once so inner loops NEVER call trimesh.caching.verify()!"""
    if isinstance(obstacles, list):
        return obstacles
    out: List[_PrepObs] = []
    for bname, mesh in obstacles.items():
        if mesh is None or len(mesh.faces) == 0:
            continue
        acc = _get_mesh_accel(mesh)
        out.append((bname, acc, acc._bm0, acc._bm1, acc._bm2, acc._bx0, acc._bx1, acc._bx2))
    return out


def _points_in_mesh_numpy(mesh: trimesh.Trimesh, pts: np.ndarray) -> np.ndarray:
    """Zero-dependency cached 2D-grid vectorized +Z odd-even ray-parity point-in-mesh check."""
    if len(pts) == 0 or len(mesh.faces) == 0:
        return np.zeros(len(pts), dtype=bool)
    return _get_mesh_accel(mesh).contains(pts)


def _check_points_against_obstacles(
    pts: np.ndarray,
    obstacles: Dict[str, trimesh.Trimesh] | Sequence[_PrepObs],
    ignore_bodies: Sequence[str] | FrozenSet[str] = (),
) -> Optional[Tuple[str, float, np.ndarray]]:
    """Return `(blocker_name, first_hit_index_frac, hit_xyz)` if any point is inside an obstacle."""
    n_pts = len(pts)
    if n_pts == 0:
        return None
    if not ignore_bodies:
        ign: Any = ()
    elif isinstance(ignore_bodies, (set, frozenset)):
        ign = ignore_bodies
    else:
        ign = set(ignore_bodies)
    prep = _prepare_obstacles(obstacles)
    if not prep:
        return None
    pmin = pts.min(axis=0)
    pmax = pts.max(axis=0)
    pmin0, pmin1, pmin2 = float(pmin[0]), float(pmin[1]), float(pmin[2])
    pmax0, pmax1, pmax2 = float(pmax[0]), float(pmax[1]), float(pmax[2])

    for bname, acc, bm0, bm1, bm2, bx0, bx1, bx2 in prep:
        if ign and bname in ign:
            continue
        if (
            pmax0 <= bm0 + 0.15 or pmin0 >= bx0 - 0.15
            or pmax1 <= bm1 + 0.15 or pmin1 >= bx1 - 0.15
            or pmax2 <= bm2 + 0.15 or pmin2 >= bx2 - 0.15
        ):
            continue
        hit_idx = acc.contains_first(pts)
        if hit_idx is not None:
            return bname, float(hit_idx) / max(1, n_pts), np.asarray(pts[hit_idx], dtype=np.float64)
    return None


def _cylinder_sweep_aabb(
    center: np.ndarray,
    ax: np.ndarray,
    ax_lo: float,
    ax_hi: float,
    r_rad: float,
) -> Tuple[float, float, float, float, float, float]:
    """Conservative AABB enclosing a cylinder centered at `center` along unit `ax` over `[ax_lo, ax_hi]` with radius `r_rad`."""
    a0, a1, a2 = float(ax[0]), float(ax[1]), float(ax[2])
    c0, c1, c2 = float(center[0]), float(center[1]), float(center[2])
    p0x, p1x = c0 + a0 * ax_lo, c0 + a0 * ax_hi
    p0y, p1y = c1 + a1 * ax_lo, c1 + a1 * ax_hi
    p0z, p1z = c2 + a2 * ax_lo, c2 + a2 * ax_hi
    ex = r_rad * math.sqrt(max(0.0, 1.0 - a0 * a0))
    ey = r_rad * math.sqrt(max(0.0, 1.0 - a1 * a1))
    ez = r_rad * math.sqrt(max(0.0, 1.0 - a2 * a2))
    return (
        min(p0x, p1x) - ex,
        min(p0y, p1y) - ey,
        min(p0z, p1z) - ez,
        max(p0x, p1x) + ex,
        max(p0y, p1y) + ey,
        max(p0z, p1z) + ez,
    )


def _check_cylinder_against_obstacles(
    origin: np.ndarray,
    axis: np.ndarray,
    z0: float,
    z1: float,
    dia: float,
    prep_obs: Sequence[_PrepObs],
    *,
    n_rings: int = 8,
    n_ang: int = 10,
    margin_mm: float = 0.25,
) -> Optional[Tuple[str, float, np.ndarray]]:
    """Analytic cylinder-AABB pre-filter BEFORE sampling points (skips 100% of sampling & min/max when clear!)."""
    if not prep_obs:
        return None
    r = max(0.3, 0.5 * dia + margin_mm)
    cmin0, cmin1, cmin2, cmax0, cmax1, cmax2 = _cylinder_sweep_aabb(origin, axis, z0, z1, r)
    cand_obs = [
        o for o in prep_obs
        if not (
            cmax0 <= o[2] + 0.15 or cmin0 >= o[5] - 0.15
            or cmax1 <= o[3] + 0.15 or cmin1 >= o[6] - 0.15
            or cmax2 <= o[4] + 0.15 or cmin2 >= o[7] - 0.15
        )
    ]
    if not cand_obs:
        return None
    pts = _sample_cylinder_points(origin, axis, z0, z1, dia, n_rings=n_rings, n_ang=n_ang, margin_mm=margin_mm)
    return _check_points_against_obstacles(pts, cand_obs, _EMPTY_FSET)


def _evaluate_single_tool(
    tool: ToolProfile,
    origin: np.ndarray,
    axis: np.ndarray,
    obstacles: Dict[str, trimesh.Trimesh] | Sequence[_PrepObs],
    ignore_bodies: Sequence[str] | FrozenSet[str],
    *,
    head_dia_mm: float = 5.5,
) -> Dict[str, Any]:
    """Test whether a specific physical tool envelope fits without colliding with obstacles."""
    prep_raw = _prepare_obstacles(obstacles)
    if ignore_bodies:
        ign = ignore_bodies if isinstance(ignore_bodies, (set, frozenset)) else frozenset(ignore_bodies)
        prep_obs = [o for o in prep_raw if o[0] not in ign]
    else:
        prep_obs = prep_raw
    u, v, ax = _orthonormal_frame(axis)

    # Case A: Tilted driver (e.g. ball-end hex at 18-22 deg) -> test 12 azimuths with <=3.0 mm ring spacing (never jumps thin walls!)
    if tool.tilt_deg > 1.0:
        rad = math.radians(tool.tilt_deg)
        cos_rad = math.cos(rad)
        sin_rad = math.sin(rad)
        first_blocker = None
        clear_az_list: List[Tuple[int, np.ndarray, np.ndarray]] = []
        for k in range(12):
            az = 2.0 * math.pi * k / 12.0
            hdir_k = math.cos(az) * u + math.sin(az) * v
            dir_k = cos_rad * ax + sin_rad * hdir_k
            hit_k = None
            for seg_i, (z0, z1, dia) in enumerate(tool.axial_segments):
                n_r = max(8, int(math.ceil((z1 - z0) / 3.0)) + 1)
                pad = 0.25 if seg_i == 0 else 1.5  # subtle grip clearance on handle segment
                hit_k = _check_cylinder_against_obstacles(origin, dir_k, z0, z1, dia, prep_obs, n_rings=n_r, n_ang=8, margin_mm=pad)
                if hit_k is not None:
                    break
            # If this is a T-handle (ball_end_t_handle_150), also verify its 88 mm crossbar clears!
            if hit_k is None and tool.tool_id == "ball_end_t_handle_150":
                z_top = tool.axial_segments[-1][1] - 8.0
                bar_ctr = origin + dir_k * z_top
                bar_dir = _cross3(dir_k, hdir_k)
                bar_n = _norm3(bar_dir)
                if bar_n > 1e-6:
                    bar_dir = bar_dir / bar_n
                    hit_k = _check_cylinder_against_obstacles(bar_ctr - bar_dir * 44.0, bar_dir, 0.0, 88.0, 15.0, prep_obs, n_rings=24, n_ang=6, margin_mm=0.25)
            if hit_k is None:
                clear_az_list.append((k, hdir_k, dir_k))
            elif first_blocker is None:
                first_blocker = hit_k
        if clear_az_list:
            # Pick center of largest contiguous clear azimuth sector (maximizes real swing & visual margin)
            clear_set = {item[0] for item in clear_az_list}
            flags = [(i in clear_set) for i in range(12)]
            doubled = flags + flags
            best_run, best_start, cur_run, cur_start = 0, clear_az_list[0][0], 0, 0
            for ci_k, ok in enumerate(doubled):
                if ok:
                    if cur_run == 0:
                        cur_start = ci_k
                    cur_run += 1
                    if cur_run > best_run:
                        best_run, best_start = min(cur_run, 12), cur_start
                else:
                    cur_run = 0
            k_best = int((best_start + best_run * 0.5) % 12)
            az_best = 2.0 * math.pi * k_best / 12.0
            hdir_best = math.cos(az_best) * u + math.sin(az_best) * v
            return {
                "tool_id": tool.tool_id,
                "fits": True,
                "clear_azimuth_deg": round(math.degrees(az_best), 1),
                "handle_dir": [round(float(x), 4) for x in hdir_best],
            }
        bname, _, hxyz = first_blocker or ("obstacle", 0.0, origin)
        return {
            "tool_id": tool.tool_id,
            "fits": False,
            "blocked_by": bname,
            "blocked_dist_mm": round(float(np.dot(hxyz - origin, ax)), 1),
            "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
        }

    # Case B: Flexible drill shaft -> check rigid nose + curved escape arc along 8 azimuths (<=3.0 mm pitch)
    if tool.flex_bend_radius_mm > 1.0:
        for z0, z1, dia in tool.axial_segments:
            n_r = max(8, int(math.ceil((z1 - z0) / 3.0)) + 1)
            hit = _check_cylinder_against_obstacles(origin, ax, z0, z1, dia, prep_obs, n_rings=n_r, n_ang=8, margin_mm=0.25)
            if hit is not None:
                bname, _, hxyz = hit
                return {
                    "tool_id": tool.tool_id,
                    "fits": False,
                    "blocked_by": bname,
                    "blocked_dist_mm": round(float(np.dot(hxyz - origin, ax)), 1),
                    "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
                }
        r_bend = tool.flex_bend_radius_mm
        z_start = tool.axial_segments[-1][1]
        # Pre-filter obstacles against full 360-deg flex bend + tail sweep AABB once
        sw_min0, sw_min1, sw_min2, sw_max0, sw_max1, sw_max2 = _cylinder_sweep_aabb(
            origin, ax, z_start - 8.0, z_start + r_bend + 8.0, r_bend + 86.0 + 8.0
        )
        obs_b = [
            o for o in prep_obs
            if not (
                sw_max0 <= o[2] + 0.15 or sw_min0 >= o[5] - 0.15
                or sw_max1 <= o[3] + 0.15 or sw_min1 >= o[6] - 0.15
                or sw_max2 <= o[4] + 0.15 or sw_min2 >= o[7] - 0.15
            )
        ]
        first_blocker = None
        for k in range(8):
            az = 2.0 * math.pi * k / 8.0
            rad_dir = math.cos(az) * u + math.sin(az) * v
            if not obs_b:
                return {
                    "tool_id": tool.tool_id,
                    "fits": True,
                    "clear_azimuth_deg": round(math.degrees(az), 1),
                    "handle_dir": [round(float(x), 4) for x in rad_dir],
                }
            # Quarter-turn bend (22 rings ≈ 3.4 mm arc pitch) + 85 mm tail out of trench
            arc_arr = _sample_flex_arc_points(origin, ax, rad_dir, z_start, r_bend)
            tail_base = origin + ax * (z_start + r_bend) + rad_dir * r_bend
            tail_pts = _sample_cylinder_points(tail_base, rad_dir, 3.0, 85.0, 14.0, n_rings=26, n_ang=6, margin_mm=0.25)
            all_pts = np.vstack((arc_arr, tail_pts))
            hit = _check_points_against_obstacles(all_pts, obs_b, _EMPTY_FSET)
            if hit is None:
                return {
                    "tool_id": tool.tool_id,
                    "fits": True,
                    "clear_azimuth_deg": round(math.degrees(az), 1),
                    "handle_dir": [round(float(x), 4) for x in rad_dir],
                }
            if first_blocker is None:
                first_blocker = hit
        bname, _, hxyz = first_blocker or ("obstacle", 0.0, origin)
        return {
            "tool_id": tool.tool_id,
            "fits": False,
            "blocked_by": bname,
            "blocked_dist_mm": round(float(np.dot(hxyz - origin, ax)), 1),
            "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
        }

    # Case C: Straight axial segments (<=3.0 mm pitch so thin sheet-metal walls & rails are NEVER skipped!)
    # Check shaft/bit with +0.25 mm positive margin; check wide hand-held handles (>=24 mm) with +1.5 mm knuckle margin.
    for seg_i, (z0, z1, dia) in enumerate(tool.axial_segments):
        eff_dia = dia
        n_rings = max(6, int(math.ceil((z1 - z0) / 3.0)) + 1)
        pad = 1.5 if (seg_i == len(tool.axial_segments) - 1 and dia >= 24.0 and tool.pistol_grip is None and tool.fixed_radial_body is None and tool.radial_handle is None) else 0.25
        hit = _check_cylinder_against_obstacles(origin, ax, z0, z1, eff_dia, prep_obs, n_rings=n_rings, n_ang=10, margin_mm=pad)
        if hit is not None:
            bname, _, hxyz = hit
            # Pick a non-colliding pistol-grip azimuth when a drill fails axially so blocked preview has no fake secondary grip clash!
            best_hdir = None
            if tool.pistol_grip is not None:
                gz, glen, gdia, blen, bh = tool.pistol_grip
                g_org = origin + ax * gz
                for k_h in range(8):
                    az_h = 2.0 * math.pi * k_h / 8.0
                    d_h = math.cos(az_h) * u + math.sin(az_h) * v
                    if _check_cylinder_against_obstacles(g_org, d_h, 16.0, glen + 22.0, gdia, prep_obs, n_rings=10, n_ang=6, margin_mm=0.25) is None:
                        best_hdir = [round(float(x), 4) for x in d_h]
                        break
                if best_hdir is None:
                    best_hdir = [round(float(x), 4) for x in u]
            return {
                "tool_id": tool.tool_id,
                "fits": False,
                "blocked_by": bname,
                "blocked_dist_mm": round(float(np.dot(hxyz - origin, ax)), 1),
                "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
                "handle_dir": best_hdir,
            }

    # Case D: Radial swing sweep for right-angle bit ratchet / hex L-key (<=3.0 mm pitch, 24 azimuths!)
    if tool.radial_handle is not None:
        hz, hlen, hdia, min_arc_deg = tool.radial_handle
        n_az = 24  # 15 deg resolution
        step_deg = 360.0 / n_az
        h_origin = origin + ax * hz
        r_h = max(0.3, 0.5 * hdia + 0.25)
        sw_min0, sw_min1, sw_min2, sw_max0, sw_max1, sw_max2 = _cylinder_sweep_aabb(
            h_origin, ax, -r_h - 0.5, r_h + 0.5, hlen + r_h + 0.5
        )
        obs_d = [
            o for o in prep_obs
            if not (
                sw_max0 < o[2] - 0.1 or sw_min0 > o[5] + 0.1
                or sw_max1 < o[3] - 0.1 or sw_min1 > o[6] + 0.1
                or sw_max2 < o[4] - 0.1 or sw_min2 > o[7] + 0.1
            )
        ]
        az_blocked = np.zeros(n_az, dtype=bool)
        first_blocker: Optional[Tuple[str, float, np.ndarray]] = None
        if obs_d:
            n_r_h = max(12, int(math.ceil((hlen - 5.0) / 3.0)) + 1)
            n_per = n_r_h * 7
            az_angles = np.linspace(0.0, 2.0 * math.pi, n_az, endpoint=False, dtype=np.float64)
            az_dirs_arr = np.cos(az_angles)[:, None] * u[None, :] + np.sin(az_angles)[:, None] * v[None, :]
            all_pts_3d = _sample_cylinder_points_batch(
                h_origin, az_dirs_arr, 5.0, hlen, hdia, n_rings=n_r_h, n_ang=6, margin_mm=0.25
            )
            all_pts_flat = all_pts_3d.reshape(-1, 3)
            pmin = all_pts_flat.min(axis=0)
            pmax = all_pts_flat.max(axis=0)
            pmin0, pmin1, pmin2 = float(pmin[0]), float(pmin[1]), float(pmin[2])
            pmax0, pmax1, pmax2 = float(pmax[0]), float(pmax[1]), float(pmax[2])
            for bname, acc, bm0, bm1, bm2, bx0, bx1, bx2 in obs_d:
                if (
                    pmax0 < bm0 - 0.1 or pmin0 > bx0 + 0.1
                    or pmax1 < bm1 - 0.1 or pmin1 > bx1 + 0.1
                    or pmax2 < bm2 - 0.1 or pmin2 > bx2 + 0.1
                ):
                    continue
                unblk = np.flatnonzero(~az_blocked)
                n_u = len(unblk)
                if n_u == 0:
                    break
                if n_u == n_az:
                    sub_pts = all_pts_flat
                else:
                    sub_pts = all_pts_3d[unblk].reshape(-1, 3)
                inside = acc.contains(sub_pts)
                if inside.any():
                    hit_mat = inside.reshape(n_u, n_per)
                    hit_az_local = np.flatnonzero(hit_mat.any(axis=1))
                    az_blocked[unblk[hit_az_local]] = True
                    if first_blocker is None:
                        first_pt = sub_pts[int(np.argmax(inside))]
                        first_blocker = (bname, 0.0, first_pt)
        clear_flags = (~az_blocked).tolist()

        # Find longest contiguous circular clear arc
        doubled = clear_flags + clear_flags
        best_run = 0
        best_start = 0
        cur_run = 0
        cur_start = 0
        for idx_c, ok in enumerate(doubled):
            if ok:
                if cur_run == 0:
                    cur_start = idx_c
                cur_run += 1
                if cur_run > best_run:
                    best_run = min(cur_run, n_az)
                    best_start = cur_start
            else:
                cur_run = 0
        max_arc_deg = round(best_run * step_deg, 1)
        re_idx = float(tool.re_index_deg or 0.0)
        eff_turn_deg = round(max(0.0, max_arc_deg - re_idx), 1)
        re_idx_per_rev = int(math.ceil(360.0 / eff_turn_deg)) if eff_turn_deg >= 5.0 else 999
        min_needed_arc = max(min_arc_deg, re_idx + 10.0)
        if max_arc_deg >= min_needed_arc and eff_turn_deg >= 10.0:
            mid_az = ((best_start + best_run * 0.5) % n_az) * (2.0 * math.pi / n_az)
            hdir_mid = math.cos(mid_az) * u + math.sin(mid_az) * v
            return {
                "tool_id": tool.tool_id,
                "fits": True,
                "clear_swing_deg": max_arc_deg,
                "re_index_deg": re_idx,
                "effective_turn_deg": eff_turn_deg,
                "re_indexes_per_rev": re_idx_per_rev,
                "clear_azimuth_deg": round(math.degrees(mid_az), 1),
                "handle_dir": [round(float(x), 4) for x in hdir_mid],
            }
        bname, _, hxyz = first_blocker or ("obstacle", 0.0, h_origin)
        return {
            "tool_id": tool.tool_id,
            "fits": False,
            "blocked_by": f"{bname} (swing {max_arc_deg:.0f}° < {min_needed_arc:.0f}° keying min)" if re_idx >= 30.0 else bname,
            "blocked_dist_mm": round(hz, 1),
            "clear_swing_deg": max_arc_deg,
            "re_index_deg": re_idx,
            "effective_turn_deg": eff_turn_deg,
            "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
            "handle_dir": [round(float(x), 4) for x in u],
        }

    # Case D2: Stationary 90-deg powered bevel-gear body (<=3.0 mm pitch so 3 mm sheet-metal trusses & rails NEVER tunnel!)
    # For right_angle_drill_attachment, checks BOTH the two-stage adapter+drill barrel AND the attached cordless drill's
    # hanging pistol grip + battery pack across 4 roll angles (0°=+ax away from wall, 90°=+side, 270°=-side, 180°=-ax)!
    if tool.fixed_radial_body is not None:
        bz, blen, bdia = tool.fixed_radial_body
        is_drill_adapter = tool.shop_tier != "industrial"
        n_az = 12  # 30 deg steps
        b_origin = origin + ax * bz
        az_angles = np.linspace(0.0, 2.0 * math.pi, n_az, endpoint=False, dtype=np.float64)
        az_dirs_arr = np.cos(az_angles)[:, None] * u[None, :] + np.sin(az_angles)[:, None] * v[None, :]
        az_dirs = [az_dirs_arr[k] for k in range(n_az)]
        if is_drill_adapter:
            sw_r = max(304.0, blen) + 28.0 + 1.0
            sw_ax = 28.0
        else:
            sw_r = blen + max(20.5, 0.5 * bdia + 1.0)
            sw_ax = max(20.5, 0.5 * bdia + 1.0)
        sw_min0, sw_min1, sw_min2, sw_max0, sw_max1, sw_max2 = _cylinder_sweep_aabb(
            b_origin, ax, -sw_ax, sw_ax, sw_r
        )
        obs_d2 = [
            o for o in prep_obs
            if not (
                sw_max0 < o[2] - 0.1 or sw_min0 > o[5] + 0.1
                or sw_max1 < o[3] - 0.1 or sw_min1 > o[6] + 0.1
                or sw_max2 < o[4] - 0.1 or sw_min2 > o[7] + 0.1
            )
        ]
        az_blocked = np.zeros(n_az, dtype=bool)
        first_blocker_r: Optional[Tuple[str, float, np.ndarray]] = None
        if obs_d2:
            rots_d2 = _orthonormal_frames_batch(az_dirs_arr)
            if is_drill_adapter:
                n1 = 55 * 9
                n2 = 45 * 9
                n_per = n1 + n2
                blen_d2 = max(304.0, blen)
                all_pts_3d = np.empty((n_az, n_per, 3), dtype=np.float64)
                all_pts_3d[:, :n1] = _sample_cylinder_points_batch(b_origin, az_dirs_arr, 12.0, 174.0, 32.0, n_rings=55, n_ang=8, margin_mm=0.25, rots=rots_d2)
                all_pts_3d[:, n1:] = _sample_cylinder_points_batch(b_origin, az_dirs_arr, 174.0, blen_d2, 54.0, n_rings=45, n_ang=8, margin_mm=0.25, rots=rots_d2)
            else:
                nr2 = max(30, int(math.ceil((blen - 118.0) / 3.0)) + 1)
                n1 = 36 * 9
                n2 = nr2 * 9
                n_per = n1 + n2
                d1 = max(26.0, bdia)
                all_pts_3d = np.empty((n_az, n_per, 3), dtype=np.float64)
                all_pts_3d[:, :n1] = _sample_cylinder_points_batch(b_origin, az_dirs_arr, 10.0, 118.0, d1, n_rings=36, n_ang=8, margin_mm=0.25, rots=rots_d2)
                all_pts_3d[:, n1:] = _sample_cylinder_points_batch(b_origin, az_dirs_arr, 118.0, blen, 40.0, n_rings=nr2, n_ang=8, margin_mm=0.25, rots=rots_d2)
            all_pts_flat = all_pts_3d.reshape(-1, 3)
            pmin = all_pts_flat.min(axis=0)
            pmax = all_pts_flat.max(axis=0)
            pmin0, pmin1, pmin2 = float(pmin[0]), float(pmin[1]), float(pmin[2])
            pmax0, pmax1, pmax2 = float(pmax[0]), float(pmax[1]), float(pmax[2])
            for bname, acc, bm0, bm1, bm2, bx0, bx1, bx2 in obs_d2:
                if (
                    pmax0 < bm0 - 0.1 or pmin0 > bx0 + 0.1
                    or pmax1 < bm1 - 0.1 or pmin1 > bx1 + 0.1
                    or pmax2 < bm2 - 0.1 or pmin2 > bx2 + 0.1
                ):
                    continue
                unblk = np.flatnonzero(~az_blocked)
                n_u = len(unblk)
                if n_u == 0:
                    break
                if n_u == n_az:
                    sub_pts = all_pts_flat
                else:
                    sub_pts = all_pts_3d[unblk].reshape(-1, 3)
                inside = acc.contains(sub_pts)
                if inside.any():
                    hit_mat = inside.reshape(n_u, n_per)
                    az_blocked[unblk[np.flatnonzero(hit_mat.any(axis=1))]] = True
                    if first_blocker_r is None:
                        first_blocker_r = (bname, 0.0, sub_pts[int(np.argmax(inside))])

        # For right_angle_drill_attachment, ALSO verify the attached cordless drill's pistol grip + battery pack!
        # Prefer roll_deg = 0 (+ax away from mounting wall), 90 (+side), 270 (-side), then 180 (-ax).
        az_roll_ok: Dict[int, float] = {}
        if is_drill_adapter:
            for k in np.flatnonzero(~az_blocked):
                d_k = az_dirs[int(k)]
                s_k = _cross3(d_k, ax)
                s_n = _norm3(s_k)
                s_k = s_k / max(s_n, 1e-12)
                found_roll: Optional[float] = None
                for roll_deg in (0.0, 90.0, 270.0, 180.0):
                    rr = math.radians(roll_deg)
                    g_dir = math.cos(rr) * ax + math.sin(rr) * s_k  # grip points along +g_dir!
                    t_dir = -math.sin(rr) * ax + math.cos(rr) * s_k
                    # Analytical AABB enclosing both grip (d=256+-18, g=58+-53, t=+-15) & battery (d=262+-39, g=118+-19, t=+-27)
                    # Combined bounding box in (d_k, g_dir, t_dir): d in [223, 301], g in [5, 137], t in [-27, 27]
                    # Center = b_origin + d_k*262 + g_dir*71, half-extents = (39, 66, 27)
                    bc0 = float(b_origin[0] + d_k[0] * 262.0 + g_dir[0] * 71.0)
                    bc1 = float(b_origin[1] + d_k[1] * 262.0 + g_dir[1] * 71.0)
                    bc2 = float(b_origin[2] + d_k[2] * 262.0 + g_dir[2] * 71.0)
                    he0 = abs(float(d_k[0])) * 39.0 + abs(float(g_dir[0])) * 66.0 + abs(float(t_dir[0])) * 27.0
                    he1 = abs(float(d_k[1])) * 39.0 + abs(float(g_dir[1])) * 66.0 + abs(float(t_dir[1])) * 27.0
                    he2 = abs(float(d_k[2])) * 39.0 + abs(float(g_dir[2])) * 66.0 + abs(float(t_dir[2])) * 27.0
                    roll_obs = [
                        o for o in prep_obs
                        if not (
                            bc0 + he0 <= o[2] + 0.15 or bc0 - he0 >= o[5] - 0.15
                            or bc1 + he1 <= o[3] + 0.15 or bc1 - he1 >= o[6] - 0.15
                            or bc2 + he2 <= o[4] + 0.15 or bc2 - he2 >= o[7] - 0.15
                        )
                    ]
                    if not roll_obs:
                        found_roll = roll_deg
                        break
                    grip_ctr = b_origin + d_k * 256.0 + g_dir * 58.0
                    batt_ctr = b_origin + d_k * 262.0 + g_dir * 118.0
                    gp = _sample_box_points(grip_ctr, d_k, g_dir, t_dir, 36.0, 106.0, 30.0, pitch_mm=9.0)
                    bp = _sample_box_points(batt_ctr, d_k, g_dir, t_dir, 78.0, 38.0, 54.0, pitch_mm=10.0)
                    gb_pts = np.vstack((gp, bp))
                    gb_hit = _check_points_against_obstacles(gb_pts, roll_obs, _EMPTY_FSET)
                    if gb_hit is None:
                        found_roll = roll_deg
                        break
                    if first_blocker_r is None:
                        first_blocker_r = gb_hit
                if found_roll is None:
                    az_blocked[int(k)] = True
                else:
                    az_roll_ok[int(k)] = found_roll

        clear_idx = np.flatnonzero(~az_blocked)
        if len(clear_idx) > 0:
            # Prefer center of largest clear sector so visual handle aims cleanly into open space
            doubled = (~az_blocked).tolist() * 2
            best_run, best_start, cur_run, cur_start = 0, int(clear_idx[0]), 0, 0
            for ci_k, ok in enumerate(doubled):
                if ok:
                    if cur_run == 0:
                        cur_start = ci_k
                    cur_run += 1
                    if cur_run > best_run:
                        best_run, best_start = min(cur_run, n_az), cur_start
                else:
                    cur_run = 0
            k_best = int((best_start + best_run * 0.5) % n_az)
            if az_blocked[k_best]:
                k_best = int(clear_idx[0])
            hdir = az_dirs[k_best]
            res_d2: Dict[str, Any] = {
                "tool_id": tool.tool_id,
                "fits": True,
                "clear_azimuth_deg": round(k_best * (360.0 / n_az), 1),
                "handle_dir": [round(float(x), 4) for x in hdir],
            }
            if is_drill_adapter:
                res_d2["drill_roll_deg"] = az_roll_ok.get(k_best, 0.0)
            return res_d2
        bname, _, hxyz = first_blocker_r or ("obstacle", 0.0, b_origin)
        return {
            "tool_id": tool.tool_id,
            "fits": False,
            "blocked_by": bname,
            "blocked_dist_mm": round(bz, 1),
            "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
            "handle_dir": [round(float(x), 4) for x in az_dirs[0]],
        }

    # Case E: Cordless drill pistol grip + battery pack azimuth clearance check (<=3.5 mm pitch + battery box + widest sector!)
    if tool.pistol_grip is not None:
        gz, glen, gdia, blen, bh = tool.pistol_grip
        n_az = 8
        g_origin = origin + ax * gz
        az_angles = np.linspace(0.0, 2.0 * math.pi, n_az, endpoint=False, dtype=np.float64)
        az_dirs_arr = np.cos(az_angles)[:, None] * u[None, :] + np.sin(az_angles)[:, None] * v[None, :]
        az_dirs = [az_dirs_arr[k] for k in range(n_az)]
        r_g = max(0.3, 0.5 * gdia + 0.25)
        ax_lo_e = min(-r_g, -14.0 - 0.5 * (blen + 2.0)) - 1.0
        ax_hi_e = max(r_g, -14.0 + 0.5 * (blen + 2.0)) + 1.0
        r_rad_e = max(
            glen + 16.0 + r_g,
            math.hypot(glen + 22.0 + 0.5 * (bh + 2.0), 0.5 * (gdia * 1.45 + 2.0)),
        ) + 1.0
        sw_min0, sw_min1, sw_min2, sw_max0, sw_max1, sw_max2 = _cylinder_sweep_aabb(
            g_origin, ax, ax_lo_e, ax_hi_e, r_rad_e
        )
        obs_e = [
            o for o in prep_obs
            if not (
                sw_max0 < o[2] - 0.1 or sw_min0 > o[5] + 0.1
                or sw_max1 < o[3] - 0.1 or sw_min1 > o[6] + 0.1
                or sw_max2 < o[4] - 0.1 or sw_min2 > o[7] + 0.1
            )
        ]
        az_blocked = np.zeros(n_az, dtype=bool)
        first_blocker_g: Optional[Tuple[str, float, np.ndarray]] = None
        if obs_e:
            n_r_g = max(14, int(math.ceil((glen + 12.0) / 3.5)) + 1)
            n_gp = n_r_g * 7
            bx_lx, bx_ly, bx_lz = bh + 2.0, blen + 2.0, gdia * 1.45 + 2.0
            local_bp = _local_box_points(float(bx_lx), float(bx_ly), float(bx_lz), 10.0)
            n_bp = len(local_bp)
            n_per = n_gp + n_bp
            all_pts_3d = np.empty((n_az, n_per, 3), dtype=np.float64)
            all_pts_3d[:, :n_gp] = _sample_cylinder_points_batch(
                g_origin, az_dirs_arr, 16.0, glen + 16.0, gdia, n_rings=n_r_g, n_ang=6, margin_mm=0.25
            )
            # Vectorized battery OBB transform across all 8 azimuths
            s_dirs = np.cross(az_dirs_arr, ax[None, :])
            s_norms = np.sqrt(np.einsum("ij,ij->i", s_dirs, s_dirs))
            s_dirs /= np.maximum(s_norms, 1e-12)[:, None]
            b_rots = np.empty((n_az, 3, 3), dtype=np.float64)
            b_rots[:, 0, :] = az_dirs_arr
            b_rots[:, 1, :] = ax[None, :]
            b_rots[:, 2, :] = s_dirs
            batt_ctrs = g_origin[None, :] + az_dirs_arr * (glen + 22.0) - ax[None, :] * 14.0
            all_pts_3d[:, n_gp:] = np.matmul(local_bp[None, :, :], b_rots) + batt_ctrs[:, None, :]
            all_pts_flat = all_pts_3d.reshape(-1, 3)
            pmin = all_pts_flat.min(axis=0)
            pmax = all_pts_flat.max(axis=0)
            pmin0, pmin1, pmin2 = float(pmin[0]), float(pmin[1]), float(pmin[2])
            pmax0, pmax1, pmax2 = float(pmax[0]), float(pmax[1]), float(pmax[2])
            for bname, acc, bm0, bm1, bm2, bx0, bx1, bx2 in obs_e:
                if (
                    pmax0 < bm0 - 0.1 or pmin0 > bx0 + 0.1
                    or pmax1 < bm1 - 0.1 or pmin1 > bx1 + 0.1
                    or pmax2 < bm2 - 0.1 or pmin2 > bx2 + 0.1
                ):
                    continue
                unblk = np.flatnonzero(~az_blocked)
                n_u = len(unblk)
                if n_u == 0:
                    break
                if n_u == n_az:
                    sub_pts = all_pts_flat
                else:
                    sub_pts = all_pts_3d[unblk].reshape(-1, 3)
                inside = acc.contains(sub_pts)
                if inside.any():
                    hit_mat = inside.reshape(n_u, n_per)
                    az_blocked[unblk[np.flatnonzero(hit_mat.any(axis=1))]] = True
                    if first_blocker_g is None:
                        first_blocker_g = (bname, 0.0, sub_pts[int(np.argmax(inside))])
        clear_idx = np.flatnonzero(~az_blocked)
        if len(clear_idx) > 0:
            # Prefer center of widest clear azimuth sector (just like Case D2!)
            doubled = (~az_blocked).tolist() * 2
            best_run, best_start, cur_run, cur_start = 0, int(clear_idx[0]), 0, 0
            for ci_k, ok in enumerate(doubled):
                if ok:
                    if cur_run == 0:
                        cur_start = ci_k
                    cur_run += 1
                    if cur_run > best_run:
                        best_run, best_start = min(cur_run, n_az), cur_start
                else:
                    cur_run = 0
            k_best = int((best_start + best_run * 0.5) % n_az)
            if az_blocked[k_best]:
                k_best = int(clear_idx[0])
            return {
                "tool_id": tool.tool_id,
                "fits": True,
                "clear_azimuth_deg": round(k_best * (360.0 / n_az), 1),
                "handle_dir": [round(float(x), 4) for x in az_dirs[k_best]],
            }
        bname, _, hxyz = first_blocker_g or ("obstacle", 0.0, g_origin)
        return {
            "tool_id": tool.tool_id,
            "fits": False,
            "blocked_by": f"{bname} (pistol grip)",
            "blocked_dist_mm": round(gz, 1),
            "blocked_xyz_mm": [round(float(x), 1) for x in hxyz],
            "handle_dir": [round(float(x), 4) for x in az_dirs[0]],
        }

    return {"tool_id": tool.tool_id, "fits": True}


def load_owned_tools_from_profile() -> Optional[List[str]]:
    """Optional hook reading user's owned workshop tools from Veriment profile (`env-profile`) if present."""
    import os
    from pathlib import Path

    def _extract(data: Any) -> Optional[List[str]]:
        if not isinstance(data, dict):
            return None
        ws = data.get("workshop") if isinstance(data.get("workshop"), dict) else {}
        tools = ws.get("owned_tools") or ws.get("tools") or data.get("owned_tools")
        if isinstance(tools, list) and tools:
            valid = [str(t) for t in tools if str(t) in TOOL_BY_ID]
            if valid:
                return valid
        return None

    if os.environ.get("VERIMENT_PROFILE"):
        p = Path(os.environ["VERIMENT_PROFILE"])
        if p.is_file():
            try:
                from env_core.fast_yaml import load_yaml_file

                got = _extract(load_yaml_file(p, copy_result=False) or {})
                if got:
                    return got
            except Exception:
                pass
    try:
        from env_core import user_profile

        got = _extract(user_profile.load_profile())
        if got:
            return got
    except Exception:
        pass
    return None


def audit_fastener_assembleability(
    fasteners: Sequence[Dict[str, Any]],
    obstacles: Dict[str, trimesh.Trimesh],
    *,
    available_tools: Optional[Sequence[str]] = None,
    shop_tier: str = "maker",
    owned_tools: Optional[Sequence[str]] = None,
    eval_mode: str = "smart",
) -> Dict[str, Any]:
    """Evaluate every fastener against real physical tool envelopes, torque limits, keying angle, and shop inventory.

    ``shop_tier`` controls which tool classes are eligible by default:
      - ``"hobby"``: standard hand + cordless drill / electric screwdriver only
      - ``"maker"`` (default): standard + specialty maker attachments (90° drill adapter, 4mm/1/4" extenders, RC drivers, ball-end bits)
      - ``"industrial"``: all tools including industrial 90° electric clutch nutrunners

    When ``owned_tools`` is provided (e.g. from the user's workshop inventory / ``env-profile``),
    Veriment evaluates both what works with owned tools AND surfaces concrete **"Buy Tool vs. Redesign"**
    recommendations whenever buying an inexpensive tool closes a blocked joint or eliminates high friction.
    """
    tier_key = str(shop_tier or "maker").strip().lower()
    allowed_tiers = _SHOP_TIER_ALLOW.get(tier_key, _SHOP_TIER_ALLOW["maker"])
    if available_tools:
        allowed = [TOOL_BY_ID[tid] for tid in available_tools if tid in TOOL_BY_ID]
    else:
        allowed = [t for t in TOOL_CATALOG if t.shop_tier in allowed_tiers]
    if not allowed:
        allowed = list(TOOL_CATALOG)

    owned_set: Optional[set[str]] = set(owned_tools) if owned_tools is not None else None
    prep_obs = _prepare_obstacles(obstacles)
    results: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    scores: List[int] = []
    used_tools_map: Dict[str, List[str]] = {}
    industrial_candidates: List[Dict[str, Any]] = []
    purchase_rec_map: Dict[str, Dict[str, Any]] = {}
    ind_tool = TOOL_BY_ID.get("industrial_angle_nutrunner")

    for f_idx, f in enumerate(fasteners):
        name = str(f.get("name") or f"Fastener_{f_idx + 1}")
        origin = np.asarray(f["origin_xyz"], dtype=np.float64)
        axis = np.asarray(f["axis_dir"], dtype=np.float64)
        axis = axis / max(_norm3(axis), 1e-12)
        head_dia = float(f.get("head_dia_mm", f.get("head_dia", 5.5)))
        size = str(f.get("size", "M3"))
        drive = str(f.get("drive", "hex_socket"))
        engagement = str(f.get("thread_engagement", "machine_metal")).lower()
        qty = int(f.get("qty", 1))
        ignore_bodies_raw = f.get("ignore_bodies")
        ignore_bodies: FrozenSet[str] = frozenset(ignore_bodies_raw) if ignore_bodies_raw else _EMPTY_FSET
        torque_spec = recommend_fastener_torque(size=size, thread_engagement=engagement, drive=drive)
        needs_power = engagement in ("self_tapping_plastic", "machine_direct_plastic", "self_tapping_sheetmetal")

        req_torque = float(torque_spec["torque_nm"])
        tool_evals = []
        # Smart fast-path (default): on wide-open screws where giant cordless_drill (Ø54x215 + grip + battery)
        # already clears with zero collisions, skip the 12+ heavy radial/extender sweeps that can never outrank
        # electric_screwdriver/cordless_drill! On ANY constrained/blocked screw, run ALL 16 tools exhaustively!
        use_smart = (
            eval_mode == "smart"
            and owned_set is None
            and not available_tools
            and any(t.tool_id == "cordless_drill" for t in allowed)
        )
        open_fast_done = False
        if use_smart:
            elec_t = TOOL_BY_ID.get("electric_screwdriver")
            drill_t = TOOL_BY_ID.get("cordless_drill")
            man_t = TOOL_BY_ID.get("manual_hex_driver")
            drill_ev_pre = (
                {"tool_id": drill_t.tool_id, "fits": False, "blocked_by": f"torque_limit ({req_torque:.2f} > {drill_t.max_torque_nm:.1f} N·m)", "blocked_dist_mm": 0.0}
                if (drill_t and req_torque > drill_t.max_torque_nm)
                else (_evaluate_single_tool(drill_t, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia) if drill_t else None)
            )
            if drill_ev_pre and drill_ev_pre["fits"]:
                if elec_t and elec_t in allowed:
                    if req_torque > elec_t.max_torque_nm:
                        tool_evals.append({"tool_id": elec_t.tool_id, "fits": False, "blocked_by": f"torque_limit ({req_torque:.2f} > {elec_t.max_torque_nm:.1f} N·m)", "blocked_dist_mm": 0.0})
                    else:
                        tool_evals.append(_evaluate_single_tool(elec_t, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia))
                tool_evals.append(drill_ev_pre)
                if man_t and man_t in allowed and req_torque <= man_t.max_torque_nm:
                    tool_evals.append(_evaluate_single_tool(man_t, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia))
                open_fast_done = True
            else:
                # Constrained screw! Keep drill_ev_pre so we don't evaluate cordless_drill twice, and evaluate ALL other tools!
                for t in allowed:
                    if drill_t and t.tool_id == drill_t.tool_id and drill_ev_pre is not None:
                        tool_evals.append(drill_ev_pre)
                    elif req_torque > t.max_torque_nm:
                        tool_evals.append({
                            "tool_id": t.tool_id,
                            "fits": False,
                            "blocked_by": f"torque_limit ({req_torque:.2f} > {t.max_torque_nm:.1f} N·m)",
                            "blocked_dist_mm": 0.0,
                        })
                    else:
                        tool_evals.append(
                            _evaluate_single_tool(t, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia)
                        )
                open_fast_done = True

        if not open_fast_done:
            for t in allowed:
                if req_torque > t.max_torque_nm:
                    tool_evals.append({
                        "tool_id": t.tool_id,
                        "fits": False,
                        "blocked_by": f"torque_limit ({req_torque:.2f} > {t.max_torque_nm:.1f} N·m)",
                        "blocked_dist_mm": 0.0,
                    })
                else:
                    tool_evals.append(
                        _evaluate_single_tool(t, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia)
                    )
        fitting = [ev for ev in tool_evals if ev["fits"]]
        fitting.sort(key=lambda ev: -TOOL_BY_ID[ev["tool_id"]].ergonomic_score)

        # If user's shop inventory (owned_tools) is specified, compare best OWNED tool vs best CATALOG tool!
        best_catalog_ev = fitting[0] if fitting else None
        owned_fitting = [ev for ev in fitting if (owned_set is None or ev["tool_id"] in owned_set)]
        best_ev = owned_fitting[0] if (owned_set is not None and owned_fitting) else best_catalog_ev
        best_tool_id = best_ev["tool_id"] if best_ev else None
        best_profile = TOOL_BY_ID[best_tool_id] if best_tool_id else None
        any_power_fits = any(TOOL_BY_ID[ev["tool_id"]].is_power for ev in (owned_fitting if owned_set is not None else fitting))

        # Surface "Buy Tool vs. Redesign" recommendation when an un-owned catalog tool unlocks or dramatically improves this joint
        if owned_set is not None and best_catalog_ev is not None:
            cat_tid = best_catalog_ev["tool_id"]
            if cat_tid not in owned_set:
                cat_prof = TOOL_BY_ID[cat_tid]
                owned_best_ev = owned_fitting[0] if owned_fitting else None
                owned_score = TOOL_BY_ID[owned_best_ev["tool_id"]].ergonomic_score if owned_best_ev else 0
                closes_design = owned_best_ev is None
                big_upgrade = (cat_prof.ergonomic_score - owned_score) >= 18 or (needs_power and cat_prof.is_power and not any_power_fits)
                if closes_design or big_upgrade:
                    rec = purchase_rec_map.setdefault(
                        cat_tid,
                        {
                            "tool_id": cat_tid,
                            "label": cat_prof.label,
                            "cost_hint": cat_prof.cost_hint or cat_prof.shop_tier,
                            "closes_blocked_design": False,
                            "fasteners": [],
                            "replaces_owned": [],
                        },
                    )
                    rec["closes_blocked_design"] = rec["closes_blocked_design"] or closes_design
                    rec["fasteners"].append(name)
                    rec["replaces_owned"].append(TOOL_BY_ID[owned_best_ev["tool_id"]].label if owned_best_ev else "BLOCKED (no owned tool fits)")

        # Record why cordless drill / electric screwdriver failed (super actionable for trench redesigns!)
        drill_ev = next((ev for ev in tool_evals if ev["tool_id"] == "cordless_drill"), None)
        elec_ev = next((ev for ev in tool_evals if ev["tool_id"] == "electric_screwdriver"), None)

        # Check if an industrial 90-deg angle nutrunner would upgrade a constrained/manual/blocked fastener
        if ind_tool is not None and ind_tool not in allowed and (best_profile is None or not best_profile.is_power or best_profile.ergonomic_score < 85):
            ind_ev = _evaluate_single_tool(ind_tool, origin, axis, prep_obs, ignore_bodies, head_dia_mm=head_dia)
            if ind_ev["fits"]:
                industrial_candidates.append({
                    "fastener": name,
                    "current_tool": best_profile.label if best_profile else "BLOCKED",
                    "industrial_tool": ind_tool.label,
                    "handle_dir": ind_ev.get("handle_dir"),
                })

        status = "PASS"
        score = best_profile.ergonomic_score if best_profile else 0
        f_notes: List[str] = []

        if best_profile is None:
            status = "FAIL"
            # Pick the most compact TORQUE-CAPABLE tool's geometric collision (never blame electric_screwdriver's 2.2 N·m cap!)
            geom_blocked = [
                ev for ev in reversed(tool_evals)
                if ev.get("blocked_by") and not str(ev["blocked_by"]).startswith("torque_limit")
            ]
            b_ev = geom_blocked[0] if geom_blocked else next((ev for ev in reversed(tool_evals) if ev.get("blocked_by")), {})
            b_tid = str(b_ev.get("tool_id") or "")
            b_tlbl = TOOL_BY_ID[b_tid].label if b_tid in TOOL_BY_ID else "most compact tool"
            msg = (
                f"{name} ({size} {engagement}, {req_torque:.2f} N·m): NO workshop tool fits — even {b_tlbl} blocked by "
                f"{b_ev.get('blocked_by', 'geometry')} at {b_ev.get('blocked_dist_mm', '?')} mm."
            )
            f_notes.append(msg)
            issues.append({"severity": "FAIL", "entity": name, "code": "TOOL_UNREACHABLE", "message": msg})
        else:
            used_tools_map.setdefault(best_profile.tool_id, []).append(name)
            if best_profile.shop_tier in ("specialty_maker", "industrial"):
                tier_lbl = "Industrial tool required" if best_profile.shop_tier == "industrial" else "Specialty tool required"
                hint_txt = f" ({best_profile.cost_hint})" if best_profile.cost_hint else ""
                f_notes.append(f"{tier_lbl}: {best_profile.label}{hint_txt}.")
            if needs_power and not any_power_fits:
                # High wrist-fatigue / stripping risk on direct-tap / self-tapping into plastic without power tool
                score = max(25, score - (22 if qty >= 4 else 14))
                status = "WARN"
                blocker = (elec_ev or drill_ev or {}).get("blocked_by", "adjacent wall")
                bdist = (elec_ev or drill_ev or {}).get("blocked_dist_mm", "?")
                msg = (
                    f"{name} ({qty}× {size} {engagement}): power drivers blocked by {blocker} ({bdist} mm); "
                    f"forced onto manual {best_profile.label} — painful in plastic. Switch to heat-set inserts, "
                    f"widen trench, or flip entry direction."
                )
                f_notes.append(msg)
                issues.append({"severity": "WARN", "entity": name, "code": "POWER_TOOL_BLOCKED_ON_THREADFORMING", "message": msg})
            elif not best_profile.is_power and drill_ev and not drill_ev["fits"]:
                f_notes.append(
                    f"Drill/electric driver blocked by {drill_ev.get('blocked_by')} @ {drill_ev.get('blocked_dist_mm')} mm; "
                    f"use {best_profile.label}."
                )
                if best_profile.ergonomic_score < 60:
                    status = "WARN"
                    issues.append(
                        {
                            "severity": "WARN",
                            "entity": name,
                            "code": "LOW_ERGONOMIC_TOOL_ONLY",
                            "message": f"{name}: only {best_profile.label} fits (score {best_profile.ergonomic_score}/100); slow assembly.",
                        }
                    )

            if best_profile.torque_derate < 0.8 and torque_spec["torque_nm"] >= 2.0:
                status = "WARN"
                msg = (
                    f"{name}: {best_profile.label} derates safe torque by {int((1-best_profile.torque_derate)*100)}% "
                    f"on a {torque_spec['torque_nm']} N·m joint — socket strip risk."
                )
                f_notes.append(msg)
                issues.append({"severity": "WARN", "entity": name, "code": "ANGLED_TORQUE_DERATE", "message": msg})

            # Keying / re-indexing arc pain check (e.g. hex L-key with only 15°-30° effective turn per pull/re-insert!)
            if best_ev and best_profile.re_index_deg >= 30.0:
                eff_deg = float(best_ev.get("effective_turn_deg", 180.0))
                sw_deg = float(best_ev.get("clear_swing_deg", 180.0))
                cyc = int(best_ev.get("re_indexes_per_rev", 1))
                if eff_deg < 35.0:
                    score = max(20, score - 18)
                    status = "WARN"
                    msg = (
                        f"{name}: {best_profile.label} has only {sw_deg:.0f}° swing ({eff_deg:.0f}° usable turn per "
                        f"60° hex re-index ≈ {cyc} pull/re-insert cycles/rev) — widen notch to >=105° or use a 72T ratchet."
                    )
                    f_notes.append(msg)
                    issues.append({"severity": "WARN", "entity": name, "code": "TIGHT_KEYING_ARC", "message": msg})

        # Loose back-nut counter-hold wrench check in Tier-B (when explicit back-nut face is declared)
        if f.get("back_nut") == "loose":
            if f.get("back_nut_origin_xyz") is not None:
                bn_org = np.asarray(f["back_nut_origin_xyz"], dtype=np.float64)
                bn_clr, bn_blk = _fast_axial_aabb_clearance_mm(bn_org, -axis, 11.0, 28.0, prep_obs, ignore_bodies)
                if bn_blk is not None:
                    status = "FAIL"
                    msg_bn = f"{name}: loose back nut wrench access blocked by {bn_blk} ({bn_clr} mm) — add captive hex trap or insert."
                    f_notes.append(msg_bn)
                    issues.append({"severity": "FAIL", "entity": name, "code": "LOOSE_NUT_NO_WRENCH_ACCESS", "message": msg_bn})
            else:
                f_notes.append("Counter-hold loose back nut on opposite face (verify wrench access or switch to captive hex trap).")

        fitting_meta: Dict[str, Dict[str, Any]] = {}
        for ev in fitting:
            fitting_meta[ev["tool_id"]] = {
                "handle_dir": ev.get("handle_dir"),
                "drill_roll_deg": ev.get("drill_roll_deg"),
                "clear_swing_deg": ev.get("clear_swing_deg"),
                "clear_azimuth_deg": ev.get("clear_azimuth_deg"),
            }

        scores.append(score)
        results.append(
            {
                "name": name,
                "size": size,
                "qty": qty,
                "thread_engagement": engagement,
                "origin_xyz_mm": [round(float(v), 2) for v in origin],
                "axis_dir": [round(float(v), 3) for v in axis],
                "status": status,
                "ergonomic_score": score,
                "recommended_tool_id": best_tool_id,
                "recommended_tool": best_profile.label if best_profile else "NONE (BLOCKED)",
                "recommended_tool_tier": best_profile.shop_tier if best_profile else "blocked",
                "recommended_handle_dir": best_ev.get("handle_dir") if best_ev else None,
                "recommended_drill_roll_deg": best_ev.get("drill_roll_deg") if best_ev else None,
                "power_tool_possible": any_power_fits,
                "fitting_tools": [ev["tool_id"] for ev in fitting],
                "fitting_tool_meta": fitting_meta,
                "drill_blocked_by": None if (not drill_ev or drill_ev["fits"]) else {
                    "body": drill_ev.get("blocked_by"),
                    "dist_mm": drill_ev.get("blocked_dist_mm"),
                    "hit_xyz": drill_ev.get("blocked_xyz_mm"),
                    "handle_dir": drill_ev.get("handle_dir"),
                },
                "torque_spec": torque_spec,
                "notes": f_notes,
                "manual_handoff": {
                    "step_callout": f"{qty}× {size} · {best_profile.label if best_profile else 'BLOCKED'} ({torque_spec['drive_bit']}) · {torque_spec['torque_nm']} N·m",
                    "threadlocker": torque_spec["threadlocker"],
                    "operator_note": torque_spec["operator_note"],
                    "requires_specialty_tool": bool(best_profile and best_profile.shop_tier in ("specialty_maker", "industrial")),
                },
            }
        )

    avg_score = round(float(np.mean(scores)), 1) if scores else 100.0
    overall = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    tool_manifest = {
        "shop_tier": tier_key,
        "standard_tools": [
            {"tool_id": tid, "label": TOOL_BY_ID[tid].label, "fasteners": fns}
            for tid, fns in used_tools_map.items()
            if TOOL_BY_ID[tid].shop_tier == "standard"
        ],
        "required_specialty_tools": [
            {
                "tool_id": tid,
                "label": TOOL_BY_ID[tid].label,
                "shop_tier": TOOL_BY_ID[tid].shop_tier,
                "cost_hint": TOOL_BY_ID[tid].cost_hint,
                "fasteners": fns,
            }
            for tid, fns in used_tools_map.items()
            if TOOL_BY_ID[tid].shop_tier in ("specialty_maker", "industrial")
        ],
        "industrial_upgrade_candidates": industrial_candidates,
    }
    tool_purchase_recommendations = [
        {
            **rec,
            "choice_prompt": (
                f"Buy `{rec['label']}` ({rec['cost_hint']}) to "
                + ("close blocked joint(s)" if rec["closes_blocked_design"] else "upgrade assembly ergonomics")
                + f" on {', '.join(rec['fasteners'][:4])} — OR redesign access geometry to fit your owned tools."
            ),
        }
        for rec in purchase_rec_map.values()
    ]
    return {
        "status": overall,
        "fastener_count": len(results),
        "power_tool_ready_pct": round(100.0 * sum(1 for r in results if r["power_tool_possible"]) / max(1, len(results)), 1),
        "mean_ergonomic_score": avg_score,
        "tool_manifest": tool_manifest,
        "tool_purchase_recommendations": tool_purchase_recommendations,
        "fasteners": results,
        "issues": issues,
    }


# ==============================================================================
# 4. Wire Routing (Fingers vs Tweezers) & Connector Crimping Trade-Off Audit
# ==============================================================================

# Common connector housing pass-through envelopes (width_mm, height_mm)
CONNECTOR_ENVELOPES_MM: Dict[str, Tuple[float, float]] = {
    "jst_xh_2p": (7.5, 6.0),
    "jst_xh_3p": (10.0, 6.0),
    "jst_xh_4p": (12.5, 6.0),
    "jst_gh_4p": (7.2, 4.5),
    "microfit_2p": (7.0, 9.5),
    "microfit_4p": (11.8, 9.5),
    "microfit_6p": (16.5, 9.5),
    "xt30": (10.5, 5.5),
    "xt60": (16.0, 8.2),
    "usb_c": (12.5, 6.8),
    "rj45": (14.5, 13.5),
    "dupont_4p": (10.5, 3.0),
}


def audit_wire_routing(routes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Grade wire corridors for hand vs. tweezer routing and pre-crimped vs. post-feed crimping."""
    results: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    scores: List[int] = []

    for idx, r in enumerate(routes):
        name = str(r.get("name") or f"WireRoute_{idx + 1}")
        ap_w = float(r.get("min_aperture_w_mm", 20.0))
        ap_h = float(r.get("min_aperture_h_mm", ap_w))
        depth = float(r.get("reach_depth_mm", 20.0))
        open_channel = bool(r.get("open_drop_in_channel", False))
        bundle_od = float(r.get("bundle_od_mm", 4.0))
        conn_type = str(r.get("connector", "")).lower().strip()
        plug_w = float(r.get("plug_w_mm", CONNECTOR_ENVELOPES_MM.get(conn_type, (0.0, 0.0))[0]))
        plug_h = float(r.get("plug_h_mm", CONNECTOR_ENVELOPES_MM.get(conn_type, (0.0, 0.0))[1]))

        # 1. Physical wire handling tier (fingers vs tweezers vs blind fish-wire)
        min_dim = min(ap_w, ap_h)
        if open_channel and min_dim >= max(bundle_od + 2.0, 8.0):
            handling = "fingers"
            h_score = 100
            h_note = "Open drop-in wire chase — effortless finger routing."
        elif min_dim >= 18.0 and depth <= 65.0:
            handling = "fingers"
            h_score = 96
            h_note = "Finger-accessible corridor."
        elif min_dim >= 6.0 and depth <= 110.0:
            handling = "tweezers"
            h_score = 78
            h_note = "Tweezers / hemostat needed (acceptable; note tool in build guide)."
        else:
            handling = "fish_wire_blind"
            h_score = 52
            h_note = "Narrow/deep blind pull — requires pull-string or fish wire; open into channel if possible."

        # 2. Pre-crimped pass-through vs post-feed crimp trade-off
        crimp_mode = "bare_leads"
        c_score = 100
        c_note = "No connector housing pass-through required."
        status = "PASS"

        if min_dim < bundle_od + 0.8:
            crimp_mode = "blocked"
            c_score = 0
            status = "FAIL"
            c_note = f"Aperture {ap_w:.1f}×{ap_h:.1f} mm is smaller than wire bundle Ø{bundle_od:.1f} mm!"
            issues.append({"severity": "FAIL", "entity": name, "code": "WIRE_BUNDLE_BLOCKED", "message": c_note})
        elif plug_w > 0 and plug_h > 0:
            # Check either orientation of rectangular plug inside aperture
            fits_0 = (ap_w >= plug_w + 1.2) and (ap_h >= plug_h + 1.2)
            fits_90 = (ap_w >= plug_h + 1.2) and (ap_h >= plug_w + 1.2)
            if fits_0 or fits_90:
                crimp_mode = "pre_crimped_pass"
                c_score = 100
                c_note = f"Pre-crimped `{conn_type or 'plug'}` ({plug_w:.1f}×{plug_h:.1f} mm) feeds straight through."
            else:
                crimp_mode = "post_feed_crimp"
                c_score = 68
                status = "WARN"
                c_note = (
                    f"Post-feed crimp required: `{conn_type or 'plug'}` ({plug_w:.1f}×{plug_h:.1f} mm) won't clear "
                    f"{ap_w:.1f}×{ap_h:.1f} mm slot — totally doable (feed bare wires then crimp in place), "
                    f"but slower to build/service. Enlarge pass-through to >={plug_w + 1.5:.1f}×{plug_h + 1.5:.1f} mm for drop-in harness."
                )
                issues.append({"severity": "WARN", "entity": name, "code": "POST_FEED_CRIMP_REQUIRED", "message": c_note})

        if handling == "fish_wire_blind" and status != "FAIL":
            status = "WARN"
            issues.append({"severity": "WARN", "entity": name, "code": "BLIND_WIRE_PULL", "message": f"{name}: {h_note}"})

        route_score = round(0.55 * h_score + 0.45 * c_score)
        scores.append(route_score)
        results.append(
            {
                "name": name,
                "status": status,
                "score": route_score,
                "handling_tool": handling,
                "crimp_sequence": crimp_mode,
                "aperture_mm": [round(ap_w, 1), round(ap_h, 1)],
                "bundle_od_mm": round(bundle_od, 1),
                "connector": conn_type or None,
                "handling_note": h_note,
                "crimp_note": c_note,
                "manual_handoff": (
                    f"Route with {handling.replace('_', ' ')}; "
                    + ("crimp connector AFTER feeding wire through aperture." if crimp_mode == "post_feed_crimp" else "feed pre-crimped harness.")
                ),
            }
        )

    overall = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {
        "status": overall,
        "route_count": len(results),
        "mean_score": round(float(np.mean(scores)), 1) if scores else 100.0,
        "routes": results,
        "issues": issues,
    }


def build_assembleability_scene(
    obstacles: Dict[str, trimesh.Trimesh],
    fastener_report: Dict[str, Any],
    *,
    scene_id: str = "assembleability_tools",
    title: str = "Assembleability — Tool Access & Torque",
) -> Dict[str, Any]:
    """Emit a lightweight `veriment.scene3d.v1` overlay showing which tool fits each fastener."""
    from env_core.live_viewer import build_cad_scene

    scene = build_cad_scene(obstacles, scene_id=scene_id, title=title)
    scene["kind"] = "assembleability"
    scene["default_layer"] = "both"

    arrows: List[Dict[str, Any]] = []
    hotspots: List[Dict[str, Any]] = []
    for f in fastener_report.get("fasteners") or []:
        orig = f["origin_xyz_mm"]
        ax = f["axis_dir"]
        st = f["status"]
        col = [0.13, 0.77, 0.37] if st == "PASS" and f["power_tool_possible"] else (
            [0.96, 0.62, 0.04] if st in ("PASS", "WARN") else [0.94, 0.27, 0.27]
        )
        t_short = (
            f["recommended_tool"]
            .replace("Low-Profile ", "")
            .replace("Bit Extension (Ø7mm)", "Slim Ext")
            .replace("Slim ", "")
        )
        t_lbl = f"{f['name']} · {t_short} ({f['torque_spec']['torque_nm']} N·m)"
        arrows.append(
            {
                "origin": orig,
                "dir": ax,
                "length": 28.0 if f["power_tool_possible"] else 18.0,
                "color_rgb": col,
                "label": t_lbl,
                "kind": "bc" if (st == "PASS" and f["power_tool_possible"]) else ("warn" if st != "FAIL" else "critical"),
            }
        )
        if st == "FAIL":
            hotspots.append(
                {
                    "id": f"asm_{f['name']}",
                    "xyz": orig,
                    "label": f"BLOCKED: {f['name']}",
                    "detail": "; ".join(f.get("notes") or [f["manual_handoff"]["step_callout"]]),
                    "severity": "critical",
                }
            )

    scene["setup"] = {"arrows": arrows}
    scene["result_overlays"] = {"hotspots": hotspots}
    scene["caption"] = (
        f"Power-tool ready: {fastener_report.get('power_tool_ready_pct', 0):.0f}% · "
        f"Ergonomics: {fastener_report.get('mean_ergonomic_score', 0):.0f}/100 · "
        f"Green=power, Amber=manual/ratchet, Red=blocked"
    )
    return scene


# ==============================================================================
# 5. Fast Inner-Loop Assembleability Gate (< 50 ms for CAD Iteration Loops)
# ==============================================================================

def _fast_axial_aabb_clearance_mm(
    origin: np.ndarray,
    axis: np.ndarray,
    radius_mm: float,
    max_reach_mm: float,
    obstacles: Dict[str, trimesh.Trimesh] | Sequence[_PrepObs],
    ignore_bodies: Sequence[str] | FrozenSet[str] = (),
) -> Tuple[float, Optional[str]]:
    """Ultra-fast (<0.2 ms) vectorized slab/AABB clear distance along `+axis` for a cylinder of `radius_mm`."""
    if not ignore_bodies:
        ign: Any = ()
    elif isinstance(ignore_bodies, (set, frozenset)):
        ign = ignore_bodies
    else:
        ign = set(ignore_bodies)
    prep_obs = _prepare_obstacles(obstacles)
    ax = axis / max(_norm3(axis), 1e-12)
    p0 = origin + ax * 1.0
    p1 = origin + ax * max_reach_mm
    seg_min0 = float(min(p0[0], p1[0])) - radius_mm
    seg_min1 = float(min(p0[1], p1[1])) - radius_mm
    seg_min2 = float(min(p0[2], p1[2])) - radius_mm
    seg_max0 = float(max(p0[0], p1[0])) + radius_mm
    seg_max1 = float(max(p0[1], p1[1])) + radius_mm
    seg_max2 = float(max(p0[2], p1[2])) + radius_mm

    best_dist = max_reach_mm
    blocker: Optional[str] = None
    sample_zs: Optional[np.ndarray] = None
    ring_off: Optional[np.ndarray] = None

    for bname, acc, bm0, bm1, bm2, bx0, bx1, bx2 in prep_obs:
        if ign and bname in ign:
            continue
        if (
            seg_max0 <= bm0 + 0.15 or seg_min0 >= bx0 - 0.15
            or seg_max1 <= bm1 + 0.15 or seg_min1 >= bx1 - 0.15
            or seg_max2 <= bm2 + 0.15 or seg_min2 >= bx2 - 0.15
        ):
            continue
        if sample_zs is None:
            n_z = max(16, int(math.ceil(max_reach_mm / 3.5)) + 1)
            sample_zs = np.linspace(2.0, max_reach_mm, n_z, dtype=np.float64)
            if radius_mm > 1.0:
                u, v, _ = _orthonormal_frame(ax)
                r = radius_mm + 0.25
                ring_off = np.vstack((np.zeros((1, 3), dtype=np.float64), u * r, -u * r, v * r, -v * r))
            else:
                ring_off = np.zeros((1, 3), dtype=np.float64)
        valid_zs = sample_zs if best_dist >= max_reach_mm else sample_zs[sample_zs < best_dist]
        if len(valid_zs) == 0:
            continue
        centers = origin[None, :] + valid_zs[:, None] * ax[None, :]
        pts = (centers[:, None, :] + ring_off[None, :, :]).reshape(-1, 3)  # type: ignore[index]
        first_i = acc.contains_first(pts)
        if first_i is not None:
            hit_z = float(np.dot(pts[first_i] - origin, ax))
            if hit_z < best_dist:
                best_dist = max(0.0, hit_z)
                blocker = bname

    return round(best_dist, 1), blocker


def audit_assembleability_fast(
    fasteners: Sequence[Dict[str, Any]],
    obstacles: Dict[str, trimesh.Trimesh],
    *,
    wire_routes: Optional[Sequence[Dict[str, Any]]] = None,
    inserts_and_press: Optional[Sequence[Dict[str, Any]]] = None,
    bonding_and_pours: Optional[Sequence[Dict[str, Any]]] = None,
    owned_tools: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Tier-A (<50 ms) inner-loop assembleability gate sharing the same tool/torque/bonding rules.

    Open fasteners exit in <1 ms via AABB pre-filtering; only obstructed fasteners probe
    slim-extension -> right-angle ratchet -> L-key tiers. Zero visuals/motion-planning overhead.
    """
    t0 = _time.perf_counter()
    prep_obs = _prepare_obstacles(obstacles)
    owned_set = set(owned_tools) if owned_tools else None
    fastener_out: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []
    scores: List[int] = []
    unique_bits: set[str] = set()

    for idx, f in enumerate(fasteners):
        name = str(f.get("name") or f"Fastener_{idx + 1}")
        origin = np.asarray(f["origin_xyz"], dtype=np.float64)
        axis = np.asarray(f["axis_dir"], dtype=np.float64)
        axis = axis / max(_norm3(axis), 1e-12)
        size = str(f.get("size", "M3"))
        drive = str(f.get("drive", "hex_socket"))
        engagement = str(f.get("thread_engagement", "machine_metal")).lower()
        qty = int(f.get("qty", 1))
        ign_raw = f.get("ignore_bodies")
        ign: FrozenSet[str] = frozenset(ign_raw) if ign_raw else _EMPTY_FSET
        needs_power = engagement in ("self_tapping_plastic", "machine_direct_plastic", "self_tapping_sheetmetal")
        torque = recommend_fastener_torque(size=size, thread_engagement=engagement, drive=drive)
        unique_bits.add(torque["drive_bit"])

        # Fast-path 1: Check slim electric screwdriver envelope (Ø34 body x 175 mm) respecting torque rating
        clr_body, blk_body = _fast_axial_aabb_clearance_mm(origin, axis, 17.0, 175.0, prep_obs, ign)
        clr_slim, blk_slim = (175.0, None) if blk_body is None else _fast_axial_aabb_clearance_mm(origin, axis, 3.6, 102.0, prep_obs, ign)

        req_torque = float(torque["torque_nm"])
        tool_id: Optional[str] = None
        power_ok = False
        if blk_body is None and req_torque <= TOOL_BY_ID["electric_screwdriver"].max_torque_nm:
            tool_id = "electric_screwdriver"
            power_ok = True
        elif blk_body is None and "cordless_drill" in TOOL_BY_ID and req_torque <= TOOL_BY_ID["cordless_drill"].max_torque_nm:
            clr_drill, blk_drill = _fast_axial_aabb_clearance_mm(origin, axis, 27.0, 210.0, prep_obs, ign)
            if blk_drill is None:
                tool_id = "cordless_drill"
                power_ok = True
        if tool_id is None and blk_slim is None and req_torque <= TOOL_BY_ID["drill_ext_slim_100"].max_torque_nm:
            # Slim 100mm bit clears; verify drill body clears beyond z=102..220mm
            clr_far, blk_far = _fast_axial_aabb_clearance_mm(origin + axis * 102.0, axis, 27.0, 120.0, prep_obs, ign)
            if blk_far is None:
                tool_id = "drill_ext_slim_100"
                power_ok = True

        if tool_id is None:
            # Check low-profile right-angle ratchet (23 mm headroom) or short L-key (18 mm headroom)
            clr_head, blk_head = _fast_axial_aabb_clearance_mm(origin, axis, 7.2, 23.0, prep_obs, ign)
            if blk_head is None and req_torque <= TOOL_BY_ID["right_angle_ratchet"].max_torque_nm:
                # Quick radial swing check for right-angle ratchet
                ev_r = _evaluate_single_tool(TOOL_BY_ID["right_angle_ratchet"], origin, axis, prep_obs, ign)
                if ev_r["fits"]:
                    tool_id = "right_angle_ratchet"
            if tool_id is None and req_torque <= TOOL_BY_ID["hex_l_key_short"].max_torque_nm:
                ev_l = _evaluate_single_tool(TOOL_BY_ID["hex_l_key_short"], origin, axis, prep_obs, ign)
                if ev_l["fits"]:
                    tool_id = "hex_l_key_short"

        score = TOOL_BY_ID[tool_id].ergonomic_score if tool_id else 0
        status = "PASS"
        if tool_id is None:
            status = "FAIL"
            issues.append({
                "severity": "FAIL", "entity": name, "code": "TOOL_UNREACHABLE",
                "message": f"{name}: blocked by `{blk_body or blk_slim}` @ {clr_body} mm — no driver fits.",
            })
        elif needs_power and not power_ok:
            status = "WARN"
            score = max(25, score - (22 if qty >= 4 else 14))
            issues.append({
                "severity": "WARN", "entity": name, "code": "POWER_TOOL_BLOCKED_ON_THREADFORMING",
                "message": f"{name} ({qty}× {size} {engagement}): power tools blocked by `{blk_body}` @ {clr_body} mm; forced onto `{TOOL_BY_ID[tool_id].label}`.",
            })
        elif owned_set is not None and tool_id not in owned_set:
            status = "WARN"
            issues.append({
                "severity": "WARN", "entity": name, "code": "TOOL_NOT_IN_SHOP_PROFILE",
                "message": f"{name} requires `{TOOL_BY_ID[tool_id].label}` which is not listed in user workshop tools.",
            })

        # Check nut counter-hold requirement if loose nut declared without captive hex trap
        if f.get("back_nut") == "loose":
            back_origin = np.asarray(f.get("back_nut_origin_xyz") or origin, dtype=np.float64)
            back_clr, back_blk = _fast_axial_aabb_clearance_mm(back_origin, -axis, 11.0, 28.0, prep_obs, ign)
            if back_blk is not None:
                status = "FAIL" if status != "FAIL" else status
                issues.append({
                    "severity": "FAIL", "entity": name, "code": "LOOSE_NUT_NO_WRENCH_ACCESS",
                    "message": f"{name}: loose back nut blocked by `{back_blk}` ({back_clr} mm) — add captive hex pocket or switch to threaded insert.",
                })

        scores.append(score)
        fastener_out.append({
            "name": name,
            "status": status,
            "recommended_tool_id": tool_id,
            "recommended_tool": TOOL_BY_ID[tool_id].label if tool_id else "BLOCKED",
            "power_tool_possible": power_ok,
            "axial_clear_mm": clr_body,
            "drill_blocked_by": blk_body,
            "torque_nm": torque["torque_nm"],
            "drive_bit": torque["drive_bit"],
        })

    if len(unique_bits) >= 4:
        issues.append({
            "severity": "WARN",
            "entity": "BOM_Fastener_Consolidation",
            "code": "EXCESS_TOOL_CHANGES",
            "message": f"{len(unique_bits)} different drive bits required ({', '.join(sorted(unique_bits))}) — consolidate fastener sizes to cut tool swaps.",
        })

    wire_rep = audit_wire_routing(wire_routes) if wire_routes else None
    if wire_rep:
        issues.extend(wire_rep["issues"])

    ins_rep = audit_heatset_and_press(inserts_and_press, prep_obs) if inserts_and_press else None
    if ins_rep:
        issues.extend(ins_rep["issues"])

    bond_rep = audit_bonding_and_pours(bonding_and_pours) if bonding_and_pours else None
    if bond_rep:
        issues.extend(bond_rep["issues"])

    overall = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {
        "tier": "fast",
        "status": overall,
        "elapsed_ms": round((_time.perf_counter() - t0) * 1000.0, 2),
        "mean_ergonomic_score": round(float(np.mean(scores)), 1) if scores else 100.0,
        "unique_drive_bits": sorted(unique_bits),
        "fasteners": fastener_out,
        "wires": wire_rep,
        "inserts_and_press": ins_rep,
        "bonding_and_pours": bond_rep,
        "issues": issues,
    }


# ==============================================================================
# 6. Heat-Set Iron Thermal Keep-Out, Press-Fit Backing & Teardown Audits
# ==============================================================================

def audit_heatset_and_press(
    operations: Sequence[Dict[str, Any]],
    obstacles: Dict[str, trimesh.Trimesh] | Sequence[_PrepObs],
) -> Dict[str, Any]:
    """Check soldering-iron hot-barrel clearance for heat-set inserts and flat backing for press-fits."""
    prep_obs = _prepare_obstacles(obstacles)
    results: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []

    for idx, op in enumerate(operations):
        name = str(op.get("name") or f"JoinOp_{idx + 1}")
        kind = str(op.get("kind", "heat_set_insert")).lower()
        origin = np.asarray(op["origin_xyz"], dtype=np.float64)
        axis = np.asarray(op["axis_dir"], dtype=np.float64)
        axis = axis / max(_norm3(axis), 1e-12)
        ign_raw = op.get("ignore_bodies")
        ign: FrozenSet[str] = frozenset(ign_raw) if ign_raw else _EMPTY_FSET
        status = "PASS"
        note = ""

        if kind == "heat_set_insert":
            # Soldering iron barrel Ø14 mm thermal keep-out + 165 mm vertical plunge clearance
            hot_dia = float(op.get("iron_barrel_dia_mm", 14.0))
            reach = float(op.get("iron_reach_mm", 165.0))
            clr_mm, blk = _fast_axial_aabb_clearance_mm(origin, axis, hot_dia * 0.5, reach, prep_obs, ign)
            if blk is not None:
                status = "FAIL" if clr_mm < 35.0 else "WARN"
                note = (
                    f"Soldering iron hot barrel (Ø{hot_dia:.0f} mm) collides with `{blk}` at {clr_mm:.1f} mm — "
                    f"risk of melting adjacent plastic wall during insert press."
                )
                issues.append({"severity": status, "entity": name, "code": "HEATSET_IRON_MELT_COLLISION", "message": f"{name}: {note}"})
            else:
                note = f"Clear {reach:.0f} mm vertical plunge for Ø{hot_dia:.0f} mm iron barrel (set 210–240°C for PETG/ASA)."
        elif kind == "press_fit":
            # Press-fit bearing/pin needs axial arbor access + opposing flat support backing
            has_flat_back = bool(op.get("has_parallel_backing_face", True))
            clr_mm, blk = _fast_axial_aabb_clearance_mm(origin, axis, float(op.get("press_ram_dia_mm", 18.0)) * 0.5, 90.0, prep_obs, ign)
            if blk is not None:
                status = "FAIL"
                note = f"Arbor/vise ram blocked by `{blk}` at {clr_mm:.1f} mm."
                issues.append({"severity": "FAIL", "entity": name, "code": "PRESS_FIT_RAM_BLOCKED", "message": f"{name}: {note}"})
            elif not has_flat_back:
                status = "WARN"
                note = "No flat parallel backing face directly behind bore — cantilevered printed boss risks cracking under press force."
                issues.append({"severity": "WARN", "entity": name, "code": "PRESS_FIT_NO_BACKING_FACE", "message": f"{name}: {note}"})
            else:
                note = "Arbor press / bench vise clears cleanly with supported backing face."

        results.append({"name": name, "kind": kind, "status": status, "note": note})

    overall = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {"status": overall, "operations": results, "issues": issues}


# ==============================================================================
# 7. Glues, Tapes, Foams & Pours Assembleability & Chemical/Thermal Auditor
# ==============================================================================

_THERMOPLASTIC_CRAZE_SUBSTRATES = {"petg", "asa", "abs", "pc", "polycarbonate", "acrylic", "pmma", "pla"}
_LOW_SURFACE_ENERGY = {"ptfe", "teflon", "hdpe", "ldpe", "pp", "polypropylene", "pom", "delrin", "acetal", "silicone"}


def audit_bonding_and_pours(operations: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Audit glues, tapes (VHB/Kapton), expanding/pour foams, and resin/silicone potting operations."""
    results: List[Dict[str, Any]] = []
    issues: List[Dict[str, Any]] = []

    for idx, op in enumerate(operations):
        name = str(op.get("name") or f"BondOp_{idx + 1}")
        cat = str(op.get("category", "glue")).lower()        # "glue" | "tape" | "foam" | "pour"
        mat = str(op.get("material", "")).lower()            # e.g. "epoxy_2part", "ca_superglue", "vhb_foam", "pu_2part_pour_foam", "epoxy_potting"
        substrates = [str(s).lower() for s in (op.get("substrates") or [])]
        status = "PASS"
        notes: List[str] = []
        manual_note = ""

        def _flag(sev: str, code: str, msg: str) -> None:
            nonlocal status
            if sev == "FAIL" or (sev == "WARN" and status == "PASS"):
                status = sev
            notes.append(msg)
            issues.append({"severity": sev, "entity": name, "code": code, "message": f"{name}: {msg}"})

        if cat == "glue":
            gap = float(op.get("bondline_gap_mm", 0.15))
            mass_g = float(op.get("supported_mass_g", 0.0))
            load_mode = str(op.get("load_mode", "shear")).lower()
            near_optics = bool(op.get("near_optics", False))
            has_mech_capture = bool(op.get("has_mechanical_capture", True))
            cure_hr = float(op.get("cure_hours", 4.0 if "epoxy" in mat else 0.1))

            if ("threadlocker" in mat or "loctite_243" in mat or "loctite_262" in mat) and any(s in _THERMOPLASTIC_CRAZE_SUBSTRATES for s in substrates):
                _flag("FAIL", "SOLVENT_CRAZE_PLASTIC", f"Anaerobic threadlocker (`{mat}`) chemically crazes/cracks {substrates} — omit or use mechanical nyloc/heat-set.")
            if any(s in _LOW_SURFACE_ENERGY for s in substrates) and "polyolefin" not in mat and not op.get("surface_primer"):
                _flag("FAIL", "LOW_SURFACE_ENERGY_NO_BOND", f"Substrate {substrates} resists `{mat}` adhesion — add mechanical interlock or primer.")
            is_ca = bool(_RE_CA_MAT.search(mat))
            if is_ca and near_optics:
                _flag("WARN", "CA_OPTICS_BLOOM_FOG", "Cyanoacrylate outgassing fogs nearby acrylic/glass optics — switch to silicone RTV, UV optical cement, or low-bloom CA.")
            if is_ca and gap > 0.20:
                _flag("WARN", "CA_GAP_TOO_WIDE", f"Bondline gap {gap:.2f} mm > 0.20 mm for standard CA — tighten fit or use gap-filling epoxy.")
            if "epoxy" in mat and gap < 0.08:
                _flag("WARN", "EPOXY_STARVED_JOINT", f"Bondline gap {gap:.2f} mm < 0.08 mm risks starved epoxy joint — add 0.15 mm spacer standoffs.")
            if "uv" in mat and not bool(op.get("uv_line_of_sight", True)):
                _flag("FAIL", "UV_SHADOW_NO_CURE", "UV-cure adhesive inside opaque shadow zone will stay uncured.")
            if mass_g > 50.0 and not has_mech_capture:
                _flag("FAIL", "ADHESIVE_ONLY_HEAVY_PART", f"Supporting {mass_g:.0f} g (>50 g) with adhesive alone violates positive 6-DOF capture — add pins/fasteners.")
            if load_mode == "peel" and not has_mech_capture:
                _flag("WARN", "ADHESIVE_PEEL_LOAD", "Pure peel loading is weakest mode for adhesives — redesign seam for shear/interlock.")
            manual_note = f"Dispense {mat} (gap {gap:.2f} mm); fixture/clamp {cure_hr:.1f} hr before load."

        elif cat == "tape":
            land_w = float(op.get("land_width_mm", 10.0))
            press_ok = bool(op.get("roller_finger_access", True))
            liner_ok = bool(op.get("liner_peel_access", True))
            temp_c = float(op.get("max_operating_temp_c", 45.0))
            fdm_raw = bool(op.get("raw_fdm_surface", False))

            if land_w < 6.0:
                _flag("WARN", "TAPE_LAND_TOO_NARROW", f"Tape bond land {land_w:.1f} mm < 6.0 mm minimum for reliable VHB/PSA hold.")
            if not press_ok:
                _flag("FAIL", "TAPE_NO_PRESSURE_WETOUT", "No finger/roller access to apply 100 kPa wet-out pressure required for VHB/PSA bonding.")
            if not liner_ok:
                _flag("WARN", "TAPE_LINER_TRAPPED", "Release liner cannot be peeled after alignment — add pull-tab notch or apply pre-assembly.")
            if "vhb" in mat and fdm_raw and not op.get("primer_or_sanded"):
                _flag("WARN", "VHB_ON_RAW_FDM", "VHB on un-sanded FDM layer grooves drops peel strength ~50% — sand smooth / IPA wipe or print face-down on smooth bed.")
            if temp_c > 75.0 and "kapton" not in mat and "silicone" not in mat and "high_temp" not in mat:
                _flag("WARN", "TAPE_THERMAL_SOFTENING", f"Operating temp {temp_c:.0f}°C exceeds standard PSA tape (~75°C) — use Kapton/silicone or mechanical clip.")
            manual_note = f"IPA-clean {land_w:.0f} mm land, apply {mat}, roll firmly 15 s (full bond 24 hr)."

        elif cat == "foam":
            pour_dia = float(op.get("pour_port_dia_mm", 12.0))
            vent_dia = float(op.get("vent_port_dia_mm", 5.0))
            vent_at_top = bool(op.get("vent_at_gravity_highpoint", True))
            wall_mm = float(op.get("enclosing_wall_mm", 3.0))
            external_jig = bool(op.get("external_clamp_fixture", False))

            if pour_dia < 10.0:
                _flag("FAIL", "FOAM_POUR_PORT_TOO_SMALL", f"Pour port Ø{pour_dia:.1f} mm < 10 mm — viscous 2-part PU foam will bridge & choke before filling.")
            if vent_dia < 3.5 or not vent_at_top:
                _flag("FAIL", "FOAM_NO_HIGHPOINT_VENT", f"Missing >=4 mm air vent at gravity high-point (got Ø{vent_dia:.1f} mm, top={vent_at_top}) — trapped air creates voids & blowout pressure.")
            if wall_mm < 2.5 and not external_jig:
                _flag("WARN", "FOAM_EXPANSION_BLOWOUT_RISK", f"Enclosing wall {wall_mm:.1f} mm < 2.5 mm without external clamp fixture — expanding foam pressure can bulge walls; pour in staged lifts.")
            manual_note = f"Orient vent port at +Z high-point; pour {mat or '2-part PU foam'} through Ø{pour_dia:.0f} mm port in staged lifts; trim vent overflow after cure."

        elif cat == "pour":
            vol_ml = float(op.get("pour_volume_ml", 30.0))
            port_dia = float(op.get("pour_port_dia_mm", 10.0))
            sealed_dam = bool(op.get("bottom_seams_dammed", True))
            blind_pocket = bool(op.get("has_blind_air_trap", False))
            over_elec = bool(op.get("encapsulates_serviceable_electronics", False))
            fdm_shell = any(s in _THERMOPLASTIC_CRAZE_SUBSTRATES for s in substrates)

            if port_dia < 8.0:
                _flag("WARN", "POUR_PORT_NARROW", f"Pour opening Ø{port_dia:.1f} mm < 8 mm — slow fill & air-bubble entrapment risk.")
            if not sealed_dam:
                _flag("FAIL", "POUR_UNSEALED_BOTTOM_SEAM", "Unsealed seam/wire exit at bottom of potting cavity will leak uncured resin — dam with putty/RTV first.")
            if blind_pocket:
                _flag("WARN", "POUR_BLIND_AIR_TRAP", "Horizontal undercut inside potting volume traps air pockets — tilt fixture during pour or vacuum degas.")
            if "epoxy" in mat and vol_ml > 60.0 and fdm_shell and not op.get("staged_lifts"):
                _flag("WARN", "EXOTHERM_FDM_WARP_RISK", f"Single-lift {vol_ml:.0f} mL epoxy pour in FDM shell ({substrates}) exotherms >75°C and warps prints — split into <=40 mL lifts or use silicone potting.")
            if over_elec:
                _flag("WARN", "IRREVERSIBLE_POTTING_HITL_GATE", "Irreversible potting over electronics — pass full powered bench HITL check BEFORE pouring.")
            manual_note = f"Dam bottom seams; mix/degas {mat or 'potting resin'} ({vol_ml:.0f} mL); pour slowly into corner."

        results.append({
            "name": name,
            "category": cat,
            "material": mat,
            "status": status,
            "notes": notes or [manual_note],
            "manual_handoff": manual_note,
        })

    overall = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {"status": overall, "operation_count": len(results), "operations": results, "issues": issues}


# ==============================================================================
# 8. Tier-B Playable 3D Assembly Replay Scene Builder (`kind: "assembly_replay"`)
# ==============================================================================

def _select_diverse_alt_tools(tool_ids: Sequence[str], max_count: int = 6) -> List[str]:
    """Keep primary tool + best distinct-category archetypes so Tool ↻ shows genuinely different solutions."""
    valid = [tid for tid in tool_ids if tid in TOOL_BY_ID]
    if len(valid) <= max_count:
        return valid
    picked: List[str] = [valid[0]]
    seen_cats = {TOOL_BY_ID[valid[0]].category}
    for tid in valid[1:]:
        cat = TOOL_BY_ID[tid].category
        if cat not in seen_cats:
            picked.append(tid)
            seen_cats.add(cat)
            if len(picked) >= max_count:
                return picked
    for tid in valid[1:]:
        if tid not in picked:
            picked.append(tid)
            if len(picked) >= max_count:
                break
    return picked


def _tool_primitives_for_replay(
    tool_id: str,
    origin: Sequence[float],
    axis: Sequence[float],
    *,
    is_blocked: bool = False,
    handle_dir: Optional[Sequence[float]] = None,
    hit_xyz: Optional[Sequence[float]] = None,
    drill_roll_deg: Optional[float] = None,
    clear_swing_deg: Optional[float] = None,
) -> Dict[str, Any]:
    """Return compact 3D geometric tool silhouette descriptor rendered by Three.js replay engine."""
    prof = TOOL_BY_ID.get(tool_id)
    if prof is None:
        return {"tool_id": tool_id, "label": tool_id, "segments": [], "motion": "axial"}
    if is_blocked:
        col = [0.96, 0.22, 0.24]      # High-contrast crimson for blocked tool
    elif prof.shop_tier == "industrial":
        col = [0.95, 0.76, 0.14]      # Industrial safety yellow (Atlas Copco / Kilews nutrunner)
    elif prof.tool_id == "right_angle_drill_attachment":
        col = [0.14, 0.56, 0.76]      # Muted industrial teal-blue (professional tool housing, never neon cyan!)
    elif prof.is_power:
        col = [0.10, 0.74, 0.54]      # Crisp emerald-teal for passing power tools
    else:
        col = [0.92, 0.58, 0.12]      # Warm amber for manual drivers / L-keys
    segs = [{"z0": s[0], "z1": s[1], "dia": s[2]} for s in prof.axial_segments]
    rad = None
    fixed_rad = None
    pistol = None
    motion = "axial"
    if prof.radial_handle is not None:
        rad = {
            "z": prof.radial_handle[0],
            "length": prof.radial_handle[1],
            "dia": prof.radial_handle[2],
            "arc_deg": min(prof.radial_handle[3], float(clear_swing_deg or prof.radial_handle[3]) * 0.45),
        }
        motion = "swing_arc"
    if prof.fixed_radial_body is not None:
        fixed_rad = {
            "z": prof.fixed_radial_body[0],
            "length": prof.fixed_radial_body[1],
            "dia": prof.fixed_radial_body[2],
            "style": "industrial_nutrunner" if prof.shop_tier == "industrial" else "drill_adapter",
            "drill_roll_deg": float(drill_roll_deg) if drill_roll_deg is not None else 0.0,
        }
    if prof.pistol_grip is not None:
        pistol = {
            "z": prof.pistol_grip[0],
            "length": prof.pistol_grip[1],
            "dia": prof.pistol_grip[2],
            "batt_len": prof.pistol_grip[3],
            "batt_h": prof.pistol_grip[4],
        }
    return {
        "tool_id": prof.tool_id,
        "label": prof.label,
        "is_power": prof.is_power,
        "is_blocked": bool(is_blocked),
        "shop_tier": prof.shop_tier,
        "cost_hint": prof.cost_hint,
        "origin": [round(float(v), 2) for v in origin],
        "axis": [round(float(v), 4) for v in axis],
        "handle_dir": [round(float(v), 4) for v in handle_dir] if handle_dir else None,
        "hit_xyz": [round(float(v), 2) for v in hit_xyz] if hit_xyz else None,
        "color_rgb": col,
        "segments": segs,
        "radial_handle": rad,
        "fixed_radial_body": fixed_rad,
        "pistol_grip": pistol,
        "motion": motion,
        "tilt_deg": prof.tilt_deg,
        "flex_bend_radius_mm": prof.flex_bend_radius_mm,
        "is_t_handle": prof.tool_id == "ball_end_t_handle_150",
    }


def diff_assembleability_audits(
    prev_by_name: Dict[str, Dict[str, Any]],
    curr_by_name: Dict[str, Dict[str, Any]],
    *,
    prev_label: str = "Rev A",
    curr_label: str = "Rev B",
    changed_bodies: Sequence[str] = (),
) -> Dict[str, Any]:
    """Compute a concise, high-signal iteration delta between two assembleability audits.

    Classifies every fastener as:
      - ``fixed``      (FAIL->PASS/WARN or WARN->PASS)
      - ``regressed``  (PASS->WARN/FAIL, WARN->FAIL, or power->manual downgrade)
      - ``upgraded``   (same status, higher ergonomic score or specialty->standard tool)
      - ``tool_changed`` (different tool with same/lower non-regressing status)
      - ``unchanged``  (identical status & recommended tool)
    """
    rank = {"FAIL": 0, "WARN": 1, "PASS": 2}
    per_fastener: Dict[str, Dict[str, Any]] = {}
    fixed_list: List[str] = []
    regressed_list: List[str] = []
    upgraded_list: List[str] = []
    changed_list: List[str] = []

    all_names = sorted(set(prev_by_name.keys()) | set(curr_by_name.keys()))
    for name in all_names:
        pr = prev_by_name.get(name)
        cr = curr_by_name.get(name)
        if pr is None and cr is not None:
            per_fastener[name] = {
                "delta_kind": "added",
                "prev_status": None,
                "curr_status": cr["status"],
                "prev_tool": None,
                "curr_tool": cr["recommended_tool"],
                "score_delta": int(cr.get("ergonomic_score", 0)),
                "delta_note": f"NEW ({curr_label}): {cr['status']} -> {cr['recommended_tool']}",
            }
            changed_list.append(name)
            continue
        if cr is None and pr is not None:
            per_fastener[name] = {
                "delta_kind": "removed",
                "prev_status": pr["status"],
                "curr_status": None,
                "prev_tool": pr["recommended_tool"],
                "curr_tool": None,
                "score_delta": -int(pr.get("ergonomic_score", 0)),
                "delta_note": f"REMOVED in {curr_label}",
            }
            changed_list.append(name)
            continue
        assert pr is not None and cr is not None
        ps, cs = pr["status"], cr["status"]
        pt_id, ct_id = pr.get("recommended_tool_id"), cr.get("recommended_tool_id")
        pt_raw = pr.get("recommended_tool") or "BLOCKED"
        cs_raw = cr.get("recommended_tool") or "BLOCKED"
        pt_lbl = "BLOCKED" if "BLOCKED" in str(pt_raw).upper() else str(pt_raw)
        cs_lbl = "BLOCKED" if "BLOCKED" in str(cs_raw).upper() else str(cs_raw)
        p_sc, c_sc = int(pr.get("ergonomic_score", 0)), int(cr.get("ergonomic_score", 0))
        d_sc = c_sc - p_sc
        pr_rk, cr_rk = rank.get(ps, 0), rank.get(cs, 0)

        if cr_rk > pr_rk:
            dk = "fixed"
            fixed_list.append(name)
            note = f"FIXED ({prev_label} → {curr_label}): {pt_lbl} → {cs_lbl} · Ergo {p_sc} → {c_sc}"
        elif cr_rk < pr_rk or (pr.get("power_tool_possible") and not cr.get("power_tool_possible")):
            dk = "regressed"
            regressed_list.append(name)
            note = f"REGRESSED ({prev_label} → {curr_label}): {pt_lbl} → {cs_lbl} · Ergo {p_sc} → {c_sc}"
        elif pt_id != ct_id:
            if d_sc > 0 or (pr.get("recommended_tool_tier") != "standard" and cr.get("recommended_tool_tier") == "standard"):
                dk = "upgraded"
                upgraded_list.append(name)
                note = f"UPGRADED ({prev_label} → {curr_label}): {pt_lbl} → {cs_lbl} · Ergo {p_sc} → {c_sc}"
            else:
                dk = "tool_changed"
                changed_list.append(name)
                note = f"TOOL CHANGED ({prev_label} → {curr_label}): {pt_lbl} → {cs_lbl} · Ergo {p_sc} → {c_sc}"
        else:
            dk = "unchanged"
            note = ""

        per_fastener[name] = {
            "delta_kind": dk,
            "prev_status": ps,
            "curr_status": cs,
            "prev_tool_id": pt_id,
            "curr_tool_id": ct_id,
            "prev_tool": pt_lbl,
            "curr_tool": cs_lbl,
            "prev_score": p_sc,
            "curr_score": c_sc,
            "score_delta": d_sc,
            "delta_note": note,
        }

    prev_spec = {
        r["recommended_tool_id"]
        for r in prev_by_name.values()
        if r.get("recommended_tool_id") and r.get("recommended_tool_tier") in ("specialty_maker", "industrial")
    }
    curr_spec = {
        r["recommended_tool_id"]
        for r in curr_by_name.values()
        if r.get("recommended_tool_id") and r.get("recommended_tool_tier") in ("specialty_maker", "industrial")
    }
    mean_prev = round(float(np.mean([int(r.get("ergonomic_score", 0)) for r in prev_by_name.values()])), 1) if prev_by_name else 100.0
    mean_curr = round(float(np.mean([int(r.get("ergonomic_score", 0)) for r in curr_by_name.values()])), 1) if curr_by_name else 100.0

    parts = []
    if fixed_list:
        parts.append(f"↑ {len(fixed_list)} fixed")
    if regressed_list:
        parts.append(f"↓ {len(regressed_list)} regressed")
    if upgraded_list:
        parts.append(f"★ {len(upgraded_list)} upgraded")
    if not parts:
        parts.append("No fastener status changes")
    score_diff = round(mean_curr - mean_prev, 1)
    if abs(score_diff) >= 0.1:
        parts.append(f"{score_diff:+.1f} ergo")
    saved_spec = sorted(prev_spec - curr_spec)
    added_spec = sorted(curr_spec - prev_spec)
    if saved_spec:
        parts.append(f"-{len(saved_spec)} specialty tool{'s' if len(saved_spec) > 1 else ''}")

    return {
        "prev_label": prev_label,
        "curr_label": curr_label,
        "changed_bodies": list(changed_bodies),
        "fixed": fixed_list,
        "regressed": regressed_list,
        "upgraded": upgraded_list,
        "tool_changed": changed_list,
        "unchanged_count": sum(1 for v in per_fastener.values() if v["delta_kind"] == "unchanged"),
        "mean_score_prev": mean_prev,
        "mean_score_curr": mean_curr,
        "mean_score_delta": score_diff,
        "specialty_tools_removed": saved_spec,
        "specialty_tools_added": added_spec,
        "summary_line": " · ".join(parts),
        "fasteners": per_fastener,
    }


class IncrementalAssembleabilitySession:
    """Dirty-body incremental assembleability auditor for sub-200 ms design-iteration loops!

    Caches per-body XY spatial grids, content fingerprints, and per-fastener verdicts across
    iterations. On each edit, ONLY changed bodies rebuild their spatial grids and ONLY affected
    fasteners re-run the 16-tool solver, automatically emitting a structured `iteration_diff`.
    """

    def __init__(self, *, shop_tier: str = "maker", owned_tools: Optional[Sequence[str]] = None) -> None:
        self.shop_tier = shop_tier
        self.owned_tools = list(owned_tools) if owned_tools is not None else None
        self._body_fp: Dict[str, str] = {}
        self._body_fast_sig: Dict[str, Tuple[int, int, int, Tuple[int, ...], Tuple[int, ...], int, int, str]] = {}
        self._body_acc: Dict[str, _PrepObs] = {}
        self._body_vf: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        self._fastener_sig: Dict[str, str] = {}
        self._fastener_res: Dict[str, Dict[str, Any]] = {}
        self._last_label: Optional[str] = None
        self._last_results: Optional[Dict[str, Dict[str, Any]]] = None
        self.body_pack_cache: Dict[str, Tuple[str, Dict[str, Any]]] = {}

    def audit_iteration(
        self,
        fasteners: Sequence[Dict[str, Any]],
        bodies: Dict[str, trimesh.Trimesh],
        *,
        step_bodies: Optional[Dict[int, Sequence[str]]] = None,
        label: str = "Rev 1",
    ) -> Dict[str, Any]:
        """Run an incremental assembleability audit and return `(results_by_name, diff, timings_ms)`."""
        t0 = _time.perf_counter()
        changed_bodies: List[str] = []
        dirty_aabbs: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        new_fp: Dict[str, str] = {}
        tracked_cls = trimesh.caching.TrackedArray

        # 1. Detect dirty bodies, compute exact changed-triangle AABBs, & rebuild XY spatial grid ONLY for changed bodies!
        t_acc0 = _time.perf_counter()
        for bname, mesh in bodies.items():
            if mesh is None or len(mesh.faces) == 0:
                continue
            v_raw = mesh.vertices
            f_raw = mesh.faces
            is_tracked = isinstance(v_raw, tracked_cls) and isinstance(f_raw, tracked_cls)
            prev_sig = self._body_fast_sig.get(bname)
            fp: Optional[str] = None
            in_place_mutated = False
            if (
                is_tracked
                and prev_sig is not None
                and prev_sig[0] == id(mesh)
                and prev_sig[1] == id(v_raw)
                and prev_sig[2] == id(f_raw)
                and prev_sig[3] == v_raw.shape
                and prev_sig[4] == f_raw.shape
                and bname in self._body_acc
            ):
                # TrackedArray.__hash__ caches full-buffer hash in O(1) (~4 us) and auto-invalidates on ANY in-place edit!
                vh = hash(v_raw)
                fh = hash(f_raw)
                if vh == prev_sig[5] and fh == prev_sig[6]:
                    fp = prev_sig[7]
                else:
                    in_place_mutated = True
            if fp is None:
                fp = _mesh_fingerprint(mesh)
                if is_tracked:
                    self._body_fast_sig[bname] = (
                        id(mesh), id(v_raw), id(f_raw), v_raw.shape, f_raw.shape, hash(v_raw), hash(f_raw), fp
                    )
                else:
                    self._body_fast_sig.pop(bname, None)
            new_fp[bname] = fp
            if self._body_fp.get(bname) != fp or bname not in self._body_acc:
                changed_bodies.append(bname)
                if in_place_mutated:
                    mesh.metadata.pop("_veriment_xy_accel", None)
                curr_v = np.ascontiguousarray(v_raw, dtype=np.float32)
                curr_f = np.ascontiguousarray(f_raw, dtype=np.uint32)
                prev_vf = self._body_vf.get(bname)
                acc = _get_mesh_accel(mesh)
                self._body_acc[bname] = (
                    bname, acc, acc._bm0, acc._bm1, acc._bm2, acc._bx0, acc._bx1, acc._bx2
                )
                if prev_vf is not None:
                    daabb = _changed_triangles_aabb(prev_vf[0], prev_vf[1], curr_v, curr_f)
                    if daabb is not None:
                        dirty_aabbs[bname] = daabb
                else:
                    dirty_aabbs[bname] = (acc.bmin.astype(np.float64) - 2.0, acc.bmax.astype(np.float64) + 2.0)
                self._body_vf[bname] = (curr_v, curr_f)
        removed_bodies = [bn for bn in self._body_fp if bn not in new_fp]
        for bn in removed_bodies:
            if bn in self._body_acc:
                _, _, bm0, bm1, bm2, bx0, bx1, bx2 = self._body_acc[bn]
                dirty_aabbs[bn] = (
                    np.array([bm0 - 2.0, bm1 - 2.0, bm2 - 2.0], dtype=np.float64),
                    np.array([bx0 + 2.0, bx1 + 2.0, bx2 + 2.0], dtype=np.float64),
                )
            self._body_acc.pop(bn, None)
            self._body_fast_sig.pop(bn, None)
            self.body_pack_cache.pop(bn, None)
            self._body_vf.pop(bn, None)
        changed_set = set(changed_bodies) | set(removed_bodies)
        self._body_fp = new_fp
        accel_ms = round((_time.perf_counter() - t_acc0) * 1000.0, 1)

        # 2. Group fasteners by step (or single step=1) and re-audit ONLY spatially affected or modified fasteners!
        t_aud0 = _time.perf_counter()
        results_by_name: Dict[str, Dict[str, Any]] = {}
        recomputed: List[str] = []
        cached_hits = 0

        steps_present = sorted({int(f.get("step", 1)) for f in fasteners})
        for s in steps_present:
            step_f = [f for f in fasteners if int(f.get("step", 1)) == s]
            if step_bodies is not None:
                obs_names: List[str] = []
                for k in sorted(step_bodies.keys()):
                    if k <= s:
                        obs_names.extend(step_bodies[k])
                obs_names = [bn for bn in obs_names if bn in self._body_acc]
            else:
                obs_names = list(self._body_acc.keys())
            obs_set = set(obs_names)
            step_dirty_bodies = [bn for bn in (obs_set & changed_set) if bn in dirty_aabbs]

            dirty_f: List[Dict[str, Any]] = []
            for f in step_f:
                fname = str(f["name"])
                fsig = (
                    f"{f.get('origin_xyz')}|{f.get('axis_dir')}|{f.get('size')}|{f.get('qty')}|"
                    f"{f.get('drive')}|{f.get('head_dia_mm')}|{f.get('thread_engagement')}|"
                    f"{f.get('back_nut')}|{f.get('back_nut_origin_xyz')}|{f.get('ignore_bodies')}|{sorted(obs_names)}"
                )
                sig_same = (self._fastener_sig.get(fname) == fsig) and (fname in self._fastener_res)
                spatially_hit = False
                if sig_same and step_dirty_bodies:
                    f_ign = set(f.get("ignore_bodies") or ())
                    f_org = np.asarray(f["origin_xyz"], dtype=np.float64)
                    f_ax = np.asarray(f["axis_dir"], dtype=np.float64)
                    f_ax = f_ax / max(_norm3(f_ax), 1e-12)
                    prev_r = self._fastener_res[fname]
                    use_open_env = (
                        self.owned_tools is None
                        and prev_r.get("recommended_tool_id") in ("electric_screwdriver", "cordless_drill")
                        and "cordless_drill" in (prev_r.get("fitting_tools") or ())
                    )
                    for dbn in step_dirty_bodies:
                        if dbn in f_ign:
                            continue
                        dmin, dmax = dirty_aabbs[dbn]
                        if _fastener_hit_by_dirty_aabb(f, f_org, f_ax, dmin, dmax, use_open_envelope=use_open_env):
                            spatially_hit = True
                            break
                if sig_same and not spatially_hit:
                    results_by_name[fname] = self._fastener_res[fname]
                    cached_hits += 1
                else:
                    dirty_f.append(f)
                    self._fastener_sig[fname] = fsig

            if dirty_f:
                step_obs_prep = [self._body_acc[bn] for bn in obs_names if bn in self._body_acc]
                res = audit_fastener_assembleability(
                    dirty_f,
                    step_obs_prep,  # type: ignore[arg-type]
                    shop_tier=self.shop_tier,
                    owned_tools=self.owned_tools,
                )
                for fr in res["fasteners"]:
                    results_by_name[fr["name"]] = fr
                    self._fastener_res[fr["name"]] = fr
                    recomputed.append(fr["name"])

        audit_ms = round((_time.perf_counter() - t_aud0) * 1000.0, 1)
        diff = (
            diff_assembleability_audits(
                self._last_results,
                results_by_name,
                prev_label=self._last_label or "Prev",
                curr_label=label,
                changed_bodies=sorted(changed_set),
            )
            if self._last_results is not None
            else None
        )
        self._last_results = dict(results_by_name)
        self._last_label = label

        total_ms = round((_time.perf_counter() - t0) * 1000.0, 1)
        try:
            from env_core.perf import record_perf
            record_perf(
                "assembleability_incremental" if diff is not None else "assembleability_cold",
                total_ms,
                bodies=len(bodies),
                fasteners=len(fasteners),
                recomputed=len(recomputed),
                cached=cached_hits,
            )
        except Exception:
            pass
        return {
            "label": label,
            "fasteners_by_name": results_by_name,
            "changed_bodies": sorted(changed_set),
            "recomputed_fasteners": recomputed,
            "cached_fasteners": cached_hits,
            "iteration_diff": diff,
            "timings_ms": {
                "dirty_accel_ms": accel_ms,
                "incremental_audit_ms": audit_ms,
                "total_ms": total_ms,
            },
        }


def build_assembly_replay_scene(
    bodies_map: Dict[str, trimesh.Trimesh],
    steps: Sequence[Dict[str, Any]],
    *,
    scene_id: str = "assembly_replay",
    title: str = "Interactive 3D Assembly Replay",
    colors: Optional[Dict[str, Sequence[float]]] = None,
    iteration_diff: Optional[Dict[str, Any]] = None,
    prev_ghost_meshes: Optional[Dict[str, trimesh.Trimesh]] = None,
    body_pack_cache: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None,
    viewer_max_faces: int = 18000,
) -> Dict[str, Any]:
    """Build a playable `veriment.scene3d.v1` (`kind: "assembly_replay"`) timeline scene.

    Supports iteration-over-iteration visual diffing (`iteration_diff` + `prev_ghost_meshes`)
    and `body_pack_cache` so unchanged CAD bodies reuse pre-gzipped buffers in <15 ms!
    """
    from env_core.live_viewer import build_cad_scene

    scene = build_cad_scene(
        bodies_map,
        scene_id=scene_id,
        title=title,
        colors=colors,
        fast_indexed=True,
        show_edges=True,
        viewer_max_faces=viewer_max_faces,
        body_pack_cache=body_pack_cache,
    )
    # Attach optional previous-iteration ghost geometry for modified bodies (1-click "Prev Rev" toggle in 3D!)
    if prev_ghost_meshes:
        ghost_scene = build_cad_scene(
            prev_ghost_meshes,
            scene_id=f"{scene_id}_ghost",
            title="Prev Rev Ghost",
            colors={k: [0.35, 0.72, 0.98] for k in prev_ghost_meshes},
            fast_indexed=True,
            show_edges=True,
            viewer_max_faces=min(viewer_max_faces, 5000),
        )
        for gb in ghost_scene.get("bodies") or []:
            gb["is_prev_ghost"] = True
            gb["ghost_of"] = gb["name"]
            gb["name"] = f"__prev_ghost__{gb['name']}"
            gb["alpha"] = 0.24
            scene["bodies"].append(gb)

    scene["kind"] = "assembly_replay"
    scene["default_layer"] = "both"

    diff_fmap = (iteration_diff or {}).get("fasteners") or {}
    delta_prio = {"regressed": 4, "fixed": 3, "upgraded": 2, "tool_changed": 1, "added": 1, "unchanged": 0}

    timeline_steps: List[Dict[str, Any]] = []
    for s_idx, st in enumerate(steps):
        spot_name = st.get("spotlight_name")
        step_delta = "unchanged"
        step_delta_note = ""
        if spot_name and spot_name in diff_fmap:
            step_delta = str(diff_fmap[spot_name].get("delta_kind", "unchanged"))
            step_delta_note = str(diff_fmap[spot_name].get("delta_note", ""))
        entry: Dict[str, Any] = {
            "step_num": s_idx + 1,
            "phase": str(st.get("phase", "On-Host")),
            "title": str(st.get("title", f"Step {s_idx + 1}")),
            "short_title": str(st.get("short_title") or st.get("title") or f"Step {s_idx + 1}"),
            "active_bodies": list(st.get("active_bodies") or []),
            "hidden_bodies": list(st.get("hidden_bodies") or []),
            "bench_only": bool(st.get("bench_only", False)),
            "spotlight_name": spot_name,
            "path_offsets": [list(map(float, pt)) for pt in (st.get("path_offsets") or [[0.0, 0.0, 0.0]])],
            "callout": str(st.get("callout", "")),
            "tradeoff": str(st.get("tradeoff", "")),
            "severity": str(st.get("severity", "pass")),
            "blocker_body": st.get("blocker_body"),
            "blocker_dist_mm": st.get("blocker_dist_mm"),
            "delta_kind": step_delta,
            "delta_note": step_delta_note,
        }
        tmeta_step = st.get("fitting_tool_meta") or {}
        if st.get("tool_id") and st.get("tool_origin") and st.get("tool_axis"):
            tid = str(st["tool_id"])
            if tid == "heat_set_iron":
                entry["tool"] = {
                    "tool_id": "heat_set_iron",
                    "label": "Soldering Iron (Heat-Set Insert)",
                    "is_power": True,
                    "origin": [round(float(v), 2) for v in st["tool_origin"]],
                    "axis": [round(float(v), 4) for v in st["tool_axis"]],
                    "color_rgb": [0.95, 0.45, 0.12],
                    "segments": [
                        {"z0": 0.5, "z1": 42.0, "dia": float(st.get("heat_keepout_dia_mm", 14.0))},
                        {"z0": 42.0, "z1": 165.0, "dia": 22.0},
                    ],
                    "radial_handle": None,
                    "motion": "axial",
                    "tilt_deg": 0.0,
                }
            elif tid in ("glue_nozzle", "pour_nozzle"):
                entry["tool"] = {
                    "tool_id": tid,
                    "label": str(st.get("tool_label", "Dispensing / Pour Nozzle")),
                    "is_power": False,
                    "origin": [round(float(v), 2) for v in st["tool_origin"]],
                    "axis": [round(float(v), 4) for v in st["tool_axis"]],
                    "color_rgb": [0.22, 0.74, 0.97],
                    "segments": [
                        {"z0": 1.0, "z1": 65.0, "dia": float(st.get("nozzle_dia_mm", 9.0))},
                        {"z0": 65.0, "z1": 145.0, "dia": 34.0},
                    ],
                    "radial_handle": None,
                    "motion": "axial",
                    "tilt_deg": 0.0,
                }
            else:
                m0 = tmeta_step.get(tid) or {}
                entry["tool"] = _tool_primitives_for_replay(
                    tid,
                    st["tool_origin"],
                    st["tool_axis"],
                    is_blocked=False,
                    handle_dir=m0.get("handle_dir") or st.get("tool_handle_dir"),
                    drill_roll_deg=m0.get("drill_roll_deg", st.get("tool_drill_roll_deg")),
                    clear_swing_deg=m0.get("clear_swing_deg"),
                )
            # Ranked working fallback tools using EACH tool's OWN verified handle_dir & drill_roll_deg!
            alt_ids: List[str] = []
            if st.get("tool_id") and st["tool_id"] in TOOL_BY_ID:
                alt_ids.append(str(st["tool_id"]))
            for fid in (st.get("fallback_tool_ids") or st.get("fitting_tools") or []):
                if fid in TOOL_BY_ID and fid not in alt_ids:
                    alt_ids.append(str(fid))
            alt_ids = _select_diverse_alt_tools(alt_ids, max_count=6)
            if alt_ids:
                entry["alt_tools"] = [
                    _tool_primitives_for_replay(
                        aid,
                        st["tool_origin"],
                        st["tool_axis"],
                        is_blocked=False,
                        handle_dir=(tmeta_step.get(aid) or {}).get("handle_dir") or st.get("tool_handle_dir"),
                        drill_roll_deg=(tmeta_step.get(aid) or {}).get("drill_roll_deg"),
                        clear_swing_deg=(tmeta_step.get(aid) or {}).get("clear_swing_deg"),
                    )
                    for aid in alt_ids
                ]
                if "tool" not in entry:
                    entry["tool"] = entry["alt_tools"][0]

        if st.get("blocked_tool_id") and st.get("tool_origin") and st.get("tool_axis"):
            entry["blocked_tool"] = _tool_primitives_for_replay(
                str(st["blocked_tool_id"]),
                st["tool_origin"],
                st["tool_axis"],
                is_blocked=True,
                handle_dir=st.get("blocked_handle_dir") or st.get("tool_handle_dir"),
                hit_xyz=st.get("blocked_hit_xyz"),
            )
        # Compact clickable 3D screw-group pins showing ALL fasteners checked in this macro step!
        raw_pins = st.get("fastener_pins") or []
        if raw_pins:
            pins_out: List[Dict[str, Any]] = []
            for pin in raw_pins:
                p_tid = pin.get("tool_id")
                p_org = pin.get("origin")
                p_ax = pin.get("axis")
                if not p_org or not p_ax:
                    continue
                p_meta = pin.get("fitting_tool_meta") or {}
                p_d = diff_fmap.get(str(pin.get("name", ""))) or {}
                p_dk = str(p_d.get("delta_kind", "unchanged"))
                p_entry: Dict[str, Any] = {
                    "name": str(pin.get("name", "Fastener")),
                    "qty": int(pin.get("qty", 1)),
                    "size": str(pin.get("size", "M3")),
                    "status": str(pin.get("status", "pass")).lower(),
                    "tier": str(pin.get("tier", "standard")),
                    "origin": [round(float(v), 2) for v in p_org],
                    "axis": [round(float(v), 4) for v in p_ax],
                    "callout": str(pin.get("callout", "")),
                    "tradeoff": str(pin.get("tradeoff", "")),
                    "blocker_body": pin.get("blocker_body"),
                    "blocker_dist_mm": pin.get("blocker_dist_mm"),
                    "hidden_bodies": list(pin.get("hidden_bodies") or []),
                    "delta_kind": p_dk,
                    "delta_note": str(p_d.get("delta_note", "")),
                }
                if delta_prio.get(p_dk, 0) > delta_prio.get(entry["delta_kind"], 0):
                    entry["delta_kind"] = p_dk
                    if p_d.get("delta_note"):
                        entry["delta_note"] = str(p_d["delta_note"])
                if p_tid and p_tid in TOOL_BY_ID:
                    pm0 = p_meta.get(str(p_tid)) or {}
                    p_entry["tool"] = _tool_primitives_for_replay(
                        str(p_tid),
                        p_org,
                        p_ax,
                        is_blocked=False,
                        handle_dir=pm0.get("handle_dir") or pin.get("handle_dir"),
                        drill_roll_deg=pm0.get("drill_roll_deg", pin.get("drill_roll_deg")),
                        clear_swing_deg=pm0.get("clear_swing_deg"),
                    )
                p_alts = []
                if p_tid and p_tid in TOOL_BY_ID:
                    p_alts.append(str(p_tid))
                for fid in (pin.get("fallback_tool_ids") or []):
                    if fid in TOOL_BY_ID and fid not in p_alts:
                        p_alts.append(str(fid))
                p_alts = _select_diverse_alt_tools(p_alts, max_count=6)
                if p_alts:
                    p_entry["alt_tools"] = [
                        _tool_primitives_for_replay(
                            aid,
                            p_org,
                            p_ax,
                            is_blocked=False,
                            handle_dir=(p_meta.get(aid) or {}).get("handle_dir") or pin.get("handle_dir"),
                            drill_roll_deg=(p_meta.get(aid) or {}).get("drill_roll_deg"),
                            clear_swing_deg=(p_meta.get(aid) or {}).get("clear_swing_deg"),
                        )
                        for aid in p_alts
                    ]
                if pin.get("blocked_tool_id") and pin["blocked_tool_id"] in TOOL_BY_ID:
                    p_entry["blocked_tool"] = _tool_primitives_for_replay(
                        str(pin["blocked_tool_id"]),
                        p_org,
                        p_ax,
                        is_blocked=True,
                        handle_dir=pin.get("blocked_handle_dir") or pin.get("handle_dir"),
                        hit_xyz=pin.get("blocked_hit_xyz"),
                    )
                pins_out.append(p_entry)
            if pins_out:
                entry["fastener_pins"] = pins_out
        timeline_steps.append(entry)

    tl_meta: Dict[str, Any] = {"steps": timeline_steps}
    if iteration_diff:
        tl_meta["iteration_diff"] = {
            "prev_label": iteration_diff.get("prev_label"),
            "curr_label": iteration_diff.get("curr_label"),
            "summary_line": iteration_diff.get("summary_line"),
            "changed_bodies": iteration_diff.get("changed_bodies") or [],
            "fixed_count": len(iteration_diff.get("fixed") or []),
            "regressed_count": len(iteration_diff.get("regressed") or []),
            "upgraded_count": len(iteration_diff.get("upgraded") or []),
            "mean_score_prev": iteration_diff.get("mean_score_prev"),
            "mean_score_curr": iteration_diff.get("mean_score_curr"),
            "mean_score_delta": iteration_diff.get("mean_score_delta"),
        }
        # Auto-land on highest-impact changed step (regressed > fixed > upgraded) so iteration diffs appear instantly!
        if timeline_steps:
            best_init = max(
                range(len(timeline_steps)),
                key=lambda k: (delta_prio.get(timeline_steps[k].get("delta_kind", "unchanged"), 0), -k),
            )
            if delta_prio.get(timeline_steps[best_init].get("delta_kind", "unchanged"), 0) > 0:
                tl_meta["initial_step"] = best_init
    if prev_ghost_meshes:
        tl_meta["has_prev_ghost"] = True
    scene["assembly_timeline"] = tl_meta
    scene["caption"] = f"{len(timeline_steps)} assembly steps · Scrub timeline or toggle blocked tool comparison"
    return scene

