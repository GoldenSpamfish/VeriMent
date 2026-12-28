"""High-Performance Multi-Layer Octilinear, Differential-Pair & Length-Matching PCB Router.

Runs natively in NumPy/Python before invoking KiCad `pcbnew` (or `board_writer`) to emit
native tracks, vias, diff pairs, Faraday fences, and collision-free silkscreen.
"""

from __future__ import annotations

from dataclasses import dataclass
import heapq
import math
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np


@dataclass
class TrackSeg:
    layer: str
    net: str
    x1: float
    y1: float
    x2: float
    y2: float
    width_mm: float

    @property
    def length_mm(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


@dataclass
class ViaItem:
    net: str
    x: float
    y: float
    dia_mm: float
    drill_mm: float
    layers: Tuple[str, str] = ("F.Cu", "B.Cu")


@dataclass
class SilkTextItem:
    text: str
    x: float
    y: float
    layer: str = "F.SilkS"
    size_mm: float = 0.9
    thick_mm: float = 0.15
    rot_deg: float = 0.0


@dataclass
class PadObstacle:
    ref: str
    pad_num: str
    net: str
    net_code: int
    x: float
    y: float
    size_x: float
    size_y: float
    angle: float
    drill: float
    is_tht: bool
    is_npth: bool
    layers: Tuple[str, ...]
    pad_clearance: float = 0.0
    drill_y: float = 0.0


def _rotated_half_extents(sx: float, sy: float, angle_deg: float) -> Tuple[float, float]:
    rad = math.radians(angle_deg)
    ca, sa = abs(math.cos(rad)), abs(math.sin(rad))
    return (0.5 * (sx * ca + sy * sa), 0.5 * (sx * sa + sy * ca))


def point_in_poly_with_margin(
    x: float,
    y: float,
    poly_mm: Sequence[Tuple[float, float]],
    margin_mm: float = 0.0,
) -> bool:
    """Winding-independent point-in-polygon with signed Euclidean edge margin (mm).

    Positive `margin_mm` expands outward; negative `margin_mm` shrinks inward.
    """
    n = len(poly_mm)
    if n < 3:
        return False
    inside = False
    min_d2 = 1e30
    j = n - 1
    for i in range(n):
        xi, yi = float(poly_mm[i][0]), float(poly_mm[i][1])
        xj, yj = float(poly_mm[j][0]), float(poly_mm[j][1])
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        dx, dy = xi - xj, yi - yj
        l2 = dx * dx + dy * dy
        if l2 <= 1e-18:
            d2 = (x - xj) * (x - xj) + (y - yj) * (y - yj)
        else:
            t = ((x - xj) * dx + (y - yj) * dy) / l2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            px = xj + t * dx
            py = yj + t * dy
            d2 = (x - px) * (x - px) + (y - py) * (y - py)
        if d2 < min_d2:
            min_d2 = d2
        j = i
    dist = math.sqrt(min_d2)
    if margin_mm >= 0.0:
        return inside or (dist <= margin_mm + 1e-12)
    return inside and (dist >= -margin_mm - 1e-12)


def points_in_poly_with_margin(
    pts_xy: np.ndarray,
    poly_mm: Sequence[Tuple[float, float]],
    margin_mm: float = 0.0,
) -> np.ndarray:
    """Vectorized winding-independent point-in-polygon with signed Euclidean margin (mm)."""
    pts = np.asarray(pts_xy, dtype=float)
    m = len(pts)
    if m == 0 or len(poly_mm) < 3:
        return np.zeros(m, dtype=bool)
    verts = np.asarray(poly_mm, dtype=float)
    v_next = np.roll(verts, -1, axis=0)
    px = pts[:, 0]
    py = pts[:, 1]
    inside = np.zeros(m, dtype=bool)
    min_d2 = np.full(m, np.inf, dtype=float)
    for k in range(len(verts)):
        x1, y1 = float(verts[k, 0]), float(verts[k, 1])
        x2, y2 = float(v_next[k, 0]), float(v_next[k, 1])
        if y1 != y2:
            cross = (y1 > py) ^ (y2 > py)
            if np.any(cross):
                x_int = (x2 - x1) * (py[cross] - y1) / (y2 - y1) + x1
                inside[cross] ^= (px[cross] < x_int)
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        if l2 <= 1e-18:
            d2 = (px - x1) ** 2 + (py - y1) ** 2
        else:
            t = np.clip(((px - x1) * dx + (py - y1) * dy) / l2, 0.0, 1.0)
            d2 = (px - (x1 + t * dx)) ** 2 + (py - (y1 + t * dy)) ** 2
        min_d2 = np.minimum(min_d2, d2)
    dist = np.sqrt(min_d2)
    if margin_mm >= 0.0:
        return inside | (dist <= margin_mm + 1e-12)
    return inside & (dist >= -margin_mm - 1e-12)


def _segments_intersect(
    a1: Tuple[float, float],
    a2: Tuple[float, float],
    b1: Tuple[float, float],
    b2: Tuple[float, float],
) -> bool:
    def _ccw(p: Tuple[float, float], q: Tuple[float, float], r: Tuple[float, float]) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1, d2 = _ccw(a1, a2, b1), _ccw(a1, a2, b2)
    d3, d4 = _ccw(b1, b2, a1), _ccw(b1, b2, a2)
    return (d1 * d2 < -1e-9) and (d3 * d4 < -1e-9)


class MultiLayerRouter:
    """Fast octilinear (0/45/90 deg) multi-layer router with diff pairs, congestion & length matching."""

    def __init__(
        self,
        board_w_mm: float,
        board_h_mm: float,
        routable_layers: Sequence[str] = ("F.Cu", "B.Cu"),
        *,
        grid_mm: float = 0.25,
        edge_clearance_mm: float = 0.45,
        hole_to_hole_mm: float = 0.42,
        hole_to_copper_mm: float = 0.25,
        board_polygon: Optional[Sequence[Tuple[float, float]]] = None,
    ) -> None:
        self.board_w = float(board_w_mm)
        self.board_h = float(board_h_mm)
        self.g = float(grid_mm)
        self.routable_layers = list(routable_layers)
        self.layer_to_idx: Dict[str, int] = {name: i for i, name in enumerate(self.routable_layers)}
        self.nl = len(self.routable_layers)
        self.nx = int(round(self.board_w / self.g)) + 1
        self.ny = int(round(self.board_h / self.g)) + 1
        self.hole_to_hole_mm = float(hole_to_hole_mm)
        self.hole_to_copper_mm = float(hole_to_copper_mm)
        self.edge_clearance_mm = float(edge_clearance_mm)
        self.board_polygon: Optional[List[Tuple[float, float]]] = (
            [(float(p[0]), float(p[1])) for p in board_polygon] if board_polygon and len(board_polygon) >= 3 else None
        )

        # Grids: occ[L, y, x]: 0=free, -1=permanent keepout/edge/NPTH, >0=net_code
        self.occ = np.zeros((self.nl, self.ny, self.nx), dtype=np.int32)
        self.pad_net = np.zeros((self.nl, self.ny, self.nx), dtype=np.int32)
        self.hole_blk = np.zeros((self.ny, self.nx), dtype=np.uint8)
        self.via_keepout = np.zeros((self.ny, self.nx), dtype=np.uint8)
        self.cong = np.zeros((self.nl, self.ny, self.nx), dtype=np.float32)

        # Edge clearance border
        margin_cells = max(1, int(math.ceil((edge_clearance_mm + 0.10) / self.g)))
        self.occ[:, :margin_cells, :] = -1
        self.occ[:, -margin_cells:, :] = -1
        self.occ[:, :, :margin_cells] = -1
        self.occ[:, :, -margin_cells:] = -1
        self.via_keepout[:margin_cells + 1, :] = 1
        self.via_keepout[-margin_cells - 1:, :] = 1
        self.via_keepout[:, :margin_cells + 1] = 1
        self.via_keepout[:, -margin_cells - 1:] = 1

        # Optional non-rectangular polygon mask
        if self.board_polygon is not None:
            xs = np.arange(self.nx) * self.g
            ys = np.arange(self.ny) * self.g
            gx, gy = np.meshgrid(xs, ys)
            pts = np.column_stack([gx.ravel(), gy.ravel()])
            inside = points_in_poly_with_margin(pts, self.board_polygon, -edge_clearance_mm)
            out_mask = ~inside.reshape((self.ny, self.nx))
            self.occ[:, out_mask] = -1
            self.via_keepout[out_mask] = 1

        # Incremental flat Python lists mirror NumPy grids (eliminates per-route .tolist() copies)
        self.occ_flat: List[List[int]] = [self.occ[li].ravel().tolist() for li in range(self.nl)]
        self.cong_flat: List[List[float]] = [[0.0] * (self.nx * self.ny) for _ in range(self.nl)]
        self.hole_blk_flat: List[int] = self.hole_blk.ravel().tolist()
        self.via_keepout_flat: List[int] = self.via_keepout.ravel().tolist()

        # Spatial hash for O(1) hole clearance queries (cell size = 4.0 mm)
        self._hole_cell_mm = 4.0
        self._hole_buckets: Dict[Tuple[int, int], List[Tuple[float, float, float, int]]] = {}
        self._max_hole_r = 0.0
        self._disc_cache: Dict[int, List[Tuple[int, int]]] = {}

        self.holes: List[Tuple[float, float, float, int]] = []  # (x, y, drill_radius, net_code)
        self.tracks: List[TrackSeg] = []
        self.vias: List[ViaItem] = []
        self.silk_texts: List[SilkTextItem] = []
        self.net_nodes: Dict[int, List[Tuple[float, float, int]]] = {}
        self.pads_by_net: Dict[int, List[PadObstacle]] = {}
        self.all_pads: List[PadObstacle] = []
        self.small_pads: List[Tuple[float, float, float, float]] = []
        self.silk_block_boxes_f: List[Tuple[float, float, float, float]] = []
        self.silk_block_boxes_b: List[Tuple[float, float, float, float]] = []
        self.silk_block_boxes = self.silk_block_boxes_f

    def _to_ij(self, x: float, y: float) -> Tuple[int, int]:
        ix = max(0, min(self.nx - 1, int(round(x / self.g))))
        iy = max(0, min(self.ny - 1, int(round(y / self.g))))
        return ix, iy

    def _disc_offsets(self, r_mm: float) -> List[Tuple[int, int]]:
        """Cached integer `(dx, dy)` grid offsets inside radius `r_mm` (zero NumPy allocs in A* loop)."""
        key = int(round(r_mm * 1000.0))
        cached = self._disc_cache.get(key)
        if cached is not None:
            return cached
        rc = int(math.ceil(r_mm / self.g))
        r2 = (r_mm + 1e-6) ** 2
        g = self.g
        offs: List[Tuple[int, int]] = []
        for dy in range(-rc, rc + 1):
            y2 = (dy * g) ** 2
            for dx in range(-rc, rc + 1):
                if (dx * g) ** 2 + y2 <= r2:
                    offs.append((dx, dy))
        self._disc_cache[key] = offs
        return offs

    def mark_rect(
        self,
        layer_indices: Sequence[int],
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        code: int,
        *,
        is_pad: bool = False,
        pad_only: bool = False,
    ) -> None:
        ix1 = max(0, int(math.floor(min(x1, x2) / self.g)))
        iy1 = max(0, int(math.floor(min(y1, y2) / self.g)))
        ix2 = min(self.nx - 1, int(math.ceil(max(x1, x2) / self.g)))
        iy2 = min(self.ny - 1, int(math.ceil(max(y1, y2) / self.g)))
        if ix2 < ix1 or iy2 < iy1:
            return
        nx = self.nx
        span_x = ix2 - ix1 + 1
        row_neg = [-1] * span_x
        for li in layer_indices:
            if not (0 <= li < self.nl):
                continue
            if not pad_only:
                sub = self.occ[li, iy1 : iy2 + 1, ix1 : ix2 + 1]
                flat = self.occ_flat[li]
                if code == -1:
                    sub[:, :] = -1
                    for iy in range(iy1, iy2 + 1):
                        off = iy * nx + ix1
                        flat[off : off + span_x] = row_neg
                else:
                    mask = sub != -1
                    sub[mask] = code
                    for iy in range(iy1, iy2 + 1):
                        off = iy * nx
                        for ix in range(ix1, ix2 + 1):
                            idx = off + ix
                            if flat[idx] != -1:
                                flat[idx] = code
            if is_pad:
                self.pad_net[li, iy1 : iy2 + 1, ix1 : ix2 + 1] = code

    def mark_disc(
        self,
        layer_indices: Sequence[int],
        cx: float,
        cy: float,
        radius_mm: float,
        code: int,
    ) -> None:
        ix1 = max(0, int(math.floor((cx - radius_mm) / self.g)))
        iy1 = max(0, int(math.floor((cy - radius_mm) / self.g)))
        ix2 = min(self.nx - 1, int(math.ceil((cx + radius_mm) / self.g)))
        iy2 = min(self.ny - 1, int(math.ceil((cy + radius_mm) / self.g)))
        if ix2 < ix1 or iy2 < iy1:
            return
        xs = (np.arange(ix1, ix2 + 1) * self.g) - cx
        ys = (np.arange(iy1, iy2 + 1) * self.g) - cy
        d2 = xs[None, :] ** 2 + ys[:, None] ** 2
        inside = d2 <= (radius_mm * radius_mm)
        nx = self.nx
        for li in layer_indices:
            if not (0 <= li < self.nl):
                continue
            sub = self.occ[li, iy1 : iy2 + 1, ix1 : ix2 + 1]
            mask = inside & (sub != -1 if code != -1 else True)
            sub[mask] = code
            flat = self.occ_flat[li]
            ry, rx = np.nonzero(mask)
            for dy_i, dx_i in zip(ry.tolist(), rx.tolist()):
                flat[(iy1 + dy_i) * nx + (ix1 + dx_i)] = code

    def mark_keepout_rect(
        self,
        layers: Sequence[str | int],
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        block_tracks: bool = True,
        block_vias: bool = True,
    ) -> None:
        idxs = [self.layer_to_idx[ly] if isinstance(ly, str) else int(ly) for ly in layers if (isinstance(ly, int) or ly in self.layer_to_idx)]
        if block_tracks and idxs:
            self.mark_rect(idxs, x1, y1, x2, y2, -1)
        if block_vias:
            ix1 = max(0, int(math.floor(min(x1, x2) / self.g)))
            iy1 = max(0, int(math.floor(min(y1, y2) / self.g)))
            ix2 = min(self.nx - 1, int(math.ceil(max(x1, x2) / self.g)))
            iy2 = min(self.ny - 1, int(math.ceil(max(y1, y2) / self.g)))
            if ix2 >= ix1 and iy2 >= iy1:
                self.via_keepout[iy1 : iy2 + 1, ix1 : ix2 + 1] = 1
                span_x = ix2 - ix1 + 1
                row_ones = [1] * span_x
                for iy in range(iy1, iy2 + 1):
                    off = iy * self.nx + ix1
                    self.via_keepout_flat[off : off + span_x] = row_ones

    def mark_keepout_poly(
        self,
        layers: Sequence[str | int],
        poly_mm: Sequence[Tuple[float, float]],
        *,
        block_tracks: bool = True,
        block_vias: bool = True,
    ) -> None:
        if len(poly_mm) < 3:
            return
        xs_p = [p[0] for p in poly_mm]
        ys_p = [p[1] for p in poly_mm]
        ix1 = max(0, int(math.floor(min(xs_p) / self.g)))
        iy1 = max(0, int(math.floor(min(ys_p) / self.g)))
        ix2 = min(self.nx - 1, int(math.ceil(max(xs_p) / self.g)))
        iy2 = min(self.ny - 1, int(math.ceil(max(ys_p) / self.g)))
        if ix2 < ix1 or iy2 < iy1:
            return
        gx, gy = np.meshgrid(np.arange(ix1, ix2 + 1) * self.g, np.arange(iy1, iy2 + 1) * self.g)
        pts = np.column_stack([gx.ravel(), gy.ravel()])
        mask = points_in_poly_with_margin(pts, poly_mm, 0.05).reshape(iy2 - iy1 + 1, ix2 - ix1 + 1)
        ry, rx = np.nonzero(mask)
        idxs = [self.layer_to_idx[ly] if isinstance(ly, str) else int(ly) for ly in layers if (isinstance(ly, int) or ly in self.layer_to_idx)]
        if block_tracks:
            for li in idxs:
                if 0 <= li < self.nl:
                    self.occ[li, iy1 : iy2 + 1, ix1 : ix2 + 1][mask] = -1
                    flat = self.occ_flat[li]
                    for dy_i, dx_i in zip(ry.tolist(), rx.tolist()):
                        flat[(iy1 + dy_i) * self.nx + (ix1 + dx_i)] = -1
        if block_vias:
            self.via_keepout[iy1 : iy2 + 1, ix1 : ix2 + 1][mask] = 1
            for dy_i, dx_i in zip(ry.tolist(), rx.tolist()):
                self.via_keepout_flat[(iy1 + dy_i) * self.nx + (ix1 + dx_i)] = 1

    def _add_hole(self, hx: float, hy: float, drill_dia: float, net_code: int) -> None:
        hr = 0.5 * drill_dia
        entry = (hx, hy, hr, net_code)
        self.holes.append(entry)
        if hr > self._max_hole_r:
            self._max_hole_r = hr
        bx, by = int(math.floor(hx / self._hole_cell_mm)), int(math.floor(hy / self._hole_cell_mm))
        self._hole_buckets.setdefault((bx, by), []).append(entry)

        blk_r = hr + self.hole_to_hole_mm + 0.16
        ix1 = max(0, int(math.floor((hx - blk_r) / self.g)))
        iy1 = max(0, int(math.floor((hy - blk_r) / self.g)))
        ix2 = min(self.nx - 1, int(math.ceil((hx + blk_r) / self.g)))
        iy2 = min(self.ny - 1, int(math.ceil((hy + blk_r) / self.g)))
        if ix2 >= ix1 and iy2 >= iy1:
            xs = (np.arange(ix1, ix2 + 1) * self.g) - hx
            ys = (np.arange(iy1, iy2 + 1) * self.g) - hy
            d2 = xs[None, :] ** 2 + ys[:, None] ** 2
            hit_mask = d2 <= blk_r * blk_r
            self.hole_blk[iy1 : iy2 + 1, ix1 : ix2 + 1][hit_mask] = 1
            ry, rx = np.nonzero(hit_mask)
            for dy_i, dx_i in zip(ry.tolist(), rx.tolist()):
                self.hole_blk_flat[(iy1 + dy_i) * self.nx + (ix1 + dx_i)] = 1

    def register_pad(self, pad: PadObstacle, *, tight_clearance: Optional[float] = None) -> None:
        self.all_pads.append(pad)
        self.pads_by_net.setdefault(pad.net_code, []).append(pad)
        eff_drill = max(pad.drill, pad.drill_y)
        rx, ry = _rotated_half_extents(pad.size_x, pad.size_y, pad.angle)
        rx = max(rx, 0.5 * eff_drill)
        ry = max(ry, 0.5 * eff_drill)
        if pad.is_tht and eff_drill > 0.05:
            # For slotted holes, register both ends + center so hole clearance covers the full slot
            if pad.drill_y > 0.05 and abs(pad.drill_y - pad.drill) > 0.1:
                reach = 0.5 * abs(pad.drill - pad.drill_y)
                d_minor = min(pad.drill, pad.drill_y)
                rad = math.radians(pad.angle)
                dx, dy = (reach * math.cos(rad), -reach * math.sin(rad)) if pad.drill > pad.drill_y else (reach * math.sin(rad), reach * math.cos(rad))
                self._add_hole(pad.x - dx, pad.y - dy, d_minor, pad.net_code)
                self._add_hole(pad.x + dx, pad.y + dy, d_minor, pad.net_code)
                self._add_hole(pad.x, pad.y, d_minor, pad.net_code)
            else:
                self._add_hole(pad.x, pad.y, eff_drill, pad.net_code)
            box = (pad.x - rx - 0.3, pad.y - ry - 0.3, pad.x + rx + 0.3, pad.y + ry + 0.3)
            self.silk_block_boxes_f.append(box)
            self.silk_block_boxes_b.append(box)
        else:
            box = (pad.x - rx - 0.25, pad.y - ry - 0.25, pad.x + rx + 0.25, pad.y + ry + 0.25)
            if "F.Cu" in pad.layers:
                self.silk_block_boxes_f.append(box)
            if "B.Cu" in pad.layers:
                self.silk_block_boxes_b.append(box)

        if pad.is_tht or "*.Cu" in pad.layers:
            l_idxs = list(range(self.nl))
        elif "F&B.Cu" in pad.layers:
            l_idxs = [i for i in (self.layer_to_idx.get("F.Cu"), self.layer_to_idx.get("B.Cu")) if i is not None]
            if not l_idxs:
                l_idxs = [0] if self.nl == 1 else [0, self.nl - 1]
        else:
            l_idxs = [self.layer_to_idx[ly] for ly in pad.layers if ly in self.layer_to_idx]
            if not l_idxs:
                l_idxs = [0]

        if tight_clearance is not None:
            pad_clr = tight_clearance
        elif pad.is_npth:
            pad_clr = max(self.hole_to_copper_mm, 0.32)
        elif pad.is_tht:
            pad_clr = 0.08
        else:
            pad_clr = pad.pad_clearance

        if not pad.is_tht and not pad.is_npth and min(pad.size_x, pad.size_y) < 2.0:
            self.small_pads.append((pad.x - rx - 0.2, pad.y - ry - 0.2, pad.x + rx + 0.2, pad.y + ry + 0.2))
        code = -1 if (pad.is_npth or pad.net_code <= 0) else pad.net_code
        self.mark_rect(l_idxs, pad.x - rx - pad_clr, pad.y - ry - pad_clr, pad.x + rx + pad_clr, pad.y + ry + pad_clr, code, is_pad=True)

    def mark_track(self, layer_idx: int, x1: float, y1: float, x2: float, y2: float, half_w_mm: float, net_code: int) -> None:
        dist = math.hypot(x2 - x1, y2 - y1)
        steps = max(1, int(math.ceil(dist / max(self.g * 0.5, 0.05))))
        pad_r = half_w_mm + 0.01
        if abs(x1 - x2) < 1e-5 or abs(y1 - y2) < 1e-5:
            self.mark_rect([layer_idx], min(x1, x2) - pad_r, min(y1, y2) - pad_r, max(x1, x2) + pad_r, max(y1, y2) + pad_r, net_code)
            return
        for s in range(steps + 1):
            t = s / steps
            px = x1 + (x2 - x1) * t
            py = y1 + (y2 - y1) * t
            self.mark_rect([layer_idx], px - pad_r, py - pad_r, px + pad_r, py + pad_r, net_code)

    def mark_via(self, vx: float, vy: float, pad_r_mm: float, net_code: int, drill_dia: float) -> None:
        self._add_hole(vx, vy, drill_dia, net_code)
        self.mark_disc(list(range(self.nl)), vx, vy, pad_r_mm + 0.02, net_code)
        vbox = (vx - pad_r_mm - 0.2, vy - pad_r_mm - 0.2, vx + pad_r_mm + 0.2, vy + pad_r_mm + 0.2)
        self.silk_block_boxes_f.append(vbox)
        self.silk_block_boxes_b.append(vbox)

    def hole_ok(self, x: float, y: float, drill_dia: float) -> bool:
        ix, iy = self._to_ij(x, y)
        if self.via_keepout_flat[iy * self.nx + ix]:
            return False
        vr = 0.5 * drill_dia
        min_gap = self.hole_to_hole_mm + 0.04
        reach = vr + self._max_hole_r + min_gap
        cs = self._hole_cell_mm
        bx0 = int(math.floor((x - reach) / cs))
        bx1 = int(math.floor((x + reach) / cs))
        by0 = int(math.floor((y - reach) / cs))
        by1 = int(math.floor((y + reach) / cs))
        buckets = self._hole_buckets
        for bx in range(bx0, bx1 + 1):
            for by in range(by0, by1 + 1):
                b = buckets.get((bx, by))
                if not b:
                    continue
                for hx, hy, hr, _ in b:
                    lim = vr + hr + min_gap
                    if (x - hx) ** 2 + (y - hy) ** 2 < lim * lim:
                        return False
        return True

    def via_ok(
        self,
        vx: float,
        vy: float,
        via_dia: float,
        via_drill: float,
        net_code: int,
        clr_mm: float,
        *,
        layer_indices: Optional[Sequence[int]] = None,
    ) -> bool:
        """Fast allocation-free through-via clearance check across all traversed copper layers."""
        if not self.hole_ok(vx, vy, via_drill):
            return False
        r_blk = 0.5 * via_dia + clr_mm
        cx, cy = self._to_ij(vx, vy)
        rc = int(math.ceil(r_blk / self.g))
        nx, ny = self.nx, self.ny
        if cx - rc < 0 or cy - rc < 0 or cx + rc >= nx or cy + rc >= ny:
            return False
        offs = self._disc_offsets(r_blk)
        chk_layers = layer_indices if layer_indices is not None else range(self.nl)
        occ_flat = self.occ_flat
        for li in chk_layers:
            flat = occ_flat[li]
            for dx, dy in offs:
                c = flat[(cy + dy) * nx + (cx + dx)]
                if c != 0 and c != net_code:
                    return False
        return True

    def in_small_pad(self, x: float, y: float) -> bool:
        return any(a <= x <= c and b <= y <= d for a, b, c, d in self.small_pads)

    def _endpoint_pad_box(self, x: float, y: float, net_code: int, default_half: float) -> Tuple[int, int, int, int]:
        """Grid bounding box `[ix1, iy1, ix2, iy2]` of the exact owning pad at `(x, y)` (+1 cell margin)."""
        best: Optional[PadObstacle] = None
        best_d2 = 1e18
        for p in self.pads_by_net.get(net_code, ()):
            d2 = (p.x - x) ** 2 + (p.y - y) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best = p
        if best is not None and best_d2 <= (max(best.size_x, best.size_y, best.drill, 0.5) + 0.35) ** 2:
            rx, ry = _rotated_half_extents(best.size_x, best.size_y, best.angle)
            rx = max(rx, 0.5 * best.drill) + self.g
            ry = max(ry, 0.5 * best.drill) + self.g
            return (
                max(1, int(math.floor((best.x - rx) / self.g))),
                max(1, int(math.floor((best.y - ry) / self.g))),
                min(self.nx - 2, int(math.ceil((best.x + rx) / self.g))),
                min(self.ny - 2, int(math.ceil((best.y + ry) / self.g))),
            )
        ix, iy = self._to_ij(x, y)
        pad_c = max(1, int(math.ceil(default_half / self.g)))
        return (max(1, ix - pad_c), max(1, iy - pad_c), min(self.nx - 2, ix + pad_c), min(self.ny - 2, iy + pad_c))

    def _cell_free(
        self,
        occ_list: List[List[int]],
        ix: int,
        iy: int,
        li: int,
        net_code: int,
        rad_cells: int,
        pad_exit_r2: float,
        sx: int,
        sy: int,
        tx: int,
        ty: int,
        *,
        s_box: Optional[Tuple[int, int, int, int]] = None,
        t_box: Optional[Tuple[int, int, int, int]] = None,
    ) -> bool:
        nx, ny = self.nx, self.ny
        if ix < 1 or iy < 1 or ix >= nx - 1 or iy >= ny - 1:
            return False
        layer_arr = occ_list[li]
        c0 = layer_arr[iy * nx + ix]
        if c0 != 0 and c0 != net_code:
            return False

        # Relax full `rad_cells` check ONLY inside the exact owning source/target pad box (never a blind 1.6 mm zone!)
        if s_box is not None and t_box is not None:
            in_pad_exit = (s_box[0] <= ix <= s_box[2] and s_box[1] <= iy <= s_box[3]) or (t_box[0] <= ix <= t_box[2] and t_box[1] <= iy <= t_box[3])
        else:
            in_pad_exit = ((ix - sx) ** 2 + (iy - sy) ** 2 <= pad_exit_r2) or ((ix - tx) ** 2 + (iy - ty) ** 2 <= pad_exit_r2)

        if in_pad_exit:
            # Even inside pad exit, enforce immediate neighbor clearance if rad_cells >= 2 unless cell is own-net copper
            if c0 == net_code:
                return True
            eff_r = min(1, rad_cells)
        else:
            eff_r = rad_cells

        if ix - eff_r < 1 or iy - eff_r < 1 or ix + eff_r >= nx - 1 or iy + eff_r >= ny - 1:
            return False
        for dy in range(-eff_r, eff_r + 1):
            row = (iy + dy) * nx
            for dx in range(-eff_r, eff_r + 1):
                c = layer_arr[row + ix + dx]
                if c != 0 and c != net_code:
                    return False
        return True

    def add_congestion(self, layer_idx: int, x1: float, y1: float, x2: float, y2: float, weight: float = 4.0) -> None:
        """Record negotiated congestion along a segment so subsequent rip-up-and-reroute passes spread out."""
        if not (0 <= layer_idx < self.nl):
            return
        dist = math.hypot(x2 - x1, y2 - y1)
        steps = max(1, int(math.ceil(dist / max(self.g, 0.1))))
        nx = self.nx
        cflat = self.cong_flat[layer_idx]
        for s in range(steps + 1):
            t = s / steps
            ix, iy = self._to_ij(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
            idx = iy * nx + ix
            cflat[idx] += weight
            self.cong[layer_idx, iy, ix] = cflat[idx]

    def add_track_and_mark(self, net_name: str, net_code: int, layer_idx: int, x1: float, y1: float, x2: float, y2: float, width_mm: float) -> None:
        if math.hypot(x2 - x1, y2 - y1) < 1e-4:
            return
        lname = self.routable_layers[layer_idx]
        self.tracks.append(TrackSeg(lname, net_name, x1, y1, x2, y2, width_mm))
        self.mark_track(layer_idx, x1, y1, x2, y2, 0.5 * width_mm + 0.01, net_code)
        self.net_nodes.setdefault(net_code, []).extend([(x1, y1, layer_idx), (x2, y2, layer_idx)])

    def add_via_and_mark(self, net_name: str, net_code: int, x: float, y: float, dia_mm: float, drill_mm: float) -> None:
        self.vias.append(ViaItem(net_name, x, y, dia_mm, drill_mm, (self.routable_layers[0], self.routable_layers[-1])))
        self.mark_via(x, y, 0.5 * dia_mm + 0.02, net_code, drill_mm)
        for li in range(self.nl):
            self.net_nodes.setdefault(net_code, []).append((x, y, li))

    def route_two_points(
        self,
        net_name: str,
        net_code: int,
        p1: Tuple[float, float, int],
        p2: Tuple[float, float, int],
        width_mm: float,
        clr_mm: float,
        via_dia: float = 0.55,
        via_drill: float = 0.25,
        *,
        allowed_layers: Optional[Sequence[int]] = None,
        y_min_mm: float = 0.0,
        y_max_mm: Optional[float] = None,
        max_expansions: int = 100000,
        vias_in_pads: Optional[bool] = None,
    ) -> bool:
        """Octilinear 8-direction weighted A* across allowed copper layers. Vias go inside small pads only when nothing else works."""
        if vias_in_pads is None:
            kw = dict(allowed_layers=allowed_layers, y_min_mm=y_min_mm, y_max_mm=y_max_mm, max_expansions=max_expansions)
            return self.route_two_points(net_name, net_code, p1, p2, width_mm, clr_mm, via_dia, via_drill, vias_in_pads=False, **kw) or (
                bool(self.small_pads) and self.route_two_points(net_name, net_code, p1, p2, width_mm, clr_mm, via_dia, via_drill, vias_in_pads=True, **kw)
            )
        allow = tuple(allowed_layers) if allowed_layers is not None else tuple(range(self.nl))
        sx, sy = self._to_ij(p1[0], p1[1])
        tx, ty = self._to_ij(p2[0], p2[1])
        sl = p1[2] if p1[2] in allow else allow[0]
        tl = p2[2] if p2[2] in allow else allow[0]

        if (sx, sy, sl) == (tx, ty, tl):
            self.add_track_and_mark(net_name, net_code, sl, p1[0], p1[1], p2[0], p2[1], width_mm)
            return True

        rad_cells = max(1, int(math.ceil((0.5 * width_mm + clr_mm) / self.g - 0.15)))
        # Scale pad exit tightly to exact owning pad bounds (fixes KICAD-11 1.6mm fine-pitch shorts!)
        default_exit_mm = min(0.55, 0.5 * width_mm + clr_mm + 0.12)
        s_box = self._endpoint_pad_box(p1[0], p1[1], net_code, default_exit_mm)
        t_box = self._endpoint_pad_box(p2[0], p2[1], net_code, default_exit_mm)
        pad_exit_r2 = (default_exit_mm / self.g) ** 2
        ymin_cell = max(1, int(math.floor(y_min_mm / self.g)))
        ymax_cell = self.ny - 2 if y_max_mm is None else min(self.ny - 2, int(math.ceil(y_max_mm / self.g)))

        occ_list = self.occ_flat
        cong_list = self.cong_flat
        hole_blk_list = self.hole_blk_flat
        via_ko_list = self.via_keepout_flat
        nx = self.nx

        def _free(ix: int, iy: int, li: int) -> bool:
            if iy < ymin_cell or iy > ymax_cell:
                return False
            return self._cell_free(occ_list, ix, iy, li, net_code, rad_cells, pad_exit_r2, sx, sy, tx, ty, s_box=s_box, t_box=t_box)

        nbrs = (
            (1, 0, 10), (-1, 0, 10), (0, 1, 10), (0, -1, 10),
            (1, 1, 14), (1, -1, 14), (-1, 1, 14), (-1, -1, 14),
        )

        start = (sx, sy, sl)
        goal = (tx, ty, tl)
        dx0, dy0 = abs(tx - sx), abs(ty - sy)
        h0 = (min(dx0, dy0) * 14 + abs(dx0 - dy0) * 10)
        pq: List[Tuple[int, int, Tuple[int, int, int]]] = [(int(h0 * 1.4), 0, start)]
        came: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}
        gscore: Dict[Tuple[int, int, int], int] = {start: 0}

        found = False
        expansions = 0
        via_stride = 2 if self.g <= 0.25 else 1
        via_clr = max(clr_mm, 0.16)
        via_rad = max(1, int(math.ceil((0.5 * via_dia + via_clr) / self.g - 0.1)))
        via_checked_ok: Dict[Tuple[int, int], bool] = {}

        while pq:
            _, cost, cur = heapq.heappop(pq)
            if cur == goal:
                found = True
                break
            expansions += 1
            if expansions > max_expansions:
                break
            if cost > gscore.get(cur, 10**9):
                continue
            cx, cy, cl = cur
            c_layer = cong_list[cl]

            for dx, dy, step_base in nbrs:
                nx_i, ny_i = cx + dx, cy + dy
                nxt = (nx_i, ny_i, cl)
                if nxt != goal:
                    if not _free(nx_i, ny_i, cl):
                        continue
                    if dx != 0 and dy != 0:
                        if not _free(cx + dx, cy, cl) or not _free(cx, cy + dy, cl):
                            continue
                bias = 1 if ((cl % 2 == 0 and dy != 0 and dx == 0) or (cl % 2 == 1 and dx != 0 and dy == 0)) else 0
                cpen = int(c_layer[ny_i * nx + nx_i])
                nc = cost + step_base + bias + cpen
                if nc < gscore.get(nxt, 10**9):
                    gscore[nxt] = nc
                    came[nxt] = cur
                    adx, ady = abs(tx - nx_i), abs(ty - ny_i)
                    h = int((min(adx, ady) * 14 + abs(adx - ady) * 10 + (18 if cl != tl else 0)) * 1.45)
                    heapq.heappush(pq, (nc + h, nc, nxt))

            # Layer transition through-via: MUST check ALL copper layers (`layer_indices=None`), fixing KICAD-12!
            if len(allow) > 1 and (cx % via_stride == 0) and (cy % via_stride == 0):
                flat_idx = cy * nx + cx
                if hole_blk_list[flat_idx] == 0 and via_ko_list[flat_idx] == 0 and (cx, cy) != (sx, sy) and (cx, cy) != (tx, ty):
                    key_xy = (cx, cy)
                    ok_via = via_checked_ok.get(key_xy)
                    if ok_via is None:
                        vx_mm, vy_mm = cx * self.g, cy * self.g
                        if not vias_in_pads and self.in_small_pad(vx_mm, vy_mm):
                            ok_via = False
                        else:
                            ok_via = self.via_ok(vx_mm, vy_mm, via_dia, via_drill, net_code, via_clr, layer_indices=None)
                        via_checked_ok[key_xy] = ok_via
                    if ok_via:
                        for ol in allow:
                            if ol == cl:
                                continue
                            nxt = (cx, cy, ol)
                            if not self._cell_free(occ_list, cx, cy, ol, net_code, via_rad, 0.0, sx, sy, tx, ty):
                                continue
                            nc = cost + 35
                            if nc < gscore.get(nxt, 10**9):
                                gscore[nxt] = nc
                                came[nxt] = cur
                                adx, ady = abs(tx - cx), abs(ty - cy)
                                h = int((min(adx, ady) * 14 + abs(adx - ady) * 10 + (18 if ol != tl else 0)) * 1.45)
                                heapq.heappush(pq, (nc + h, nc, nxt))

        if not found:
            return False

        path = [goal]
        cur = goal
        while cur in came:
            cur = came[cur]
            path.append(cur)
        path.reverse()

        coords: List[Tuple[float, float, int]] = [(p1[0], p1[1], sl)]
        for x, y, L in path[1:-1]:
            coords.append((x * self.g, y * self.g, L))
        coords.append((p2[0], p2[1], tl))

        # Merge collinear segments on same layer
        merged: List[Tuple[float, float, int]] = [coords[0]]
        for c in coords[1:]:
            if len(merged) >= 2 and merged[-1][2] == c[2] and merged[-2][2] == c[2]:
                x0, y0, _ = merged[-2]
                x1, y1, _ = merged[-1]
                x2, y2, _ = c
                if abs((x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)) < 1e-4:
                    merged[-1] = c
                    continue
            merged.append(c)

        # Validate ALL required vias BEFORE emitting anything so we NEVER silently drop a via (KICAD-12)!
        planned_vias: List[Tuple[float, float]] = []
        for i in range(len(merged) - 1):
            a, b = merged[i], merged[i + 1]
            if a[2] != b[2]:
                if not self.via_ok(a[0], a[1], via_dia, via_drill, net_code, clr_mm * 0.8, layer_indices=None):
                    return False
                planned_vias.append((a[0], a[1]))

        # Emit segments and verified vias atomically
        for i in range(len(merged) - 1):
            a, b = merged[i], merged[i + 1]
            if a[2] != b[2]:
                self.add_via_and_mark(net_name, net_code, a[0], a[1], via_dia, via_drill)
            else:
                self.add_track_and_mark(net_name, net_code, a[2], a[0], a[1], b[0], b[1], width_mm)
                self.add_congestion(a[2], a[0], a[1], b[0], b[1], weight=2.0)
        return True

    def add_explicit_polyline(
        self,
        net_name: str,
        net_code: int,
        layer: str,
        pts: Sequence[Tuple[float, float]],
        width_mm: float,
    ) -> float:
        li = self.layer_to_idx[layer]
        total = 0.0
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            self.add_track_and_mark(net_name, net_code, li, x1, y1, x2, y2, width_mm)
            total += math.hypot(x2 - x1, y2 - y1)
        return total

    def _polyline_clear(
        self,
        layer_idx: int,
        pts: Sequence[Tuple[float, float]],
        net_code: int,
        width_mm: float,
        clr_mm: float,
        *,
        endpoints: Sequence[Tuple[float, float]] = (),
    ) -> bool:
        """Check whether a polyline is clear of foreign copper, keepouts, and board edges on `occ_flat`."""
        if not (0 <= layer_idx < self.nl):
            return False
        flat = self.occ_flat[layer_idx]
        nx, ny = self.nx, self.ny
        rad_cells = max(1, int(math.ceil((0.5 * width_mm + clr_mm) / self.g - 0.15)))
        exit_r2 = max(0.35, min(0.60, 0.5 * width_mm + clr_mm + 0.15)) ** 2
        step = max(self.g * 0.45, 0.08)
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            seg_l = math.hypot(x2 - x1, y2 - y1)
            steps = max(2, int(math.ceil(seg_l / step)))
            for k in range(steps + 1):
                u = k / steps
                px = x1 + (x2 - x1) * u
                py = y1 + (y2 - y1) * u
                ix, iy = self._to_ij(px, py)
                if ix < 1 or iy < 1 or ix >= nx - 1 or iy >= ny - 1:
                    return False
                near_ep = any((px - ex) ** 2 + (py - ey) ** 2 <= exit_r2 for ex, ey in endpoints)
                if near_ep:
                    c = flat[iy * nx + ix]
                    if c != 0 and c != net_code:
                        return False
                else:
                    if ix - rad_cells < 1 or iy - rad_cells < 1 or ix + rad_cells >= nx - 1 or iy + rad_cells >= ny - 1:
                        return False
                    for dy in range(-rad_cells, rad_cells + 1):
                        row = (iy + dy) * nx
                        for dx in range(-rad_cells, rad_cells + 1):
                            c = flat[row + ix + dx]
                            if c != 0 and c != net_code:
                                return False
        return True

    def add_differential_pair(
        self,
        net_p: str,
        net_code_p: int,
        net_n: str,
        net_code_n: int,
        layer: str,
        centerline_pts: Sequence[Tuple[float, float]],
        p_pad: Tuple[float, float],
        n_pad: Tuple[float, float],
        p_end: Tuple[float, float],
        n_end: Tuple[float, float],
        *,
        width_mm: float = 0.20,
        gap_mm: float = 0.18,
        match_skew: bool = True,
        gnd_net: Optional[str] = None,
        gnd_code: int = 0,
        faraday_fence_offset_mm: float = 0.0,
        faraday_fence_pitch_mm: float = 3.0,
    ) -> Dict[str, float]:
        """Route a coupled differential pair along `centerline_pts` with concentric 45-deg miters + multi-meander skew & guarded Faraday fence."""
        if len(centerline_pts) < 2:
            raise ValueError("Differential pair needs at least 2 centerline points")
        li = self.layer_to_idx[layer]
        clr_chk = max(0.12, min(gap_mm, 0.18))
        pitch = width_mm + gap_mm
        half_off = 0.5 * pitch

        def _offset_poly(pts: Sequence[Tuple[float, float]], offset: float) -> List[Tuple[float, float]]:
            out: List[Tuple[float, float]] = []
            m = len(pts)
            for idx in range(m):
                if idx == 0:
                    dx, dy = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
                    ln = max(math.hypot(dx, dy), 1e-9)
                    nx_, ny_ = -dy / ln, dx / ln
                    out.append((pts[0][0] + nx_ * offset, pts[0][1] + ny_ * offset))
                elif idx == m - 1:
                    dx, dy = pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]
                    ln = max(math.hypot(dx, dy), 1e-9)
                    nx_, ny_ = -dy / ln, dx / ln
                    out.append((pts[-1][0] + nx_ * offset, pts[-1][1] + ny_ * offset))
                else:
                    dx1, dy1 = pts[idx][0] - pts[idx - 1][0], pts[idx][1] - pts[idx - 1][1]
                    dx2, dy2 = pts[idx + 1][0] - pts[idx][0], pts[idx + 1][1] - pts[idx][1]
                    l1 = max(math.hypot(dx1, dy1), 1e-9)
                    l2 = max(math.hypot(dx2, dy2), 1e-9)
                    n1x, n1y = -dy1 / l1, dx1 / l1
                    n2x, n2y = -dy2 / l2, dx2 / l2
                    mx, my = n1x + n2x, n1y + n2y
                    ml = max(math.hypot(mx, my), 1e-9)
                    mx, my = mx / ml, my / ml
                    denom = max(mx * n1x + my * n1y, 0.4)
                    scale = offset / denom
                    out.append((pts[idx][0] + mx * scale, pts[idx][1] + my * scale))
            return out

        left_poly = _offset_poly(centerline_pts, +half_off)
        right_poly = _offset_poly(centerline_pts, -half_off)

        # Evaluate BOTH start and end pad assignments to minimize total distance and avoid crossing!
        same_cross = int(_segments_intersect(p_pad, left_poly[0], n_pad, right_poly[0])) + int(_segments_intersect(left_poly[-1], p_end, right_poly[-1], n_end))
        swap_cross = int(_segments_intersect(p_pad, right_poly[0], n_pad, left_poly[0])) + int(_segments_intersect(right_poly[-1], p_end, left_poly[-1], n_end))
        d_same = (
            math.hypot(left_poly[0][0] - p_pad[0], left_poly[0][1] - p_pad[1])
            + math.hypot(right_poly[0][0] - n_pad[0], right_poly[0][1] - n_pad[1])
            + math.hypot(left_poly[-1][0] - p_end[0], left_poly[-1][1] - p_end[1])
            + math.hypot(right_poly[-1][0] - n_end[0], right_poly[-1][1] - n_end[1])
        )
        d_swap = (
            math.hypot(right_poly[0][0] - p_pad[0], right_poly[0][1] - p_pad[1])
            + math.hypot(left_poly[0][0] - n_pad[0], left_poly[0][1] - n_pad[1])
            + math.hypot(right_poly[-1][0] - p_end[0], right_poly[-1][1] - p_end[1])
            + math.hypot(left_poly[-1][0] - n_end[0], left_poly[-1][1] - n_end[1])
        )
        if (swap_cross, d_swap) < (same_cross, d_same):
            p_track, n_track = right_poly, left_poly
        else:
            p_track, n_track = left_poly, right_poly

        # Check for unresolvable end-pad crossing (same-layer swap requires via crossover)
        if _segments_intersect(p_pad, p_track[0], n_pad, n_track[0]) or _segments_intersect(p_track[-1], p_end, n_track[-1], n_end):
            raise ValueError(f"Differential pair {net_p}/{net_n} launch or landing pads cross on {layer}; swap pin polarity or add a crossover via")

        p_full = [p_pad, *p_track, p_end]
        n_full = [n_pad, *n_track, n_end]

        def _poly_len(pts: Sequence[Tuple[float, float]]) -> float:
            return sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1))

        lp = _poly_len(p_full)
        ln = _poly_len(n_full)

        # Multi-meander trombone skew matching on the shorter leg if skew > 0.08 mm
        if match_skew and abs(lp - ln) > 0.08:
            diff = abs(lp - ln)
            shorter = p_full if lp < ln else n_full
            longer = n_full if lp < ln else p_full
            shorter_code = net_code_p if lp < ln else net_code_n
            best_i = 1
            best_seg_l = 0.0
            for idx in range(1, len(shorter) - 2):
                sl = math.hypot(shorter[idx + 1][0] - shorter[idx][0], shorter[idx + 1][1] - shorter[idx][1])
                if sl > best_seg_l:
                    best_seg_l = sl
                    best_i = idx
            if best_seg_l > 2.5:
                ax, ay = shorter[best_i]
                bx, by = shorter[best_i + 1]
                ux, uy = (bx - ax) / best_seg_l, (by - ay) / best_seg_l
                nx_, ny_ = -uy, ux
                mx, my = 0.5 * (ax + bx), 0.5 * (ay + by)
                lcx = sum(q[0] for q in longer) / len(longer)
                lcy = sum(q[1] for q in longer) / len(longer)
                if (mx + nx_ - lcx) ** 2 + (my + ny_ - lcy) ** 2 < (mx - nx_ - lcx) ** 2 + (my - ny_ - lcy) ** 2:
                    nx_, ny_ = -nx_, -ny_
                # Support 1..4 sequential 45-deg trapezoidal meanders so >1.5 mm skew is matched cleanly
                max_amp = 1.60
                n_bumps = max(1, min(4, int(math.ceil(diff / (0.8284 * max_amp)))))
                amp_base = min(max((diff / n_bumps) / 0.8284, 0.10), max_amp)
                for nb in range(n_bumps, 0, -1):
                    amp_try = min(max((diff / nb) / 0.8284, 0.10), max_amp)
                    slot = (best_seg_l - 0.8) / nb
                    flat = max(0.5, min(slot * 0.30, 1.8))
                    inserted = False
                    for scale in (1.0, 0.65):
                        amp = amp_try * scale
                        if amp < 0.10 or (flat + 2.0 * amp + 0.35) > slot:
                            continue
                        bumps: List[Tuple[float, float]] = []
                        for k in range(nb):
                            s_mid = 0.4 + (k + 0.5) * slot
                            t0 = s_mid - 0.5 * flat - amp
                            t1 = s_mid - 0.5 * flat
                            t2 = s_mid + 0.5 * flat
                            t3 = s_mid + 0.5 * flat + amp
                            bumps.extend([
                                (ax + ux * t0, ay + uy * t0),
                                (ax + ux * t1 + nx_ * amp, ay + uy * t1 + ny_ * amp),
                                (ax + ux * t2 + nx_ * amp, ay + uy * t2 + ny_ * amp),
                                (ax + ux * t3, ay + uy * t3),
                            ])
                        cand_seg = [shorter[best_i], *bumps, shorter[best_i + 1]]
                        if self._polyline_clear(li, cand_seg, shorter_code, width_mm, clr_chk):
                            shorter[best_i + 1 : best_i + 1] = bumps
                            inserted = True
                            break
                    if inserted:
                        break

        if not self._polyline_clear(li, p_full, net_code_p, width_mm, clr_chk, endpoints=(p_pad, p_end)):
            raise ValueError(f"Differential pair leg {net_p} on {layer} collides with obstacle/foreign net on occ grid")
        if not self._polyline_clear(li, n_full, net_code_n, width_mm, clr_chk, endpoints=(n_pad, n_end)):
            raise ValueError(f"Differential pair leg {net_n} on {layer} collides with obstacle/foreign net on occ grid")

        len_p = self.add_explicit_polyline(net_p, net_code_p, layer, p_full, width_mm)
        len_n = self.add_explicit_polyline(net_n, net_code_n, layer, n_full, width_mm)

        # Optional Faraday GND stitching fence along both sides (tracks guarded by `_polyline_clear`!)
        if faraday_fence_offset_mm > 0.0 and gnd_net and gnd_code > 0:
            fence_off = half_off + 0.5 * width_mm + faraday_fence_offset_mm
            for side_sgn in (-1.0, +1.0):
                fpoly = _offset_poly(centerline_pts, side_sgn * fence_off)
                prev_via: Optional[Tuple[float, float]] = None
                for i in range(len(fpoly) - 1):
                    x1, y1 = fpoly[i]
                    x2, y2 = fpoly[i + 1]
                    seg_l = math.hypot(x2 - x1, y2 - y1)
                    n_v = max(1, int(seg_l // faraday_fence_pitch_mm))
                    for k in range(n_v + 1):
                        t = k / max(n_v, 1)
                        vx, vy = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                        if self.via_ok(vx, vy, 0.55, 0.25, gnd_code, 0.22):
                            self.add_via_and_mark(gnd_net, gnd_code, vx, vy, 0.55, 0.25)
                            if (
                                prev_via is not None
                                and math.hypot(vx - prev_via[0], vy - prev_via[1]) <= faraday_fence_pitch_mm * 1.4
                                and self._polyline_clear(li, [prev_via, (vx, vy)], gnd_code, 0.25, 0.18, endpoints=(prev_via, (vx, vy)))
                            ):
                                self.add_track_and_mark(gnd_net, gnd_code, li, prev_via[0], prev_via[1], vx, vy, 0.25)
                            prev_via = (vx, vy)
                        else:
                            prev_via = None

        return {
            "length_p_mm": round(len_p, 3),
            "length_n_mm": round(len_n, 3),
            "skew_mm": round(abs(len_p - len_n), 4),
        }

    def add_via_stitch_grid(
        self,
        net_name: str,
        net_code: int,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        *,
        pitch_mm: float = 3.0,
        via_dia: float = 0.55,
        via_drill: float = 0.25,
        clearance_mm: float = 0.28,
        mask_fn=None,
    ) -> int:
        added = 0
        nx_v = int((x1 - x0) / pitch_mm) + 1
        ny_v = int((y1 - y0) / pitch_mm) + 1
        for i in range(nx_v):
            vx = x0 + i * pitch_mm
            for j in range(ny_v):
                vy = y0 + j * pitch_mm
                if mask_fn is not None and not mask_fn(vx, vy):
                    continue
                if self.via_ok(vx, vy, via_dia, via_drill, net_code, clearance_mm):
                    self.add_via_and_mark(net_name, net_code, vx, vy, via_dia, via_drill)
                    added += 1
        return added

    def add_power_via_cluster(
        self,
        net_name: str,
        net_code: int,
        cx: float,
        cy: float,
        n_target: int,
        *,
        pitch_mm: float = 0.85,
        via_dia: float = 0.60,
        via_drill: float = 0.30,
        clearance_mm: float = 0.20,
    ) -> int:
        """Place up to `n_target` current-sharing vias near `(cx, cy)`."""
        placed = 0
        cand: List[Tuple[float, float]] = [(0.0, 0.0)]
        for r in (1, 2, 3):
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if dx == 0 and dy == 0:
                        continue
                    cand.append((dx * pitch_mm, dy * pitch_mm))
        cand.sort(key=lambda d: d[0] * d[0] + d[1] * d[1])
        for dx, dy in cand:
            if placed >= n_target:
                break
            vx, vy = cx + dx, cy + dy
            if self.via_ok(vx, vy, via_dia, via_drill, net_code, clearance_mm):
                self.add_via_and_mark(net_name, net_code, vx, vy, via_dia, via_drill)
                placed += 1
        return placed

    def _silk_spot_clear(self, cx: float, cy: float, w_est: float, h_est: float, layer: str) -> bool:
        x1, y1 = cx - 0.5 * w_est - 0.26, cy - 0.5 * h_est - 0.26
        x2, y2 = cx + 0.5 * w_est + 0.26, cy + 0.5 * h_est + 0.26
        if x1 < 0.7 or y1 < 0.7 or x2 > self.board_w - 0.7 or y2 > self.board_h - 0.7:
            return False
        if self.board_polygon is not None:
            for px, py in ((x1, y1), (x2, y1), (x2, y2), (x1, y2), (cx, cy)):
                if not point_in_poly_with_margin(px, py, self.board_polygon, -0.5):
                    return False
        block_boxes = self.silk_block_boxes_b if layer == "B.SilkS" else self.silk_block_boxes_f
        for bx1, by1, bx2, by2 in block_boxes:
            if min(x2, bx2) > max(x1, bx1) and min(y2, by2) > max(y1, by1):
                return False
        for st in self.silk_texts:
            if st.layer != layer:
                continue
            sw = max(1.4, len(st.text) * st.size_mm * 0.95)
            sh = st.size_mm * 1.35
            if abs(st.rot_deg % 180.0 - 90.0) < 45.0:
                sw, sh = sh, sw
            sx1, sy1, sx2, sy2 = st.x - 0.5 * sw - 0.22, st.y - 0.5 * sh - 0.22, st.x + 0.5 * sw + 0.22, st.y + 0.5 * sh + 0.22
            if min(x2, sx2) > max(x1, sx1) and min(y2, sy2) > max(y1, sy1):
                return False
        return True

    def reserve_clean_silk_spot(
        self,
        text: str,
        target_x: float,
        target_y: float,
        *,
        layer: str = "F.SilkS",
        size_mm: float = 0.75,
        rot_deg: float = 0.0,
        search_radii: Sequence[float] = (1.6, 2.4, 3.2, 4.2, 5.4, 6.8, 8.4, 10.0),
    ) -> Optional[Tuple[float, float]]:
        """Find & reserve a verified pad/hole/via/silk-clear spot for RefDes placement without emitting `gr_text`."""
        w_est = max(1.4, len(text) * size_mm * 0.95)
        h_est = size_mm * 1.35
        if abs(rot_deg % 180.0 - 90.0) < 45.0:
            w_est, h_est = h_est, w_est
        block_boxes = self.silk_block_boxes_b if layer == "B.SilkS" else self.silk_block_boxes_f
        angles = [k * 22.5 for k in range(16)]
        for r in search_radii:
            pts = [(target_x, target_y)] if r == 0.0 else [
                (target_x + r * math.cos(math.radians(a)), target_y + r * math.sin(math.radians(a)))
                for a in angles
            ]
            for cx, cy in pts:
                if self._silk_spot_clear(cx, cy, w_est, h_est, layer):
                    block_boxes.append((cx - 0.5 * w_est, cy - 0.5 * h_est, cx + 0.5 * w_est, cy + 0.5 * h_est))
                    return (cx, cy)
        return None

    def place_silk_text_clean(
        self,
        text: str,
        target_x: float,
        target_y: float,
        *,
        layer: str = "F.SilkS",
        size_mm: float = 0.85,
        thick_mm: float = 0.14,
        rot_deg: float = 0.0,
        search_radii: Sequence[float] = (0.0, 1.2, 2.2, 3.4, 4.8, 6.4),
    ) -> bool:
        """Place silkscreen text only in verified pad/hole/silk-clear location (avoids DRC silk warnings)."""
        w_est = max(1.4, len(text) * size_mm * 0.95)
        h_est = size_mm * 1.35
        if abs(rot_deg % 180.0 - 90.0) < 45.0:
            w_est, h_est = h_est, w_est
        angles = [k * 22.5 for k in range(16)]
        for r in search_radii:
            pts = [(target_x, target_y)] if r == 0.0 else [
                (target_x + r * math.cos(math.radians(a)), target_y + r * math.sin(math.radians(a)))
                for a in angles
            ]
            for cx, cy in pts:
                if self._silk_spot_clear(cx, cy, w_est, h_est, layer):
                    self.silk_texts.append(SilkTextItem(text, cx, cy, layer=layer, size_mm=size_mm, thick_mm=thick_mm, rot_deg=rot_deg))
                    return True
        return False
