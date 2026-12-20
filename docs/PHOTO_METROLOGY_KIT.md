# VeriMent 3D Photo-Metrology Kit (`v1`) — Zero-Context Quickstart

Turn ordinary smartphone photos into **`< 0.1 mm` calibrated 3D CAD coordinates** using the 3D-printed **VeriMent 3D Photo-Metrology Kit** and standard OpenCV (`opencv-contrib-python`).

Everything needed to run at a base level is also engraved directly on the back of the orange clamshell case so any human or AI agent can use the kit even offline.

---

## 1. Canonical Fiducial Geometry (`DICT_4X4_100`)

Full machine-readable JSON (including exact 3D panel frames, marker corners, and stylus face matrices):
- [`cad_adapters/metrology_kits/veriment_kit_v1.json`](../cad_adapters/metrology_kits/veriment_kit_v1.json)
- Solver module: [`cad_adapters/photo_metrology.py`](../cad_adapters/photo_metrology.py)

| Marker IDs (`DICT_4X4_100`) | Part | Physical Size | Active Tag Size | 3D Geometry / Notes |
| :---: | :--- | :--- | :---: | :--- |
| **`0–11`** | `Panel_XY_Floor` | `130 × 130 × 5.0 mm` | `18.0 mm` | `5 × 5` ChArUco (`24.0 mm` squares, `5.0 mm` border); origin `(0, 0, 0)`, `u=+X`, `v=+Y`, normal `+Z`. |
| **`12–23`** | `Panel_XZ_BackWall` | `130 × 130 × 5.0 mm` | `18.0 mm` | `5 × 5` ChArUco (`24.0 mm` squares); origin `(130, 0, -5)`, `u=-X`, `v=+Z`, normal `+Y`. |
| **`24–35`** | `Panel_YZ_SideWall` | `130 × 130 × 5.0 mm` | `18.0 mm` | `5 × 5` ChArUco (`24.0 mm` squares); origin `(0, 0, -5)`, `u=+Y`, `v=+Z`, normal `+X`. |
| **`40–45`** | 6× Magnetic Mini-Tags | `24 × 24 × 4.8 mm` | `18.0 mm` | Centered `Ø10.3 × 3.2 mm` back pocket for `Ø10 × 3 mm` neodymium magnets (or Blu-Tack). |
| **`46–49`** | 4× Micro Putty Tags | `16 × 16 × 2.4 mm` | `12.0 mm` | Compact stick-on fiducials for tight bosses, lens barrels, and PCBs (`Ø10 × 0.8 mm` putty recess). |
| **`60, 61, 62`** | 3-Face Optical CMM Stylus | `96 mm` core + 3× `24 mm` tiles | `18.0 mm` | `60` = Left `+45°`, `61` = Front `30°`, `62` = Right `-45°`; calibrated touch tip at **`(96.0, 0.0, 0.80) mm`** in stylus frame. |
| **`70`** | Caliper Beam Clip | `28 × 28 × 8.2 mm` | `22.0 mm` | Magnetic U-channel clip for a standard `16.0 × 3.6 mm` stainless digital caliper beam. |

---

## 2. One-Line Usage (With VeriMent Installed)

`photo_metrology.py` automatically loads the bundled `veriment_kit_v1.json` and (if present) your personal caliper shrinkage calibration from `~/.veriment/metrology_calibration.json`:

```bash
python -m cad_adapters.photo_metrology photo1.jpg photo2.jpg --out poses.json
```

Override shrinkage explicitly from the `CAL` value written on the back of the case (`measured_5sq_mm / 120.000`):

```bash
python -m cad_adapters.photo_metrology photo1.jpg photo2.jpg --caliper-scale 0.9987 --out poses.json
```

Save your personal one-time caliper calibration globally (`~/.veriment/metrology_calibration.json`) so every future project uses it automatically:

```bash
python -m cad_adapters.photo_metrology --save-calibration 119.85
```

---

## 3. Standalone Base-Level OpenCV Usage (Zero VeriMent Required!)

Any agent with Python + `opencv-contrib-python` can solve 6-DOF camera poses directly from the engraved spec on the case:

```python
import cv2, numpy as np

aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_100)
# Single panel (XY Floor, IDs 0-11): 5x5 squares @ 24.0 mm, 18.0 mm markers
board_xy = cv2.aruco.CharucoBoard((5, 5), 24.0, 18.0, aruco_dict, ids=np.arange(0, 12, dtype=np.int32))
# Back wall (XZ, IDs 12-23) & Side wall (YZ, IDs 24-35) use identical (5, 5, 24.0, 18.0) grids!
```

1. **Photographing a part:** Assemble the 2 or 3 ChArUco corner panels with the `90°` magnetic clamps, place the object inside the corner, optionally stick mini/micro tags onto key faces or touch hidden steps/bores with the 3-face stylus tip, and shoot 3–6 crisp photos from varied elevation/azimuth angles (disable wide-angle distortion / macro switching).
2. **Triangulating any feature:** Detect the ChArUco saddle corners across all visible panels (`solvePnPRansac` + focal length refinement), then triangulate any clicked point seen in `>= 2` photos via DLT (`triangulate_multiview`).
3. **Shrinkage compensation:** Measure across all 5 chessboard squares (`120.00 mm` nominal) on `Panel_XY_Floor` with a caliper and scale all solved 3D coordinates by `measured_mm / 120.000`.
