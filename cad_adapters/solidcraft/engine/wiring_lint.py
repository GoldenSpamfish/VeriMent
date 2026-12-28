"""Browser-Exact SVG Wiring Geometry, Obstruction & Clickability Linter (`wiring_lint`).

Veriment's automated Gate-1 QA check for Mode-B (Bundled Pin-Mapped All-CAD) and Mode-A
HTML wiring workbenches. Injects a tiny non-destructive DOM measurement probe into a
temporary copy of any self-contained wiring HTML file, renders each sheet in headless
Microsoft Edge or Chrome/Chromium (`--dump-dom`), extracts EXACT browser-rendered
`getBBox()` bounds for every text/note/leader/pill/tag/connector-label/CAD cutout
alongside densely sampled SVG polylines for every trunk, fanout wire, unbundled wire,
and air tube, and flags ALL 10 defect classes:

  1. TRUNK_OVERLAP          — two distinct trunks rubbing/merging on straight or curved Q/C elbows
  2. DOUBLE_CROSSING        — same pair of distinct trunks crossing >= 2 times (always avoidable!)
  3. FANOUT_THROUGH_BOOT    — fanout wire of Bundle A clipping or passing through Bundle B's boot
  4. WIRE_OVERLAP           — unbundled wire collinear/overlapping another wire or non-owner trunk
  5. BOOT_OVERLAP           — two distinct circular or rectangular bundle boots colliding
  6. LABEL_OVERLAP          — ANY two tags, pills, notes, leaders, or pin labels overlapping (exact getBBox)
  7. LABEL_ON_CAD           — floating tag, jump-pill, note, or leader clipping a CAD cutout
  8. LABEL_OBSTRUCTS_TRUNK  — non-owner tag, note, jump-pill, or leader covering a trunk or air tube
  9. LABEL_OBSTRUCTS_WIRE   — non-owner label covering an unbundled wire or fanout wire
 10. UNCLICKABLE_PATH       — visible non-divider <path> missing a clickable .wire-g wrapper

CLI usage:
    python -m cad_adapters.solidcraft.engine.wiring_lint path/to/wiring_allcad.html
    python -m cad_adapters.solidcraft.engine.wiring_lint path/to/wiring.html --sheets #s0,#s1,#s2,#s3,#s4 --json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def find_headless_browser() -> str:
    """Locate Microsoft Edge or Google Chrome/Chromium for headless SVG DOM linting."""
    env_bin = os.environ.get("VERIMENT_BROWSER")
    if env_bin and Path(env_bin).exists():
        return env_bin
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError(
        "No headless Chromium/Edge binary found. Install Edge/Chrome or set VERIMENT_BROWSER."
    )


def _build_probe_js(svg_id: str = "diagram-svg") -> str:
    return f"""
<script>
window.addEventListener("load", () => {{
  setTimeout(() => {{
    const svg = document.getElementById({json.dumps(svg_id)});
    if (!svg) return;
    const bb = (el) => {{
      try {{
        const b = el.getBBox();
        return [b.x, b.y, b.x + b.width, b.y + b.height];
      }} catch (e) {{ return null; }}
    }};
    const getHid = (el) => {{
      const oc = el.getAttribute("onclick") || "";
      const m = oc.match(/(?:sel|selectBundle|selectHarness)\\('([^']+)'/);
      return m ? m[1] : (el.getAttribute("data-id") || "");
    }};

    const data = {{ cad_imgs: [], trunks: [], wires: [], boots: [], labels: [], unclickable: [] }};
    const clickablePaths = new Set();
    const handledLabels = new Set();

    svg.querySelectorAll("image.cad-obj").forEach((im, idx) => {{
      const x = parseFloat(im.getAttribute("x")), y = parseFloat(im.getAttribute("y"));
      const w = parseFloat(im.getAttribute("width")), h = parseFloat(im.getAttribute("height"));
      data.cad_imgs.push({{ idx, bbox: [x, y, x + w, y + h] }});
    }});

    let trunkIdx = 0, wireIdx = 0;
    svg.querySelectorAll("g.wire-g").forEach((g) => {{
      const hid = getHid(g);
      g.querySelectorAll("path").forEach((p) => clickablePaths.add(p));
      const tPaths = Array.from(g.children).filter(
        (el) => el.tagName === "path" && (el.getAttribute("class") || "").includes("trunk-casing")
      );
      if (tPaths.length > 0) {{
        trunkIdx++;
        const trunkDs = new Set();
        tPaths.forEach((tp) => {{
          const d = tp.getAttribute("d") || "";
          trunkDs.add(d);
          data.trunks.push({{ idx: trunkIdx, hid, w: parseFloat(tp.getAttribute("stroke-width") || "7.4"), d }});
        }});
        const seenFan = new Set();
        Array.from(g.children).forEach((el) => {{
          if (el.tagName === "path") {{
            const cls = el.getAttribute("class") || "";
            const d = el.getAttribute("d") || "";
            if (!["hit", "w-hi", "trunk-casing"].some((c) => cls.includes(c)) && d && !trunkDs.has(d) && !seenFan.has(d)) {{
              seenFan.add(d);
              data.wires.push({{ idx: ++wireIdx, hid, parentTrunk: trunkIdx, kind: "fanout", w: parseFloat(el.getAttribute("stroke-width") || "2.0"), d }});
            }}
          }} else if (el.tagName === "circle" && parseFloat(el.getAttribute("r") || "0") >= 3.5) {{
            const cx = parseFloat(el.getAttribute("cx")), cy = parseFloat(el.getAttribute("cy")), r = parseFloat(el.getAttribute("r"));
            data.boots.push({{ idx: trunkIdx, hid, cx, cy, r, bbox: [cx - r, cy - r, cx + r, cy + r] }});
          }} else if (el.tagName === "rect" && parseFloat(el.getAttribute("width") || "0") <= 18 && parseFloat(el.getAttribute("height") || "0") <= 18) {{
            const rx = parseFloat(el.getAttribute("x")), ry = parseFloat(el.getAttribute("y"));
            const rw = parseFloat(el.getAttribute("width")), rh = parseFloat(el.getAttribute("height"));
            data.boots.push({{ idx: trunkIdx, hid, cx: rx + rw/2, cy: ry + rh/2, r: Math.max(rw, rh)/2, bbox: [rx, ry, rx + rw, ry + rh] }});
          }}
        }});
      }} else {{
        const rects = Array.from(g.children).filter((el) => el.tagName === "rect" && parseFloat(el.getAttribute("width") || "0") > 30);
        const texts = Array.from(g.children).filter((el) => el.tagName === "text");
        if (rects.length > 0 && texts.length > 0) {{
          handledLabels.add(g);
          texts.forEach((t) => handledLabels.add(t));
          const b = bb(rects[0]);
          const txt = texts.map((t) => t.textContent.trim()).join(" / ");
          if (b) data.labels.push({{ kind: "tag", hid, text: `${{hid}}:${{txt}}`, bbox: b }});
        }} else {{
          const hit = Array.from(g.children).find((el) => el.tagName === "path" && (el.getAttribute("class") || "").includes("hit"));
          if (hit) {{
            const vis = Array.from(g.children).filter((el) => el.tagName === "path" && !["hit", "w-hi"].some((c) => (el.getAttribute("class") || "").includes(c)));
            const w = vis.reduce((m, v) => Math.max(m, parseFloat(v.getAttribute("stroke-width") || "2.4")), 2.4);
            const isStack = (hid.includes("STACK") || (vis[0] && (vis[0].getAttribute("stroke-dasharray") || "").length > 0 && vis[0].getAttribute("stroke") === "#64748b"));
            const isTube = vis.some((v) => (v.getAttribute("stroke") || "") === "#0284c7");
            data.wires.push({{ idx: ++wireIdx, hid, parentTrunk: 0, kind: isStack ? "stack" : (isTube ? "tube" : "wire"), w, d: hit.getAttribute("d") || "" }});
          }}
        }}
      }}
    }});

    svg.querySelectorAll("g.jump-pill").forEach((g) => {{
      handledLabels.add(g);
      g.querySelectorAll("text").forEach((t) => handledLabels.add(t));
      const r = g.querySelector("rect");
      const b = r ? bb(r) : bb(g);
      if (b) data.labels.push({{ kind: "jump", hid: "", text: g.textContent.trim(), bbox: b }});
    }});

    svg.querySelectorAll('g[pointer-events="none"]').forEach((g) => {{
      if (handledLabels.has(g)) return;
      const cls = g.getAttribute("class") || "";
      if (cls.includes("subsys-box") || cls.includes("cad-sel") || cls.includes("title-block") || cls.includes("hw-symbol")) {{
        handledLabels.add(g);
        g.querySelectorAll("text").forEach((t) => handledLabels.add(t));
        return;
      }}
      handledLabels.add(g);
      const texts = Array.from(g.querySelectorAll("text"));
      texts.forEach((t) => handledLabels.add(t));
      const rects = Array.from(g.children).filter((el) => el.tagName === "rect" && parseFloat(el.getAttribute("width") || "0") > 6);
      const line = Array.from(g.children).find((el) => el.tagName === "line");
      if (cls.includes("conn-tag") && rects.length > 1) {{
        rects.forEach((r, i) => {{
          const b = bb(r);
          const lbl = texts[i] ? texts[i].textContent.trim() : "";
          if (b) data.labels.push({{ kind: "conntag", hid: "", text: lbl, bbox: b }});
        }});
      }} else if (rects.length > 0 && texts.length > 0) {{
        const b = bb(rects[0]);
        const h = b ? (b[3] - b[1]) : 16;
        const kind = (cls.includes("conn-tag") || h <= 15.2) ? "conntag" : "pill";
        if (b) data.labels.push({{ kind, hid: "", text: texts.map((t) => t.textContent.trim()).join(" "), bbox: b }});
      }} else if (line && texts.length > 0) {{
        const b = bb(texts[0]);
        if (b) data.labels.push({{ kind: "leader", hid: "", text: texts[0].textContent.trim(), bbox: b }});
      }} else if (texts.length > 0) {{
        let x1 = 1e9, y1 = 1e9, x2 = -1e9, y2 = -1e9;
        texts.forEach((t) => {{
          const tb = bb(t);
          if (tb && (tb[2] - tb[0]) > 0.5) {{
            x1 = Math.min(x1, tb[0]); y1 = Math.min(y1, tb[1]);
            x2 = Math.max(x2, tb[2]); y2 = Math.max(y2, tb[3]);
          }}
        }});
        if (x2 > x1) data.labels.push({{ kind: "note", hid: "", text: texts.map((t) => t.textContent.trim()).filter(Boolean).join(" / "), bbox: [x1, y1, x2, y2] }});
      }}
    }});

    svg.querySelectorAll("text").forEach((t) => {{
      if (handledLabels.has(t)) return;
      const txt = t.textContent.trim();
      if (!txt) return;
      const b = bb(t);
      if (b && (b[2] - b[0]) > 1) data.labels.push({{ kind: "raw_text", hid: "", text: txt, bbox: b }});
    }});

    svg.querySelectorAll("path").forEach((p) => {{
      if (clickablePaths.has(p)) return;
      if (p.closest("defs, .subsys-box, .cad-sel, .title-block, .hw-symbol")) return;
      const sw = parseFloat(p.getAttribute("stroke-width") || "1");
      const d = p.getAttribute("d") || "";
      if (sw >= 2.0 && d.length > 8) data.unclickable.push({{ sw, d: d.slice(0, 60) }});
    }});

    const out = document.createElement("script");
    out.id = "__vm_lint_json";
    out.type = "application/json";
    out.textContent = JSON.stringify(data);
    document.body.appendChild(out);
  }}, 150);
}});
</script>
"""


def parse_path_segments(d: str) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Sample an SVG M/L/Q/C path into dense straight polyline segments."""
    tokens = re.findall(r"[MLQCmlqc]|[-+]?(?:\d+\.?\d*|\.\d+)", d)
    pts: list[tuple[float, float]] = []
    i = 0
    cmd = ""
    cur = (0.0, 0.0)
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            continue
        if cmd == "M":
            cur = (float(tokens[i]), float(tokens[i + 1]))
            pts.append(cur)
            i += 2
            cmd = "L"
        elif cmd == "L":
            nxt = (float(tokens[i]), float(tokens[i + 1]))
            pts.append(nxt)
            cur = nxt
            i += 2
        elif cmd == "Q":
            cx, cy, ex, ey = map(float, tokens[i : i + 4])
            for k in range(1, 7):
                t = k / 6.0
                pts.append(
                    (
                        (1 - t) ** 2 * cur[0] + 2 * (1 - t) * t * cx + t**2 * ex,
                        (1 - t) ** 2 * cur[1] + 2 * (1 - t) * t * cy + t**2 * ey,
                    )
                )
            cur = (ex, ey)
            i += 4
        elif cmd == "C":
            c1x, c1y, c2x, c2y, ex, ey = map(float, tokens[i : i + 6])
            for k in range(1, 8):
                t = k / 7.0
                mt = 1 - t
                pts.append(
                    (
                        mt**3 * cur[0] + 3 * mt**2 * t * c1x + 3 * mt * t**2 * c2x + t**3 * ex,
                        mt**3 * cur[1] + 3 * mt**2 * t * c1y + 3 * mt * t**2 * c2y + t**3 * ey,
                    )
                )
            cur = (ex, ey)
            i += 6
        else:
            i += 1
    return [(a, b) for a, b in zip(pts, pts[1:]) if math.hypot(b[0] - a[0], b[1] - a[1]) > 0.35]


def point_seg_dist(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    l2 = vx * vx + vy * vy
    if l2 < 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def seg_intersect_pt(a1, a2, b1, b2) -> tuple[float, float] | None:
    x1, y1 = a1
    x2, y2 = a2
    x3, y3 = b1
    x4, y4 = b2
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-6:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
    u = -((x1 - x2) * (y1 - y3) - (y1 - y2) * (x1 - x3)) / denom
    if -1e-4 <= t <= 1.0001 and -1e-4 <= u <= 1.0001:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


def sample_polyline_pts(segs, step: float = 2.0) -> list[tuple[float, float, float, float]]:
    out = []
    for a, b in segs:
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L < 1e-6:
            continue
        ux, uy = dx / L, dy / L
        n = max(1, int(math.ceil(L / step)))
        for k in range(n + 1):
            t = k / n
            out.append((a[0] + t * dx, a[1] + t * dy, ux, uy))
    return out


def rect_overlap(a, b, pad: float = 0.0) -> tuple[float, float] | None:
    ox = min(a[2] + pad, b[2]) - max(a[0] - pad, b[0])
    oy = min(a[3] + pad, b[3]) - max(a[1] - pad, b[1])
    if ox > 0.5 and oy > 0.5:
        return (ox, oy)
    return None


def seg_intersects_rect(a, b, r, margin: float = 0.0) -> bool:
    x1, y1, x2, y2 = r[0] - margin, r[1] - margin, r[2] + margin, r[3] + margin
    if (x1 <= a[0] <= x2 and y1 <= a[1] <= y2) or (x1 <= b[0] <= x2 and y1 <= b[1] <= y2):
        return True
    edges = [((x1, y1), (x2, y1)), ((x2, y1), (x2, y2)), ((x2, y2), (x1, y2)), ((x1, y2), (x1, y1))]
    return any(seg_intersect_pt(a, b, e1, e2) is not None for e1, e2 in edges)


def polyline_hits_rect(segs, r, margin: float = 0.0) -> float:
    """Return approximate length (px) of a polyline penetrating an expanded rectangle."""
    hit_len = 0.0
    x1, y1, x2, y2 = r[0] - margin, r[1] - margin, r[2] + margin, r[3] + margin
    for a, b in segs:
        if seg_intersects_rect(a, b, r, margin):
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            n = max(2, int(math.ceil(L / 2.5)))
            inside = 0
            for k in range(n + 1):
                t = k / n
                px = a[0] + t * (b[0] - a[0])
                py = a[1] + t * (b[1] - a[1])
                if x1 <= px <= x2 and y1 <= py <= y2:
                    inside += 1
            hit_len += L * (inside / (n + 1))
    return hit_len


def cluster_points(pts: list[tuple[float, float]], radius: float = 14.0) -> list[tuple[float, float]]:
    clusters: list[list[tuple[float, float]]] = []
    for p in pts:
        placed = False
        for cl in clusters:
            cx = sum(q[0] for q in cl) / len(cl)
            cy = sum(q[1] for q in cl) / len(cl)
            if math.hypot(p[0] - cx, p[1] - cy) <= radius:
                cl.append(p)
                placed = True
                break
        if not placed:
            clusters.append([p])
    return [(sum(q[0] for q in cl) / len(cl), sum(q[1] for q in cl) / len(cl)) for cl in clusters]


ERROR_KEYS = (
    "trunk_overlaps",
    "double_crossings",
    "fanout_boots",
    "wire_overlaps",
    "boots",
    "label_overlaps",
    "label_cad",
    "label_on_trunk",
    "label_on_wire",
    "unclickable",
)


def audit_sheet_data(data: dict[str, Any], sheet_hash: str) -> dict[str, Any]:
    """Run all 10 geometric, obstruction & clickability checks on probed SVG sheet data."""
    cad_imgs = data.get("cad_imgs", [])
    trunks = []
    for t in data.get("trunks", []):
        segs = parse_path_segments(t["d"])
        trunks.append({**t, "segs": segs, "samples": sample_polyline_pts(segs, 2.0)})
    wires = [{**w, "segs": parse_path_segments(w["d"])} for w in data.get("wires", [])]
    boots = data.get("boots", [])
    labels = data.get("labels", [])

    trunk_overlaps: list[str] = []
    double_crossings: list[str] = []
    crossing_hits: list[str] = []

    for i in range(len(trunks)):
        for j in range(i + 1, len(trunks)):
            t1, t2 = trunks[i], trunks[j]
            min_sep = (t1["w"] + t2["w"]) / 2.0 + 1.5
            raw_xings = []
            for a1, a2 in t1["segs"]:
                for b1, b2 in t2["segs"]:
                    pt = seg_intersect_pt(a1, a2, b1, b2)
                    if pt is not None:
                        raw_xings.append(pt)
            xings = cluster_points(raw_xings, radius=14.0)

            bad_pts = []
            for x, y, ux, uy in t1["samples"]:
                best_d = 1e9
                best_cos = 0.0
                for b1, b2 in t2["segs"]:
                    d = point_seg_dist((x, y), b1, b2)
                    if d < best_d:
                        best_d = d
                        vx, vy = b2[0] - b1[0], b2[1] - b1[1]
                        L = math.hypot(vx, vy)
                        best_cos = abs(ux * vx + uy * vy) / L if L > 1e-6 else 1.0
                if best_d < min_sep:
                    near_clean_xing = False
                    if best_cos < 0.35:
                        for xp, yp in xings:
                            if math.hypot(x - xp, y - yp) <= (min_sep + 2.5):
                                near_clean_xing = True
                                break
                    if not near_clean_xing:
                        bad_pts.append((x, y, best_d))

            if len(bad_pts) >= 3:
                cx = sum(p[0] for p in bad_pts) / len(bad_pts)
                cy = sum(p[1] for p in bad_pts) / len(bad_pts)
                md = min(p[2] for p in bad_pts)
                trunk_overlaps.append(
                    f"TRUNK_OVERLAP {t1['hid']}#{t1['idx']} vs {t2['hid']}#{t2['idx']}: "
                    f"min_d={md:.1f}px (<{min_sep:.1f}) span~{len(bad_pts)*2}px @ ({cx:.0f},{cy:.0f})"
                )
            if len(xings) >= 2:
                pts_s = ", ".join(f"({p[0]:.0f},{p[1]:.0f})" for p in xings)
                double_crossings.append(
                    f"DOUBLE_CROSSING ({len(xings)}x) {t1['hid']}#{t1['idx']} x {t2['hid']}#{t2['idx']} @ {pts_s}"
                )
            elif len(xings) == 1:
                crossing_hits.append(
                    f"CROSS {t1['hid']}#{t1['idx']} x {t2['hid']}#{t2['idx']} @ ({xings[0][0]:.0f},{xings[0][1]:.0f})"
                )

    fanout_boot_hits: list[str] = []
    seen_fb = set()
    for w in wires:
        if w["kind"] != "fanout":
            continue
        for bt in boots:
            if w["parentTrunk"] == bt["idx"]:
                continue
            pair = (w["parentTrunk"], bt["idx"])
            if pair in seen_fb:
                continue
            min_d = min((point_seg_dist((bt["cx"], bt["cy"]), a, b) for a, b in w["segs"]), default=1e9)
            if min_d < bt["r"] + 3.5:
                seen_fb.add(pair)
                fanout_boot_hits.append(
                    f"FANOUT_THROUGH_BOOT {w['hid']}#{w['parentTrunk']} passes {min_d:.1f}px "
                    f"from {bt['hid']}#{bt['idx']} boot @ ({bt['cx']:.0f},{bt['cy']:.0f})"
                )

    wire_overlaps: list[str] = []
    plain_wires = [w for w in wires if w["kind"] in ("wire", "tube")]
    for i in range(len(plain_wires)):
        w1 = plain_wires[i]
        for j in range(i + 1, len(plain_wires)):
            w2 = plain_wires[j]
            if w1["hid"] == w2["hid"]:
                continue
            min_sep = (w1["w"] + w2["w"]) / 2.0 + 1.0
            for a1, a2 in w1["segs"]:
                ah = abs(a1[1] - a2[1]) < 0.6
                av = abs(a1[0] - a2[0]) < 0.6
                for b1, b2 in w2["segs"]:
                    bh = abs(b1[1] - b2[1]) < 0.6
                    bv = abs(b1[0] - b2[0]) < 0.6
                    if ah and bh and abs(a1[1] - b1[1]) < min_sep:
                        ov = min(max(a1[0], a2[0]), max(b1[0], b2[0])) - max(min(a1[0], a2[0]), min(b1[0], b2[0]))
                        if ov > 8.0:
                            wire_overlaps.append(
                                f"WIRE_H_OVERLAP {w1['hid']} vs {w2['hid']} dy={abs(a1[1]-b1[1]):.1f}px ov={ov:.0f}px @ y={a1[1]:.0f}"
                            )
                    elif av and bv and abs(a1[0] - b1[0]) < min_sep:
                        ov = min(max(a1[1], a2[1]), max(b1[1], b2[1])) - max(min(a1[1], a2[1]), min(b1[1], b2[1]))
                        if ov > 8.0:
                            wire_overlaps.append(
                                f"WIRE_V_OVERLAP {w1['hid']} vs {w2['hid']} dx={abs(a1[0]-b1[0]):.1f}px ov={ov:.0f}px @ x={a1[0]:.0f}"
                            )
        for tr in trunks:
            if tr["hid"] == w1["hid"]:
                continue
            min_sep = (w1["w"] + tr["w"]) / 2.0 + 1.5
            for a1, a2 in w1["segs"]:
                ah = abs(a1[1] - a2[1]) < 0.6
                av = abs(a1[0] - a2[0]) < 0.6
                for b1, b2 in tr["segs"]:
                    bh = abs(b1[1] - b2[1]) < 0.6
                    bv = abs(b1[0] - b2[0]) < 0.6
                    if ah and bh and abs(a1[1] - b1[1]) < min_sep:
                        ov = min(max(a1[0], a2[0]), max(b1[0], b2[0])) - max(min(a1[0], a2[0]), min(b1[0], b2[0]))
                        if ov > 10.0:
                            wire_overlaps.append(
                                f"WIRE_ON_TRUNK {w1['hid']} vs {tr['hid']}#{tr['idx']} dy={abs(a1[1]-b1[1]):.1f}px ov={ov:.0f}px @ y={a1[1]:.0f}"
                            )
                    elif av and bv and abs(a1[0] - b1[0]) < min_sep:
                        ov = min(max(a1[1], a2[1]), max(b1[1], b2[1])) - max(min(a1[1], a2[1]), min(b1[1], b2[1]))
                        if ov > 10.0:
                            wire_overlaps.append(
                                f"WIRE_ON_TRUNK {w1['hid']} vs {tr['hid']}#{tr['idx']} dx={abs(a1[0]-b1[0]):.1f}px ov={ov:.0f}px @ x={a1[0]:.0f}"
                            )

    boot_hits: list[str] = []
    for i in range(len(boots)):
        for j in range(i + 1, len(boots)):
            if boots[i]["idx"] == boots[j]["idx"]:
                continue
            ov = rect_overlap(boots[i]["bbox"], boots[j]["bbox"], pad=1.0)
            if ov:
                boot_hits.append(
                    f"BOOT_OVERLAP {boots[i]['hid']}#{boots[i]['idx']} vs {boots[j]['hid']}#{boots[j]['idx']} @ ({boots[i]['cx']:.0f},{boots[i]['cy']:.0f})"
                )

    label_overlaps: list[str] = []
    for i in range(len(labels)):
        for j in range(i + 1, len(labels)):
            ov = rect_overlap(labels[i]["bbox"], labels[j]["bbox"])
            if ov and (ov[0] > 1.5 and ov[1] > 1.5):
                label_overlaps.append(
                    f"LABEL_OVERLAP [{labels[i]['kind']}] '{labels[i]['text'][:40]}' vs "
                    f"[{labels[j]['kind']}] '{labels[j]['text'][:40]}' ({ov[0]:.1f}x{ov[1]:.1f}px)"
                )

    label_cad: list[str] = []
    for lb in labels:
        if lb["kind"] == "conntag":
            continue
        for ci in cad_imgs:
            ov = rect_overlap(lb["bbox"], ci["bbox"])
            if ov and (ov[0] > 2.5 and ov[1] > 2.5):
                label_cad.append(
                    f"LABEL_ON_CAD [{lb['kind']}] '{lb['text'][:42]}' overlaps CAD#{ci['idx']} ({ov[0]:.1f}x{ov[1]:.1f}px)"
                )

    label_on_trunk: list[str] = []
    for lb in labels:
        if lb["kind"] == "conntag":
            continue
        for tr in trunks:
            if lb["kind"] == "tag" and lb["hid"] == tr["hid"]:
                continue
            hit = polyline_hits_rect(tr["segs"], lb["bbox"], margin=tr["w"] * 0.45)
            if hit > 5.0:
                label_on_trunk.append(
                    f"LABEL_OBSTRUCTS_TRUNK [{lb['kind']}] '{lb['text'][:38]}' covers {tr['hid']}#{tr['idx']} ({hit:.0f}px)"
                )

    label_on_wire: list[str] = []
    for lb in labels:
        if lb["kind"] in ("pill", "conntag"):
            continue
        for w in wires:
            if lb["kind"] == "tag" and lb["hid"] == w["hid"]:
                continue
            if w["kind"] == "stack":
                hit = polyline_hits_rect(w["segs"], lb["bbox"], margin=1.5)
                if hit > 5.0:
                    label_on_wire.append(
                        f"LABEL_OBSTRUCTS_STACK [{lb['kind']}] '{lb['text'][:38]}' covers {w['hid']} ({hit:.0f}px)"
                    )
                continue
            hit = polyline_hits_rect(w["segs"], lb["bbox"], margin=1.0)
            if hit > 6.0:
                label_on_wire.append(
                    f"LABEL_OBSTRUCTS_WIRE [{lb['kind']}] '{lb['text'][:38]}' covers {w['kind']}:{w['hid']} ({hit:.0f}px)"
                )

    unclickable = [f"UNCLICKABLE_PATH sw={u['sw']:.1f} d='{u['d']}'" for u in data.get("unclickable", [])]

    return {
        "sheet": sheet_hash,
        "trunks": len(trunks),
        "wires": len(wires),
        "labels": len(labels),
        "trunk_overlaps": trunk_overlaps,
        "double_crossings": double_crossings,
        "fanout_boots": fanout_boot_hits,
        "wire_overlaps": wire_overlaps,
        "boots": boot_hits,
        "label_overlaps": label_overlaps,
        "label_cad": label_cad,
        "label_on_trunk": label_on_trunk,
        "label_on_wire": label_on_wire,
        "unclickable": unclickable,
        "crossings": crossing_hits,
        "error_count": sum(
            len(x)
            for x in (
                trunk_overlaps, double_crossings, fanout_boot_hits, wire_overlaps,
                boot_hits, label_overlaps, label_cad, label_on_trunk, label_on_wire, unclickable,
            )
        ),
    }


def lint_workbench_html(
    html_path: str | Path,
    sheets: list[str] | None = None,
    svg_id: str = "diagram-svg",
    browser_path: str | None = None,
) -> dict[str, Any]:
    """Audit all sheets of a Veriment wiring HTML workbench using headless browser getBBox()."""
    html_p = Path(html_path).resolve()
    if not html_p.exists():
        raise FileNotFoundError(f"Wiring HTML not found: {html_p}")
    browser = browser_path or find_headless_browser()
    sheets = sheets or ["#s0", "#s1", "#s2", "#s3", "#s4"]

    raw = html_p.read_text(encoding="utf-8")
    probe_js = _build_probe_js(svg_id)
    if re.search(r"</body>", raw, flags=re.I):
        probed = re.sub(r"</body>", lambda _: probe_js + "\n</body>", raw, count=1, flags=re.I)
    else:
        probed = raw + "\n" + probe_js

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="veriment_wlint_") as td:
        td_p = Path(td)
        tmp_html = td_p / html_p.name
        tmp_html.write_text(probed, encoding="utf-8")
        prof = td_p / "profile"
        for sh in sheets:
            url = tmp_html.resolve().as_uri() + sh
            cmd = [
                browser, "--headless=new", "--disable-gpu", "--no-first-run",
                f"--user-data-dir={prof}", "--window-size=1920,1080",
                "--virtual-time-budget=2500", "--dump-dom", url,
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
            except subprocess.TimeoutExpired:  # a browser's first start can hang on a busy computer. Once more, with a new profile
                again = [a if not a.startswith("--user-data-dir=") else f"--user-data-dir={prof}_again" for a in cmd]
                res = subprocess.run(again, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            m = re.search(r'<script id="__vm_lint_json" type="application/json">(.*?)</script>', res.stdout, re.S)
            if not m:
                raise RuntimeError(f"Probe JSON not found in dumped DOM for {sh} (browser exit={res.returncode})")
            results.append(audit_sheet_data(json.loads(m.group(1)), sh))

    total_errors = sum(r["error_count"] for r in results)
    return {
        "html": str(html_p),
        "sheets": results,
        "total_errors": total_errors,
        "passed": total_errors == 0,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Veriment browser-exact SVG wiring obstruction & overlap linter")
    ap.add_argument("html", help="Path to self-contained Veriment wiring workbench HTML")
    ap.add_argument("--sheets", default="#s0,#s1,#s2,#s3,#s4", help="Comma-separated sheet URL hashes")
    ap.add_argument("--svg-id", default="diagram-svg", help="ID of the rendered <svg> stage")
    ap.add_argument("--json", action="store_true", help="Emit full machine-readable JSON report")
    args = ap.parse_args(argv)

    sheets = [s.strip() for s in args.sheets.split(",") if s.strip()]
    report = lint_workbench_html(args.html, sheets=sheets, svg_id=args.svg_id)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for r in report["sheets"]:
            print(
                f"=== {r['sheet'].upper()} (trunks={r['trunks']}, wires/fanouts={r['wires']}, labels={r['labels']}) "
                f"| ERRORS={r['error_count']} | single_crossings={len(r['crossings'])} ==="
            )
            for k in ERROR_KEYS:
                for item in r[k]:
                    print(f"  [ERR] {item}")
        print(f"\nTOTAL OBSTRUCTION, OVERLAP & CLICKABILITY ERRORS ACROSS {len(report['sheets'])} SHEETS: {report['total_errors']}")

    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
