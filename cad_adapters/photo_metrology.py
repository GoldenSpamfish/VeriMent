"""Veriment 3D Photo-Metrology Solver (Multi-Plane ChArUco + Magnetic Mini-Tags + Optical CMM Stylus).

Recovers exact 6-DOF camera poses, per-shot focal length, 3D surface planes, Optical CMM stylus
tip coordinates, and multi-view triangulated 3D points from ordinary smartphone photos taken
with the 3D-printed `VeriMent_3D_Photo_Metrology_Kit` (`DICT_4X4_100`).

Capabilities:
  1. `solve_camera_pose(img_path, spec, caliper_scale=1.0)`:
     Detects all visible ChArUco chessboard saddle corners (up to 48 non-coplanar 3D points across
     the 3 orthogonal 120x120 mm panels!) + fallback ArUco tag corners, and solves exact camera
     extrinsics (R, t) + optional focal length refinement via OpenCV `solvePnPRansac` + `SOLVEPNP_ITERATIVE`.
  2. `locate_surface_tags(img_path, spec, pose)`:
     Reports exact world (X, Y, Z) center & surface normal vector of every visible stick-on
     magnetic/putty mini-tag (IDs 40..49) and iGaging OriginCal caliper beam flag (ID 70)!
  3. `locate_stylus_tip(img_path, spec, pose)`:
     Combines all visible faces of the 3-face Optical CMM Stylus (IDs 60, 61, 62 -> up to 12
     non-coplanar 3D corners!) to solve stylus pose and transform the sharp calibrated tip
     (`tip_xyz_mm`) straight into world millimeters!
  4. `triangulate_clicked_point(obs_list)`:
     Linear DLT + nonlinear reprojection-error triangulation of ANY feature seen in >=2 calibrated
     photos (even featureless black plastic corners, holes, or knob shoulders!).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np


def _load_dict(name: str = "DICT_4X4_100"):
    return cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, name))


def _default_camera_matrix(w: int, h: int, f_equiv_35mm: float = 26.0) -> np.ndarray:
    """Initial pinhole camera matrix estimate from 35mm-equivalent smartphone focal length."""
    f_px = max(w, h) * (f_equiv_35mm / 36.0)
    return np.array([[f_px, 0.0, w / 2.0], [0.0, f_px, h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _refine_focal_and_pose(
    obj_pts: np.ndarray,
    img_pts: np.ndarray,
    w: int,
    h: int,
    K_init: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Solve 6-DOF pose and optimize per-photo focal length (cancels smartphone autofocus zoom drift!)."""
    K0 = _default_camera_matrix(w, h) if K_init is None else K_init.astype(np.float64)
    dist = np.zeros((4, 1), dtype=np.float64)

    def _eval_f(f_val: float):
        K = np.array([[f_val, 0.0, K0[0, 2]], [0.0, f_val, K0[1, 2]], [0.0, 0.0, 1.0]], dtype=np.float64)
        ok, rvec, tvec, inliers = cv2.solvePnPRansac(
            obj_pts, img_pts, K, dist,
            reprojectionError=4.0, flags=cv2.SOLVEPNP_EPNP,
        )
        if not ok or inliers is None or len(inliers) < 4:
            ok, rvec, tvec = cv2.solvePnP(obj_pts, img_pts, K, dist, flags=cv2.SOLVEPNP_ITERATIVE)
            if not ok:
                return 1e9, K, None, None
            idx = np.arange(len(obj_pts))
        else:
            idx = inliers.flatten()
            ok, rvec, tvec = cv2.solvePnP(
                obj_pts[idx], img_pts[idx], K, dist,
                rvec=rvec, tvec=tvec, useExtrinsicGuess=True, flags=cv2.SOLVEPNP_ITERATIVE,
            )
        proj, _ = cv2.projectPoints(obj_pts[idx], rvec, tvec, K, dist)
        err = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - img_pts[idx]) ** 2, axis=1))))
        return err, K, rvec, tvec

    # Coarse-to-fine 1D search over focal length if non-coplanar 3D points span multiple planes!
    span_z = float(obj_pts[:, 2].max() - obj_pts[:, 2].min())
    span_y = float(obj_pts[:, 1].max() - obj_pts[:, 1].min())
    span_x = float(obj_pts[:, 0].max() - obj_pts[:, 0].min())
    is_3d = (min(span_x, span_y, span_z) > 10.0) and (len(obj_pts) >= 12)

    if not is_3d or K_init is not None:
        rms, K, rvec, tvec = _eval_f(float(K0[0, 0]))
        return K, rvec, tvec, rms

    f_base = float(K0[0, 0])
    best = (1e9, K0, None, None)
    for mult in np.linspace(0.65, 1.65, 21):
        cand = _eval_f(f_base * float(mult))
        if cand[0] < best[0]:
            best = cand
    # Fine refinement around best focal length
    f_mid = float(best[1][0, 0])
    for mult in np.linspace(0.92, 1.08, 17):
        cand = _eval_f(f_mid * float(mult))
        if cand[0] < best[0]:
            best = cand
    return best[1], best[2], best[3], best[0]


DEFAULT_SPEC_PATH = Path(__file__).resolve().parent / "metrology_kits" / "veriment_kit_v1.json"
USER_CALIBRATION_PATH = Path.home() / ".veriment" / "metrology_calibration.json"


def load_user_caliper_scale(default: float = 1.0) -> float:
    """Load saved per-print shrinkage scale factor from ~/.veriment/metrology_calibration.json if present."""
    if USER_CALIBRATION_PATH.exists():
        try:
            data = json.loads(USER_CALIBRATION_PATH.read_text(encoding="utf-8"))
            val = float(data.get("caliper_scale", default))
            if 0.90 <= val <= 1.10:
                return val
        except Exception:
            pass
    return float(default)


def save_user_caliper_calibration(measured_5sq_mm: float, nominal_mm: float = 120.0) -> Path:
    """Save caliper-measured 5-square span (nominal 120.00 mm) globally for all future projects."""
    scale = float(measured_5sq_mm) / float(nominal_mm)
    USER_CALIBRATION_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "kit": "VeriMent_3D_Photo_Metrology_Kit_v1",
        "nominal_5sq_mm": nominal_mm,
        "measured_5sq_mm": round(float(measured_5sq_mm), 4),
        "caliper_scale": round(scale, 6),
    }
    USER_CALIBRATION_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return USER_CALIBRATION_PATH


def solve_photo(
    img_path: str | Path,
    spec_path: Optional[str | Path] = None,
    caliper_scale: Optional[float] = None,
    camera_matrix: Optional[np.ndarray] = None,
) -> Dict[str, Any]:
    """Solve camera 6-DOF pose, surface mini-tags, caliper clip, and Optical CMM stylus tip for one photo."""
    resolved_spec = Path(spec_path) if spec_path is not None else DEFAULT_SPEC_PATH
    if caliper_scale is None:
        caliper_scale = load_user_caliper_scale(1.0)
    spec = json.loads(resolved_spec.read_text(encoding="utf-8"))
    img_p = Path(img_path)
    if not img_p.exists():
        raise FileNotFoundError(f"Could not read image: {img_path}")
    raw_bytes = np.fromfile(str(img_p), dtype=np.uint8)
    img = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR) if raw_bytes.size else None
    if img is None:
        raise FileNotFoundError(f"Could not decode image: {img_path}")
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]

    aruco_dict = _load_dict(spec.get("dictionary", "DICT_4X4_100"))
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    det = cv2.aruco.ArucoDetector(aruco_dict, params)

    obj_pts: List[List[float]] = []
    img_pts: List[List[float]] = []
    panels_seen: List[str] = []

    # 1. Detect ChArUco saddle corners on all 3 orthogonal corner panels (highest sub-pixel accuracy!)
    for pname, pinfo in spec.get("corner_panels", {}).items():
        id0, id1 = pinfo["id_range"]
        ids_arr = np.arange(id0, id1 + 1, dtype=np.int32)
        board = cv2.aruco.CharucoBoard(
            (int(pinfo["nx"]), int(pinfo["ny"])),
            float(pinfo["square_mm"]) * caliper_scale,
            float(pinfo["marker_mm"]) * caliper_scale,
            aruco_dict,
            ids_arr,
        )
        cd = cv2.aruco.CharucoDetector(board)
        ch_c, ch_ids, _, _ = cd.detectBoard(gray)
        if ch_ids is not None and len(ch_ids) > 0:
            panels_seen.append(pname)
            saddles = pinfo["saddle_corners"]
            for cid, cpx in zip(ch_ids.flatten().tolist(), ch_c.reshape(-1, 2)):
                if str(cid) in saddles:
                    xyz = (np.array(saddles[str(cid)]["xyz_mm"], dtype=float) * caliper_scale).tolist()
                    obj_pts.append(xyz)
                    img_pts.append([float(cpx[0]), float(cpx[1])])

    # 2. Detect ALL standalone ArUco markers in the image (also serves as fallback for occluded corner panels!)
    mk_corners, mk_ids, _ = det.detectMarkers(gray)
    mk_map: Dict[int, np.ndarray] = {}
    if mk_ids is not None:
        for mid, c4 in zip(mk_ids.flatten().tolist(), mk_corners):
            mk_map[int(mid)] = c4.reshape(4, 2).astype(np.float64)

    if len(obj_pts) < 8:
        for pname, pinfo in spec.get("corner_panels", {}).items():
            for m in pinfo.get("markers", []):
                mid = int(m["id"])
                if mid in mk_map:
                    for c_xyz, c_px in zip(m["corners_xyz"], mk_map[mid]):
                        obj_pts.append((np.array(c_xyz) * caliper_scale).tolist())
                        img_pts.append([float(c_px[0]), float(c_px[1])])

    if len(obj_pts) < 4:
        raise RuntimeError(f"Insufficient 3D corner markers visible in {img_path} (found {len(obj_pts)} pts)")

    K, rvec, tvec, rms_px = _refine_focal_and_pose(
        np.array(obj_pts, dtype=np.float64),
        np.array(img_pts, dtype=np.float64),
        w, h,
        K_init=camera_matrix,
    )
    if rvec is None or tvec is None:
        raise RuntimeError(
            f"solvePnP failed to recover a valid 6-DOF camera pose for {img_path} "
            f"(using {len(obj_pts)} detected 3D correspondences)."
        )
    R_cw, _ = cv2.Rodrigues(rvec)  # World -> Camera
    R_wc = R_cw.T                  # Camera -> World
    cam_pos_w = (-R_wc @ tvec).flatten()

    dist = np.zeros((4, 1), dtype=np.float64)

    # 3. Locate any stick-on mini-tags (IDs 40..49) & iGaging OriginCal caliper clip (ID 70) in world 3D!
    tag_sizes = {int(t["id"]): float(t["marker_mm"]) * caliper_scale for t in spec.get("mini_tags", [])}
    if "caliper_clip" in spec and "id" in spec["caliper_clip"]:
        tag_sizes[int(spec["caliper_clip"]["id"])] = float(spec["caliper_clip"]["marker_mm"]) * caliper_scale

    detected_surface_tags = {}
    for mid, cpx in mk_map.items():
        if mid not in tag_sizes:
            continue
        s = tag_sizes[mid] / 2.0
        # OpenCV ArUco corner order: TL (-s,+s,0), TR (+s,+s,0), BR (+s,-s,0), BL (-s,-s,0)
        local_c = np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]], dtype=np.float64)
        ok, rv_m, tv_m = cv2.solvePnP(local_c, cpx, K, dist, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if ok:
            R_cm, _ = cv2.Rodrigues(rv_m)
            pos_w = (R_wc @ (tv_m - tvec)).flatten()
            norm_w = (R_wc @ R_cm @ np.array([[0.0], [0.0], [1.0]])).flatten()
            detected_surface_tags[str(mid)] = {
                "center_world_mm": [round(float(x), 3) for x in pos_w],
                "normal_world": [round(float(x), 4) for x in norm_w],
                "marker_mm": round(tag_sizes[mid], 3),
            }

    # 4. Solve 3-Face Optical CMM Stylus tip world (X, Y, Z) if >=1 stylus face (IDs 60, 61, 62) is visible!
    stylus_result = None
    st_spec = spec.get("stylus", {})
    face_poses = st_spec.get("face_poses", {})
    st_obj, st_img, st_ids_seen = [], [], []
    for fid_str, fp in face_poses.items():
        fid = int(fid_str)
        if fid not in mk_map:
            continue
        st_ids_seen.append(fid)
        st_marker_mm = float(fp.get("marker_mm", st_spec.get("marker_mm", 18.0)))
        s = (st_marker_mm / 2.0) * caliper_scale
        c0 = np.array(fp["center_xyz"], dtype=np.float64) * caliper_scale
        ua = np.array(fp["u_axis"], dtype=np.float64)
        va = np.array(fp["v_axis"], dtype=np.float64)
        for (du, dv), px in zip([(-s, s), (s, s), (s, -s), (-s, -s)], mk_map[fid]):
            st_obj.append((c0 + du * ua + dv * va).tolist())
            st_img.append([float(px[0]), float(px[1])])

    if len(st_obj) >= 4:
        flag = cv2.SOLVEPNP_IPPE_SQUARE if len(st_obj) == 4 else cv2.SOLVEPNP_ITERATIVE
        ok, rv_s, tv_s = cv2.solvePnP(
            np.array(st_obj, dtype=np.float64),
            np.array(st_img, dtype=np.float64),
            K, dist, flags=flag,
        )
        if ok:
            R_cs, _ = cv2.Rodrigues(rv_s)
            tip_local = (np.array(st_spec["tip_xyz_mm"], dtype=np.float64) * caliper_scale).reshape(3, 1)
            tip_cam = R_cs @ tip_local + tv_s
            tip_world = (R_wc @ (tip_cam - tvec)).flatten()
            proj_s, _ = cv2.projectPoints(np.array(st_obj), rv_s, tv_s, K, dist)
            st_rms = float(np.sqrt(np.mean(np.sum((proj_s.reshape(-1, 2) - np.array(st_img)) ** 2, axis=1))))
            stylus_result = {
                "faces_seen": sorted(st_ids_seen),
                "tip_world_mm": [round(float(x), 3) for x in tip_world],
                "reproj_rms_px": round(st_rms, 3),
            }

    return {
        "image": str(img_path),
        "resolution": [w, h],
        "panels_seen": panels_seen,
        "corner_pts_used": len(obj_pts),
        "reproj_rms_px": round(rms_px, 3),
        "focal_px": round(float(K[0, 0]), 2),
        "camera_pos_world_mm": [round(float(x), 3) for x in cam_pos_w],
        "K": K.tolist(),
        "rvec": rvec.flatten().tolist(),
        "tvec": tvec.flatten().tolist(),
        "surface_tags": detected_surface_tags,
        "stylus_tip": stylus_result,
    }


def triangulate_multiview(observations: Sequence[Tuple[Dict[str, Any], Tuple[float, float]]]) -> Dict[str, Any]:
    """Triangulate a 3D world point (X, Y, Z) from >=2 calibrated photos + clicked (u, v) pixel pairs."""
    if len(observations) < 2:
        raise ValueError("Need at least 2 calibrated camera observations to triangulate a 3D point.")
    A = []
    Ps = []
    uvs = []
    for pose, (u, v) in observations:
        K = np.array(pose["K"], dtype=np.float64)
        R, _ = cv2.Rodrigues(np.array(pose["rvec"], dtype=np.float64))
        t = np.array(pose["tvec"], dtype=np.float64).reshape(3, 1)
        P = K @ np.hstack([R, t])
        Ps.append(P)
        uvs.append((float(u), float(v)))
        A.append(u * P[2] - P[0])
        A.append(v * P[2] - P[1])
    _, _, Vt = np.linalg.svd(np.array(A, dtype=np.float64))
    X_h = Vt[-1]
    if abs(float(X_h[3])) < 1e-12:
        raise RuntimeError("Degenerate multiview triangulation (homogeneous scale ~ 0; rays may be parallel).")
    X = X_h[:3] / X_h[3]

    # Nonlinear reprojection-error refinement via SciPy least_squares when available
    try:
        from scipy.optimize import least_squares

        def _residuals(x_vec: np.ndarray) -> np.ndarray:
            xh = np.append(x_vec, 1.0)
            res = []
            for P, (u, v) in zip(Ps, uvs):
                p = P @ xh
                denom = float(p[2])
                if abs(denom) < 1e-12:
                    res.extend([1e6, 1e6])
                else:
                    res.extend([float(p[0]) / denom - u, float(p[1]) / denom - v])
            return np.asarray(res, dtype=np.float64)

        opt = least_squares(_residuals, X, method="lm", max_nfev=60)
        if opt.success and np.all(np.isfinite(opt.x)):
            X = opt.x
    except Exception:
        pass

    errs = []
    for P, (u, v) in zip(Ps, uvs):
        p = P @ np.append(X, 1.0)
        if abs(float(p[2])) < 1e-12:
            raise RuntimeError("Degenerate camera projection (depth ~ 0) during triangulation error evaluation.")
        pu, pv = float(p[0]) / float(p[2]), float(p[1]) / float(p[2])
        errs.append(math.hypot(pu - u, pv - v))
    return {
        "xyz_world_mm": [round(float(c), 3) for c in X],
        "reproj_rms_px": round(float(np.sqrt(np.mean(np.square(errs)))), 3),
        "per_view_err_px": [round(e, 3) for e in errs],
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Veriment 3D Photo-Metrology Solver (zero-config default kit_spec)")
    ap.add_argument("images", nargs="*", help="One or more photo paths showing the 3D Photo-Metrology Kit")
    ap.add_argument("--spec", default=None, help="Optional path to kit_spec.json (defaults to bundled veriment_kit_v1.json)")
    ap.add_argument("--caliper-scale", type=float, default=None, help="Measured_mm / 120.000 shrinkage factor (auto-loads ~/.veriment/metrology_calibration.json if omitted)")
    ap.add_argument("--save-calibration", type=float, default=None, help="Save caliper-measured 5-square span (mm, nominal 120.00) to ~/.veriment/metrology_calibration.json")
    ap.add_argument("--out", default=None, help="Optional JSON output path")
    args = ap.parse_args()

    if args.save_calibration is not None:
        cal_path = save_user_caliper_calibration(args.save_calibration)
        print(f"Saved global calibration ({args.save_calibration:.3f} / 120.000 = {args.save_calibration / 120.0:.6f}) -> {cal_path}")
        if not args.images:
            raise SystemExit(0)

    if not args.images:
        ap.error("Provide at least one image path or --save-calibration <mm>.")

    results = [solve_photo(p, args.spec, caliper_scale=args.caliper_scale) for p in args.images]
    out_txt = json.dumps(results, indent=2)
    if args.out:
        Path(args.out).write_text(out_txt, encoding="utf-8")
    print(out_txt)
