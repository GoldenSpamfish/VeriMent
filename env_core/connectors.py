"""Connectors, and whether a harness is wired right.

A device (a board, a motor) has ports. A port has a type from the list below and a signal on each pin. A wire goes from
`device.PORT.pin` to `device.PORT.pin`. From that, the plug on each end follows, and these can be checked: every wire
lands on a real pin, no pin is used twice, power meets power, the wire fits the contact, and the current is within the
contact's and conductor's ratings.

In a harness view (`views/wiring.yaml`):

    devices:                         # by picture name, or any name
      skr3_ez:
        label: SKR 3 EZ
        ports:
          XM: {type: jst-xh-4, label: X motor, pins: {1: 2B, 2: 2A, 3: 1A, 4: 1B}}
          XSTOP: {type: jst-xh-3, pins: {1: +5V, 2: GND, 3: SIG}, leave: [1], confirm: Check the silkscreen first}
    harnesses:
      - id: H-Q-STEP-XY
        amps: 2                      # the most one wire carries. A wire can have its own
        wire: UL1332 FEP             # the wire style, so its thickness can be checked. Or give it: od: 1.3
        pins:
          - {color: BLK, a: skr3_ez.XM|YM.1, b: nema17.MOTOR.1}     # | means it fits either port
    connectors:                      # types this project adds or corrects
      my-plug-2: {label: My plug, rows: 1, count: 2, gauge: [18, 24], amps: 6, size: [12, 8]}

The workbench draws each plug from the wire side. A project can draw its own, in mm, from the top left:

      my-plug-2:
        art:
          size: [12, 8]
          pin: 2.2                   # how wide a cavity is
          pins: {1: [3.5, 4], 2: [8.5, 4]}
          shapes:                    # drawn in order. fill: white, black, yellow, green, gray, metal, dark, red, blue, orange, natural, clear
            - {at: [0, 0], size: [12, 8], round: 1, fill: black}
            - {at: [4, -1.2], size: [4, 1.6], fill: black}
            - {d: "M1 1h2v2h-2z", fill: metal}

Sizes and ratings come from the makers' data sheets where `source` says so. The others are typical values, and the
workbench says so. A two-row plug is drawn without its latch until a project sets `latch: top` or `latch: bottom`, because
which row holds pin 1 differs between families.
"""

from __future__ import annotations

import math
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

XH = "JST eXH data sheet"
PH = "JST ePH data sheet"
MINI = "Molex 5557 data sheet"
MICRO = "Molex 43025 and 43030 data sheets"


def _row_size(pitch: float, pad_w: float, height: float, rows: int = 1) -> Callable[[int], Tuple[float, float]]:
    if rows == 2:
        return lambda n: (pitch * (max(2, n) / 2 - 1) + pad_w, height)
    return lambda n: (pitch * max(0, n - 1) + pad_w, height)


def _molex_circuit_derate(n: int) -> float:
    """Multi-circuit thermal derating per Molex Micro-Fit / Mini-Fit product specs."""
    if n <= 4:
        return 1.0
    if n <= 10:
        return 0.85
    return 0.70


FAMILIES: Dict[str, Dict[str, Any]] = {
    # --- Wire-to-Board (JST, Molex, Hirose) ---
    "jst-sh": {
        "label": "JST SH", "part": "SHR-{n:02d}V-S-B", "rows": 1, "gauge": [28, 32], "wire": 0.8,
        "amps": 1.0, "amps_at": {28: 1.0, 30: 0.8, 32: 0.5}, "volts": 50.0, "peak_amps": 1.0, "mohm": 20.0,
        "pitch": 1.0, "ip": "IP20", "lock": "friction", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 20],
        "default_count": 4, "size": _row_size(1.0, 3.0, 2.9), "how": "crimp",
        "mark": "Pin 1 is marked with a triangle on the housing", "source": "JST eSH data sheet",
        "kicad_fp": "Connector_JST:JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal",
    },
    "jst-gh": {
        "label": "JST GH", "part": "GHR-{n:02d}V-S", "rows": 1, "gauge": [26, 30], "wire": 1.0,
        "amps": 1.0, "amps_at": {26: 1.0, 28: 1.0, 30: 0.8}, "volts": 50.0, "peak_amps": 1.25, "mohm": 30.0,
        "pitch": 1.25, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 16)),
        "default_count": 4, "size": _row_size(1.25, 3.25, 4.05), "how": "crimp",
        "mark": "Pin 1 is marked at one end; positive top latch", "source": "JST eGH data sheet",
        "kicad_fp": "Connector_JST:JST_GH_SM04B-GHS-TB_1x04-1MP_P1.25mm_Horizontal",
    },
    "jst-zh": {
        "label": "JST ZH", "part": "ZHR-{n}", "rows": 1, "gauge": [26, 32], "wire": 1.1,
        "amps": 1.0, "amps_at": {26: 1.0, 28: 1.0, 30: 0.7, 32: 0.5}, "volts": 50.0, "peak_amps": 1.0, "mohm": 20.0,
        "pitch": 1.5, "ip": "IP20", "lock": "friction", "valid_counts": list(range(2, 14)),
        "default_count": 4, "size": _row_size(1.5, 3.0, 3.5), "how": "crimp",
        "source": "JST eZH data sheet", "kicad_fp": "Connector_JST:JST_ZH_B4B-ZR_1x04_P1.50mm_Vertical",
    },
    "jst-ph": {
        "label": "JST PH", "part": "PHR-{n}", "rows": 1, "gauge": [24, 32], "wire": 1.5,
        "amps": 2.0, "amps_at": {24: 2.0, 26: 2.0, 28: 1.5, 30: 1.0, 32: 0.7}, "volts": 100.0, "peak_amps": 2.0, "mohm": 10.0,
        "pitch": 2.0, "ip": "IP20", "lock": "friction", "valid_counts": list(range(2, 17)),
        "default_count": 2, "size": _row_size(2.0, 3.8, 4.5), "how": "crimp",
        "mark": "The data sheet marks circuit 1 at one end", "source": PH,
        "kicad_fp": "Connector_JST:JST_PH_B2B-PH-K_1x02_P2.00mm_Vertical",
    },
    "jst-xh": {
        "label": "JST XH", "part": "XHP-{n}", "rows": 1, "gauge": [22, 30], "wire": 1.9,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 3.0, 26: 2.0, 28: 1.5, 30: 1.0}, "volts": 250.0, "peak_amps": 3.0, "mohm": 10.0,
        "pitch": 2.5, "ip": "IP20", "lock": "friction", "valid_counts": [*range(2, 17), 20],
        "default_count": 4, "size": _row_size(2.5, 4.9, 5.7), "how": "crimp",
        "mark": "The housing has a mark at pin 1", "source": XH,
        "kicad_fp": "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical",
    },
    "jst-eh": {
        "label": "JST EH", "part": "EHR-{n}", "rows": 1, "gauge": [22, 32], "wire": 1.9,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 3.0, 26: 2.0, 28: 1.5, 30: 1.0, 32: 0.7}, "volts": 250.0, "peak_amps": 3.0, "mohm": 10.0,
        "pitch": 2.5, "ip": "IP20", "lock": "friction", "valid_counts": list(range(2, 16)),
        "default_count": 4, "size": _row_size(2.5, 4.5, 3.8), "how": "crimp",
        "source": "JST eEH data sheet", "kicad_fp": "Connector_JST:JST_EH_B4B-EH-A_1x04_P2.50mm_Vertical",
    },
    "jst-vh": {
        "label": "JST VH", "part": "VHR-{n}N", "rows": 1, "gauge": [16, 22], "wire": 3.0,
        "amps": 10.0, "amps_at": {16: 10.0, 18: 7.0, 20: 5.0, 22: 3.5}, "volts": 250.0, "peak_amps": 10.0, "mohm": 10.0,
        "pitch": 3.96, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 11)),
        "default_count": 2, "size": _row_size(3.96, 3.9, 6.8), "how": "crimp",
        "source": "JST eVH data sheet", "kicad_fp": "Connector_JST:JST_VH_B2P-VH_1x02_P3.96mm_Vertical",
    },
    "jst-pa": {
        "label": "JST PA", "part": "PAP-{n:02d}V-S", "rows": 1, "gauge": [22, 28], "wire": 1.5,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 3.0, 26: 2.0, 28: 1.5}, "volts": 250.0, "peak_amps": 3.0, "mohm": 10.0,
        "pitch": 2.0, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 17)),
        "default_count": 4, "size": _row_size(2.0, 4.0, 5.4), "how": "crimp",
        "source": "JST ePA data sheet", "kicad_fp": "Connector_JST:JST_PA_B04B-PASK_1x04_P2.00mm_Vertical",
    },
    "jst-sm": {
        "label": "JST SM", "part": "SMR-{n:02d}V-B", "rows": 1, "gauge": [22, 28], "wire": 1.7,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 3.0, 26: 2.0, 28: 1.5}, "volts": 250.0, "peak_amps": 3.0, "mohm": 10.0,
        "pitch": 2.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 18],
        "default_count": 3, "size": _row_size(2.5, 4.2, 5.2), "how": "crimp",
        "source": "JST eSM data sheet", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical",
    },
    "jst-xa": {
        "label": "JST XA", "part": "XAP-{n:02d}V-1", "rows": 1, "gauge": [20, 28], "wire": 1.9,
        "amps": 3.0, "amps_at": {20: 3.0, 22: 3.0, 24: 2.5, 26: 2.0, 28: 1.5}, "volts": 250.0, "peak_amps": 3.0, "mohm": 10.0,
        "pitch": 2.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": [*range(2, 11), 12, 14, 15],
        "default_count": 4, "size": _row_size(2.5, 4.9, 6.2), "how": "crimp",
        "source": "JST eXA data sheet", "kicad_fp": "Connector_JST:JST_XH_B4B-XH-A_1x04_P2.50mm_Vertical",
    },
    "jst-jwpf": {
        "label": "JST JWPF Waterproof", "part": "0{n}R-JWPF-VSLE-S", "rows": 1, "gauge": [22, 26], "wire": 1.7,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 2.5, 26: 2.0}, "volts": 100.0, "peak_amps": 3.0, "mohm": 15.0,
        "pitch": 2.0, "ip": "IP67", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8],
        "default_count": 2, "size": _row_size(2.0, 5.2, 6.6), "how": "crimp",
        "source": "JST eJWPF data sheet", "kicad_fp": "Connector_JST:JST_JWPF_B02B-JWPF-SK-R_1x02_P2.00mm_Vertical",
    },
    "molex-picoblade": {
        "label": "Molex PicoBlade", "part": "51021-{n:02d}00", "rows": 1, "gauge": [26, 32], "wire": 1.05,
        "amps": 1.0, "amps_at": {26: 1.0, 28: 1.0, 30: 0.8, 32: 0.5}, "volts": 125.0, "peak_amps": 1.0, "mohm": 20.0,
        "pitch": 1.25, "ip": "IP20", "lock": "friction", "valid_counts": list(range(2, 16)),
        "default_count": 4, "size": _row_size(1.25, 3.0, 3.2), "how": "crimp",
        "source": "Molex 51021 data sheet", "kicad_fp": "Connector_Molex:Molex_PicoBlade_53261-0471_1x04-1MP_P1.25mm_Horizontal",
    },
    "molex-picolock": {
        "label": "Molex Pico-Lock", "part": "504051-{n:02d}01", "rows": 1, "gauge": [24, 32], "wire": 1.1,
        "amps": 3.0, "amps_at": {24: 3.0, 26: 2.5, 28: 2.0, 30: 1.2, 32: 0.8}, "volts": 150.0, "peak_amps": 3.0, "mohm": 20.0,
        "pitch": 1.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 10, 12],
        "default_count": 4, "size": _row_size(1.5, 4.0, 2.0), "how": "crimp",
        "source": "Molex 504051 data sheet", "kicad_fp": "Connector_Molex:Molex_Pico-Lock_504050-0491_1x04-1MP_P1.50mm_Horizontal",
    },
    "molex-clikmate": {
        "label": "Molex CLIK-Mate 1.5", "part": "502578-{n:02d}00", "rows": 1, "gauge": [24, 28], "wire": 1.1,
        "amps": 2.0, "amps_at": {24: 2.0, 26: 1.5, 28: 1.0}, "volts": 100.0, "peak_amps": 2.0, "mohm": 20.0,
        "pitch": 1.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 16)),
        "default_count": 4, "size": _row_size(1.5, 4.5, 4.8), "how": "crimp",
        "source": "Molex 502578 data sheet", "kicad_fp": "Connector_Molex:Molex_CLIK-Mate_502584-0470_1x04-1MP_P1.50mm_Vertical",
    },
    "molex-kk254": {
        "label": "Molex KK 254", "part": "22-01-2{n:02d}7", "rows": 1, "gauge": [22, 30], "wire": 1.57,
        "amps": 4.0, "amps_at": {22: 4.0, 24: 3.0, 26: 2.0, 28: 1.5, 30: 1.0}, "volts": 250.0, "peak_amps": 4.0, "mohm": 20.0,
        "pitch": 2.54, "ip": "IP20", "lock": "friction", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16],
        "default_count": 4, "size": _row_size(2.54, 2.54, 4.8), "how": "crimp",
        "source": "Molex KK 254 PS-10-07", "kicad_fp": "Connector_Molex:Molex_KK-254_AE-6410-04A_1x04_P2.54mm_Vertical",
    },
    "molex-sl": {
        "label": "Molex SL 2.54", "part": "50-57-94{n:02d}", "rows": 1, "gauge": [22, 30], "wire": 1.63,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 2.5, 26: 2.0, 28: 1.5, 30: 1.0}, "volts": 250.0, "peak_amps": 3.0, "mohm": 15.0,
        "pitch": 2.54, "ip": "IP20", "lock": "positive_latch", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16, 20],
        "default_count": 4, "size": _row_size(2.54, 2.54, 5.1), "how": "crimp",
        "source": "Molex SL PS-70400", "kicad_fp": "Connector_Molex:Molex_SL_171971-0004_1x04_P2.54mm_Vertical",
    },
    "hirose-df13": {
        "label": "Hirose DF13", "part": "DF13-{n}S-1.25C", "rows": 1, "gauge": [26, 32], "wire": 0.9,
        "amps": 1.0, "amps_at": {26: 1.0, 28: 1.0, 30: 0.8, 32: 0.5}, "volts": 150.0, "peak_amps": 1.0, "mohm": 30.0,
        "pitch": 1.25, "ip": "IP20", "lock": "friction", "valid_counts": [*range(2, 13), 14, 15],
        "default_count": 6, "size": _row_size(1.25, 2.8, 3.6), "how": "crimp",
        "source": "Hirose DF13 data sheet", "kicad_fp": "Connector_Hirose:Hirose_DF13-06P-1.25DSA_1x06_P1.25mm_Vertical",
    },
    "hirose-df14": {
        "label": "Hirose DF14", "part": "DF14-{n}S-1.25C", "rows": 1, "gauge": [26, 32], "wire": 0.9,
        "amps": 1.0, "amps_at": {26: 1.0, 28: 1.0, 30: 0.8, 32: 0.5}, "volts": 150.0, "peak_amps": 1.0, "mohm": 30.0,
        "pitch": 1.25, "ip": "IP20", "lock": "friction", "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20, 30],
        "default_count": 6, "size": _row_size(1.25, 2.8, 2.5), "how": "crimp",
        "source": "Hirose DF14 data sheet", "kicad_fp": "Connector_Hirose:Hirose_DF14-06P-1.25H_1x06-1MP_P1.25mm_Horizontal",
    },
    # --- Molex Power Fit Family (Accurate body dims, OD limits & circuit-count derating) ---
    "micro-fit": {
        "label": "Molex Micro-Fit 3.0", "part": "43025-{n:02d}00", "rows": 2, "gauge": [18, 30], "wire": 1.85,
        "amps": 5.0, "amps_at": {18: 8.5, 20: 6.5, 22: 5.0, 24: 4.0, 26: 3.0, 28: 2.5, 30: 2.0},
        "derate_by_count": _molex_circuit_derate, "volts": 600.0, "peak_amps": 8.5, "mohm": 10.0,
        "pitch": 3.0, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 25, 2)),
        "default_count": 4, "size": _row_size(3.0, 3.85, 8.28, rows=2), "how": "crimp", "source": MICRO,
        "kicad_fp": "Connector_Molex:Molex_Micro-Fit_3.0_43045-0412_2x02_P3.00mm_Vertical",
    },
    "micro-fit-row": {
        "label": "Molex Micro-Fit 3.0, one row", "part": "43645-{n:02d}00", "rows": 1, "gauge": [18, 30], "wire": 1.85,
        "amps": 5.0, "amps_at": {18: 8.5, 20: 6.5, 22: 5.0, 24: 4.0, 26: 3.0, 28: 2.5, 30: 2.0},
        "derate_by_count": _molex_circuit_derate, "volts": 600.0, "peak_amps": 8.5, "mohm": 10.0,
        "pitch": 3.0, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 13)),
        "default_count": 2, "size": _row_size(3.0, 3.85, 6.86), "how": "crimp", "source": MICRO,
        "kicad_fp": "Connector_Molex:Molex_Micro-Fit_3.0_43650-0200_1x02_P3.00mm_Horizontal",
    },
    "mini-fit": {
        "label": "Molex Mini-Fit Jr", "part": "39-01-2{n:02d}0", "rows": 2, "gauge": [16, 24], "wire": 3.10,
        "amps": 9.0, "amps_at": {16: 9.0, 18: 9.0, 20: 7.0, 22: 5.0, 24: 4.0},
        "derate_by_count": _molex_circuit_derate, "volts": 600.0, "peak_amps": 13.0, "mohm": 10.0,
        "pitch": 4.2, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 25, 2)),
        "default_count": 4, "size": _row_size(4.2, 5.4, 9.6, rows=2), "how": "crimp", "source": MINI,
        "kicad_fp": "Connector_Molex:Molex_Mini-Fit_Jr_5566-04A_2x02_P4.20mm_Vertical",
    },
    "nano-fit": {
        "label": "Molex Nano-Fit", "part": "105307-12{n:02d}", "rows": 1, "gauge": [20, 26], "wire": 1.57,
        "amps": 6.5, "amps_at": {20: 8.0, 22: 6.5, 24: 5.0, 26: 4.0}, "volts": 250.0, "peak_amps": 8.0, "mohm": 10.0,
        "pitch": 2.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": list(range(2, 9)),
        "default_count": 2, "size": _row_size(2.5, 3.4, 5.8), "how": "crimp",
        "source": "Molex Nano-Fit PS-105300-100", "kicad_fp": "Connector_Molex:Molex_Nano-Fit_105309-xx02_1x02_P2.50mm_Vertical",
    },
    "mega-fit": {
        "label": "Molex Mega-Fit", "part": "171692-01{n:02d}", "rows": 2, "gauge": [12, 16], "wire": 3.65,
        "amps": 23.0, "amps_at": {12: 23.0, 14: 17.0, 16: 13.0}, "derate_by_count": _molex_circuit_derate,
        "volts": 600.0, "peak_amps": 23.5, "mohm": 6.0, "pitch": 5.7, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": [2, 4, 6, 8, 10, 12], "default_count": 2, "size": _row_size(5.7, 7.0, 13.8, rows=2),
        "how": "crimp", "source": "Molex Mega-Fit PS-76823-100",
        "kicad_fp": "Connector_Molex:Molex_Mega-Fit_76829-0102_2x01_P5.70mm_Vertical",
    },
    "ultra-fit": {
        "label": "Molex Ultra-Fit", "part": "172258-11{n:02d}", "rows": 2, "gauge": [16, 22], "wire": 2.35,
        "amps": 14.0, "amps_at": {16: 14.0, 18: 11.0, 20: 8.5, 22: 6.5}, "derate_by_count": _molex_circuit_derate,
        "volts": 600.0, "peak_amps": 14.0, "mohm": 8.0, "pitch": 3.5, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": list(range(2, 17, 2)), "default_count": 4, "size": _row_size(3.5, 4.5, 10.6, rows=2),
        "how": "crimp", "source": "Molex Ultra-Fit PS-172323-0001",
        "kicad_fp": "Connector_Molex:Molex_Ultra-Fit_172298-1104_2x02_P3.50mm_Vertical",
    },
    "molex-sabre": {
        "label": "Molex Sabre", "part": "44441-20{n:02d}", "rows": 1, "gauge": [14, 18], "wire": 4.57,
        "amps": 18.0, "amps_at": {14: 18.0, 16: 14.0, 18: 11.0}, "volts": 600.0, "peak_amps": 18.0, "mohm": 10.0,
        "pitch": 7.5, "ip": "IP20", "lock": "positive_latch", "valid_counts": [2, 3, 4, 5, 6, 8],
        "default_count": 2, "size": _row_size(7.5, 7.5, 11.5), "how": "crimp",
        "source": "Molex Sabre PS-44441-9999", "kicad_fp": "Connector_Molex:Molex_Sabre_43160-xx02_1x02_P7.50mm_Vertical",
    },
    # --- High-Current DC Power ---
    "xt30": {
        "label": "XT30", "part": "XT30U", "rows": 1, "gauge": [16, 20], "wire": 3.2,
        "amps": 15.0, "peak_amps": 30.0, "volts": 500.0, "mohm": 0.70, "pitch": 5.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (10.2, 5.2), "how": "solder",
        "source": "Amass XT30U data sheet", "kicad_fp": "Connector_AMASS:AMASS_XT30U-M_1x02_P5.0mm_Vertical",
    },
    "xt60": {
        "label": "XT60", "part": "XT60", "rows": 1, "gauge": [10, 16], "wire": 4.8,
        "amps": 30.0, "peak_amps": 60.0, "volts": 500.0, "mohm": 0.50, "pitch": 7.2, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (16.0, 8.1), "how": "solder",
        "source": "Amass XT60H data sheet", "kicad_fp": "Connector_AMASS:AMASS_XT60-M_1x02_P7.20mm_Vertical",
    },
    "xt90": {
        "label": "XT90", "part": "XT90H", "rows": 1, "gauge": [8, 12], "wire": 6.5,
        "amps": 45.0, "peak_amps": 90.0, "volts": 500.0, "mohm": 0.30, "pitch": 11.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (21.5, 10.5), "how": "solder",
        "source": "Amass XT90H / XT90PB data sheet", "kicad_fp": "Connector_AMASS:AMASS_XT90-M_1x02_P11.00mm_Vertical",
    },
    "xt90-s": {
        "label": "XT90-S Anti-Spark", "part": "XT90-S", "rows": 1, "gauge": [8, 12], "wire": 6.5,
        "amps": 45.0, "peak_amps": 90.0, "volts": 500.0, "mohm": 0.35, "pitch": 11.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (21.5, 10.5), "how": "solder",
        "source": "Amass XT90-S data sheet", "kicad_fp": "Connector_AMASS:AMASS_XT90-M_1x02_P11.00mm_Vertical",
    },
    "as150": {
        "label": "AS150 Anti-Spark", "part": "AS150", "rows": 1, "gauge": [6, 10], "wire": 8.5,
        "amps": 70.0, "peak_amps": 150.0, "volts": 500.0, "mohm": 0.20, "pitch": None, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2], "default_count": 1, "size": lambda n: (14.0 * n, 14.0), "how": "solder",
        "source": "Amass AS150 data sheet", "kicad_fp": "Connector_Wire:SolderWire-6sqmm_1x01_D3.6mm_OD5.5mm",
    },
    "ec5": {
        "label": "EC5", "part": "EC5", "rows": 1, "gauge": [8, 12], "wire": 6.2,
        "amps": 60.0, "peak_amps": 120.0, "volts": 500.0, "mohm": 0.35, "pitch": 9.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (19.5, 9.8), "how": "solder",
        "source": "EC5 5mm bullet spec", "kicad_fp": "Connector_Wire:SolderWire-4sqmm_1x02_P9.0mm_D2.8mm_OD4.6mm",
    },
    "mr30": {
        "label": "Amass MR30", "part": "MR30", "rows": 1, "gauge": [16, 20], "wire": 3.0,
        "amps": 15.0, "peak_amps": 30.0, "volts": 500.0, "mohm": 0.80, "pitch": 4.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [3], "default_count": 3, "size": lambda n: (14.5, 5.2), "how": "solder",
        "source": "Amass MR30 data sheet", "kicad_fp": "Connector_AMASS:AMASS_MR30-M_1x03_P4.00mm_Vertical",
    },
    "mt60": {
        "label": "Amass MT60", "part": "MT60", "rows": 1, "gauge": [12, 16], "wire": 4.5,
        "amps": 30.0, "peak_amps": 60.0, "volts": 500.0, "mohm": 0.50, "pitch": 6.5, "ip": "IP20", "lock": "friction",
        "valid_counts": [3], "default_count": 3, "size": lambda n: (17.0, 15.5), "how": "solder",
        "source": "Amass MT60 data sheet", "kicad_fp": "Connector_AMASS:AMASS_MT60-M_1x03_P6.5mm_Vertical",
    },
    "anderson-pp15": {
        "label": "Anderson Powerpole PP15", "part": "1327/1332", "rows": 1, "gauge": [16, 20], "wire": 4.45,
        "amps": 15.0, "peak_amps": 25.0, "volts": 600.0, "mohm": 0.875, "pitch": 7.92, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2, 3, 4], "default_count": 2, "size": lambda n: (7.92 * n, 7.92), "how": "crimp",
        "source": "Anderson Powerpole data sheet", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x02_P7.92mm",
    },
    "anderson-pp30": {
        "label": "Anderson Powerpole PP30", "part": "1327/1331", "rows": 1, "gauge": [12, 16], "wire": 4.45,
        "amps": 30.0, "peak_amps": 45.0, "volts": 600.0, "mohm": 0.60, "pitch": 7.92, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2, 3, 4], "default_count": 2, "size": lambda n: (7.92 * n, 7.92), "how": "crimp",
        "source": "Anderson Powerpole data sheet", "kicad_fp": "Connector_Wire:SolderWire-2.5sqmm_1x02_P7.92mm",
    },
    "anderson-pp45": {
        "label": "Anderson Powerpole PP45", "part": "1327/261G2", "rows": 1, "gauge": [10, 14], "wire": 4.45,
        "amps": 45.0, "peak_amps": 60.0, "volts": 600.0, "mohm": 0.525, "pitch": 7.92, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2, 3, 4], "default_count": 2, "size": lambda n: (7.92 * n, 7.92), "how": "crimp",
        "source": "Anderson Powerpole data sheet", "kicad_fp": "Connector_Wire:SolderWire-4sqmm_1x02_P7.92mm",
    },
    "anderson-sb50": {
        "label": "Anderson SB50", "part": "992/5900", "rows": 1, "gauge": [6, 12], "wire": 11.2,
        "amps": 50.0, "peak_amps": 120.0, "volts": 600.0, "mohm": 0.20, "pitch": 15.8, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (36.5, 16.0), "how": "crimp",
        "source": "Anderson SB50 data sheet", "kicad_fp": "Connector_Wire:SolderWire-10sqmm_1x02_P15.8mm",
    },
    "anderson-sb175": {
        "label": "Anderson SB175", "part": "940/1382", "rows": 1, "gauge": [1, 4], "wire": 19.0,
        "amps": 175.0, "peak_amps": 280.0, "volts": 600.0, "mohm": 0.10, "pitch": 24.5, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (55.6, 25.4), "how": "crimp",
        "source": "Anderson SB175 data sheet", "kicad_fp": "Connector_Wire:SolderWire-50sqmm_1x02_P24.5mm",
    },
    "dc-barrel": {
        "label": "DC Barrel 5.5x2.1", "part": "PJ-002A", "rows": 1, "gauge": [18, 24], "wire": 4.5,
        "amps": 5.0, "peak_amps": 5.0, "volts": 24.0, "mohm": 30.0, "pitch": None, "ip": "IP20", "lock": "friction",
        "valid_counts": [2, 3], "default_count": 2, "size": lambda n: (9.0, 11.0), "how": "solder",
        "source": "CUI PJ-002A data sheet", "kicad_fp": "Connector_BarrelJack:BarrelJack_CUI_PJ-002A_Horizontal",
    },
    "iec-c14": {
        "label": "IEC C14 Mains Inlet", "part": "IEC-C14", "rows": 1, "gauge": [14, 18], "wire": 4.5,
        "amps": 10.0, "peak_amps": 15.0, "volts": 250.0, "mohm": 15.0, "pitch": 14.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [3], "default_count": 3, "size": lambda n: (27.5, 20.0), "how": "crimp",
        "source": "IEC 60320-1 C14", "kicad_fp": "",
    },
    # --- Automotive & Sealed ---
    "deutsch-dt": {
        "label": "TE Deutsch DT", "part": "DT06-{n}S", "rows": 2, "gauge": [14, 20], "wire": 3.68,
        "amps": 13.0, "amps_at": {14: 13.0, 16: 13.0, 18: 10.0, 20: 7.5}, "volts": 250.0, "peak_amps": 18.0, "mohm": 5.0,
        "pitch": 4.45, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8, 12],
        "default_count": 4, "size": lambda n: (max(15.0, 4.45 * math.ceil(n / 2) + 8.0), 18.0), "how": "crimp",
        "source": "TE Deutsch DT data sheet", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x04_P4.45mm",
    },
    "deutsch-dtm": {
        "label": "TE Deutsch DTM", "part": "DTM06-{n}S", "rows": 2, "gauge": [16, 22], "wire": 3.05,
        "amps": 7.5, "amps_at": {16: 7.5, 18: 7.5, 20: 7.5, 22: 5.0}, "volts": 250.0, "peak_amps": 10.0, "mohm": 8.0,
        "pitch": 4.19, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8, 12],
        "default_count": 4, "size": lambda n: (max(13.0, 4.19 * math.ceil(n / 2) + 7.0), 15.0), "how": "crimp",
        "source": "TE Deutsch DTM data sheet", "kicad_fp": "Connector_Wire:SolderWire-0.75sqmm_1x04_P4.19mm",
    },
    "deutsch-dtp": {
        "label": "TE Deutsch DTP", "part": "DTP06-{n}S", "rows": 1, "gauge": [10, 14], "wire": 4.32,
        "amps": 25.0, "amps_at": {10: 25.0, 12: 25.0, 14: 18.0}, "volts": 250.0, "peak_amps": 35.0, "mohm": 3.0,
        "pitch": 6.71, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 4],
        "default_count": 2, "size": lambda n: (20.0 if n == 2 else 34.0, 18.5), "how": "crimp",
        "source": "TE Deutsch DTP data sheet", "kicad_fp": "Connector_Wire:SolderWire-4sqmm_1x02_P6.71mm",
    },
    "amphenol-at": {
        "label": "Amphenol AT", "part": "AT06-{n}S", "rows": 2, "gauge": [14, 20], "wire": 3.68,
        "amps": 13.0, "amps_at": {14: 13.0, 16: 13.0, 18: 10.0, 20: 7.5}, "volts": 250.0, "peak_amps": 18.0, "mohm": 5.0,
        "pitch": 4.45, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8, 12],
        "default_count": 4, "size": lambda n: (max(15.0, 4.45 * math.ceil(n / 2) + 8.0), 18.0), "how": "crimp",
        "source": "Amphenol AT data sheet", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x04_P4.45mm",
    },
    "amphenol-atm": {
        "label": "Amphenol ATM", "part": "ATM06-{n}S", "rows": 2, "gauge": [16, 22], "wire": 3.05,
        "amps": 7.5, "amps_at": {16: 7.5, 18: 7.5, 20: 7.5, 22: 5.0}, "volts": 250.0, "peak_amps": 10.0, "mohm": 8.0,
        "pitch": 4.19, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8, 12],
        "default_count": 4, "size": lambda n: (max(13.0, 4.19 * math.ceil(n / 2) + 7.0), 15.0), "how": "crimp",
        "source": "Amphenol ATM data sheet", "kicad_fp": "Connector_Wire:SolderWire-0.75sqmm_1x04_P4.19mm",
    },
    "superseal": {
        "label": "TE Superseal 1.5", "part": "282080-{n}", "rows": 1, "gauge": [15, 20], "wire": 3.3,
        "amps": 14.0, "amps_at": {16: 14.0, 18: 11.0, 20: 8.0}, "volts": 24.0, "peak_amps": 18.0, "mohm": 10.0,
        "pitch": 6.0, "ip": "IP67", "lock": "positive_latch", "valid_counts": [1, 2, 3, 4, 5, 6],
        "default_count": 3, "size": _row_size(6.0, 8.0, 12.5), "how": "crimp",
        "source": "TE Superseal 1.5 data sheet", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x03_P6.0mm",
    },
    "mx150": {
        "label": "Molex MX150 Sealed", "part": "33472-{n:02d}01", "rows": 2, "gauge": [14, 22], "wire": 2.69,
        "amps": 22.0, "amps_at": {14: 22.0, 16: 18.0, 18: 14.0, 20: 10.0, 22: 7.0}, "volts": 14.0, "peak_amps": 22.0, "mohm": 10.0,
        "pitch": 3.5, "ip": "IP68", "lock": "positive_latch", "valid_counts": [2, 3, 4, 6, 8, 10, 12, 16, 20],
        "default_count": 4, "size": lambda n: (max(14.0, 3.5 * math.ceil(n / 2) + 8.0), 17.0), "how": "crimp",
        "source": "Molex MX150 PS-33472-000", "kicad_fp": "Connector_Molex:Molex_MX150_33472-0401_2x02_P3.50mm",
    },
    # --- Circular Waterproof / Industrial / Subsea ---
    "binder-m8": {
        "label": "IEC M8 Circular", "part": "M8-{n}P", "rows": 1, "gauge": [22, 26], "wire": 5.0,
        "amps": 4.0, "volts": 60.0, "peak_amps": 4.0, "mohm": 10.0, "pitch": 2.5, "ip": "IP67", "lock": "threaded",
        "valid_counts": [3, 4, 5, 6, 8], "default_count": 4, "size": lambda n: (10.0, 10.0), "how": "solder",
        "source": "IEC 61076-2-104 M8", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    },
    "binder-m12": {
        "label": "IEC M12 A-Coded", "part": "M12-A-{n}P", "rows": 1, "gauge": [18, 24], "wire": 8.0,
        "amps": 4.0, "volts": 250.0, "peak_amps": 4.0, "mohm": 10.0, "pitch": 3.5, "ip": "IP68", "lock": "threaded",
        "valid_counts": [3, 4, 5, 8, 12], "default_count": 5, "size": lambda n: (15.0, 15.0), "how": "screw",
        "source": "IEC 61076-2-101 M12-A", "kicad_fp": "",
    },
    "binder-m12-d": {
        "label": "IEC M12 D-Coded Ethernet", "part": "M12-D-4P", "rows": 1, "gauge": [22, 26], "wire": 7.0,
        "amps": 4.0, "volts": 250.0, "peak_amps": 4.0, "mohm": 10.0, "pitch": 3.5, "ip": "IP68", "lock": "threaded",
        "valid_counts": [4], "default_count": 4, "size": lambda n: (15.0, 15.0), "how": "crimp",
        "source": "IEC 61076-2-101 M12-D", "kicad_fp": "",
    },
    "weipu-sp13": {
        "label": "Weipu SP13", "part": "SP1310/P{n}", "rows": 1, "gauge": [14, 22], "wire": 6.5,
        "amps": 13.0, "amps_at": {14: 13.0, 16: 10.0, 18: 7.0, 20: 5.0, 22: 3.0}, "volts": 250.0, "peak_amps": 15.0, "mohm": 5.0,
        "pitch": 3.0, "ip": "IP68", "lock": "threaded", "valid_counts": [2, 3, 4, 5, 6, 7, 9],
        "default_count": 4, "size": lambda n: (18.0, 18.0), "how": "solder",
        "source": "Weipu SP13 data sheet", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x04_P3.0mm",
    },
    "weipu-sp21": {
        "label": "Weipu SP21", "part": "SP2110/P{n}", "rows": 1, "gauge": [10, 20], "wire": 12.0,
        "amps": 30.0, "amps_at": {10: 30.0, 12: 25.0, 14: 18.0, 16: 13.0, 18: 10.0, 20: 5.0}, "volts": 500.0, "peak_amps": 35.0, "mohm": 2.0,
        "pitch": 4.5, "ip": "IP68", "lock": "threaded", "valid_counts": [2, 3, 4, 5, 7, 9, 12],
        "default_count": 2, "size": lambda n: (26.0, 26.0), "how": "solder",
        "source": "Weipu SP21 data sheet", "kicad_fp": "Connector_Wire:SolderWire-4sqmm_1x02_P4.5mm",
    },
    "gx12": {
        "label": "GX12 Aviation", "part": "GX12-{n}P", "rows": 1, "gauge": [18, 24], "wire": 5.0,
        "amps": 5.0, "volts": 125.0, "peak_amps": 5.0, "mohm": 10.0, "pitch": 3.0, "ip": "IP40", "lock": "threaded",
        "valid_counts": [2, 3, 4, 5, 6, 7], "default_count": 4, "size": lambda n: (14.0, 14.0), "how": "solder",
        "source": "GX12 Aviation spec", "kicad_fp": "Connector_Wire:SolderWire-0.75sqmm_1x04_P3.0mm",
    },
    "gx16": {
        "label": "GX16 Aviation", "part": "GX16-{n}P", "rows": 1, "gauge": [16, 22], "wire": 7.5,
        "amps": 7.0, "volts": 250.0, "peak_amps": 10.0, "mohm": 5.0, "pitch": 3.5, "ip": "IP40", "lock": "threaded",
        "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10], "default_count": 4, "size": lambda n: (18.0, 18.0), "how": "solder",
        "source": "GX16 Aviation spec", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x04_P3.5mm",
    },
    "gx20": {
        "label": "GX20 Aviation", "part": "GX20-{n}P", "rows": 1, "gauge": [14, 20], "wire": 10.0,
        "amps": 15.0, "volts": 250.0, "peak_amps": 20.0, "mohm": 5.0, "pitch": 4.5, "ip": "IP40", "lock": "threaded",
        "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12], "default_count": 4, "size": lambda n: (22.0, 22.0), "how": "solder",
        "source": "GX20 Aviation spec", "kicad_fp": "Connector_Wire:SolderWire-2.5sqmm_1x04_P4.5mm",
    },
    "wetlink-m10": {
        "label": "Blue Robotics WetLink M10", "part": "WLP-M10", "rows": 1, "gauge": [10, 26], "wire": 9.5,
        "amps": 45.0, "volts": 300.0, "peak_amps": 60.0, "mohm": 0.0, "pitch": None, "ip": "IP68", "lock": "threaded",
        "valid_counts": [1, 2, 3, 4, 6, 8], "default_count": 2, "size": lambda n: (18.0, 18.0), "how": "fixed",
        "source": "Blue Robotics WetLink M10 spec", "kicad_fp": "MountingHole:MountingHole_10mm",
    },
    "cobalt": {
        "label": "Blue Robotics Cobalt", "part": "COBALT-8P", "rows": 1, "gauge": [18, 26], "wire": 7.5,
        "amps": 5.0, "volts": 48.0, "peak_amps": 10.0, "mohm": 15.0, "pitch": 2.5, "ip": "IP68", "lock": "threaded",
        "valid_counts": [6, 8], "default_count": 8, "size": lambda n: (22.0, 22.0), "how": "solder",
        "source": "Blue Robotics Cobalt data sheet", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_1x08_P2.54mm_Vertical",
    },
    "subconn": {
        "label": "SubConn Micro Circular", "part": "MCBH{n}M", "rows": 1, "gauge": [16, 20], "wire": 10.0,
        "amps": 10.0, "volts": 300.0, "peak_amps": 15.0, "mohm": 10.0, "pitch": 3.0, "ip": "IP68", "lock": "threaded",
        "valid_counts": [2, 3, 4, 5, 6, 8], "default_count": 4, "size": lambda n: (22.0, 22.0), "how": "solder",
        "source": "MacArtney SubConn Micro data sheet", "kicad_fp": "Connector_Wire:SolderWire-0.75sqmm_1x04_P3.0mm",
    },
    # --- Comms, Data & RF ---
    "usb-c": {
        "label": "USB-C", "part": "TYPE-C-31-M-12", "rows": 2, "gauge": [20, 32], "wire": 5.0,
        "amps": 3.0, "volts": 20.0, "peak_amps": 3.0, "mohm": 40.0, "pitch": 0.5, "ip": "IP20", "lock": "friction",
        "valid_counts": [16, 24], "default_count": 16, "size": lambda n: (9.0, 3.2), "how": "fixed",
        "source": "HRO TYPE-C-31-M-12 data sheet (3 A VBUS max)", "kicad_fp": "Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12",
    },
    "usb-c-5a": {
        "label": "USB-C 5A EPR", "part": "GCT-USB4105", "rows": 2, "gauge": [20, 32], "wire": 5.0,
        "amps": 5.0, "volts": 48.0, "peak_amps": 5.0, "mohm": 40.0, "pitch": 0.5, "ip": "IP20", "lock": "friction",
        "valid_counts": [16, 24], "default_count": 24, "size": lambda n: (9.0, 3.2), "how": "fixed",
        "source": "USB Type-C Spec 2.1 / GCT USB4105 (5 A EPR)", "kicad_fp": "Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal",
    },
    "usb-a": {
        "label": "USB-A", "part": "", "rows": 1, "gauge": [20, 30], "wire": 5.0,
        "amps": 3.0, "volts": 5.0, "peak_amps": 3.0, "mohm": 30.0, "pitch": 2.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [4, 9], "default_count": 4, "size": lambda n: (16.0, 8.0), "how": "fixed",
        "source": "USB 2.0/3.0 Standard-A", "kicad_fp": "Connector_USB:USB_A_Molex_67643_Horizontal",
    },
    "usb-b": {
        "label": "USB-B", "part": "", "rows": 1, "gauge": [20, 30], "wire": 5.0,
        "amps": 1.5, "volts": 5.0, "peak_amps": 1.5, "mohm": 30.0, "pitch": 2.5, "ip": "IP20", "lock": "friction",
        "valid_counts": [4], "default_count": 4, "size": lambda n: (12.0, 11.0), "how": "fixed",
        "source": "USB 2.0 Standard-B", "kicad_fp": "Connector_USB:USB_B_OST_USB-B1HSxx_Horizontal",
    },
    "usb-micro": {
        "label": "USB Micro-B", "part": "10118194-0001LF", "rows": 1, "gauge": [22, 30], "wire": 4.0,
        "amps": 1.8, "volts": 5.0, "peak_amps": 3.0, "mohm": 30.0, "pitch": 0.65, "ip": "IP20", "lock": "friction",
        "valid_counts": [5], "default_count": 5, "size": lambda n: (7.5, 2.7), "how": "fixed",
        "source": "USB Micro-B Spec", "kicad_fp": "Connector_USB:USB_Micro-B_Amphenol_10118194_Horizontal",
    },
    "rj45": {
        "label": "RJ45 8P8C", "part": "RJ45-8P8C", "rows": 1, "gauge": [22, 26], "wire": 6.5,
        "amps": 1.5, "volts": 57.0, "peak_amps": 1.5, "mohm": 20.0, "pitch": 1.27, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": [8], "default_count": 8, "size": lambda n: (16.0, 13.5), "how": "idc",
        "source": "IEEE 802.3 / IEC 60603-7", "kicad_fp": "Connector_RJ:RJ45_Hanrun_HR911105A_Horizontal",
    },
    "db9": {
        "label": "DE-9 / DB9", "part": "DE-9", "rows": 2, "gauge": [20, 26], "wire": 2.0,
        "amps": 5.0, "volts": 250.0, "peak_amps": 5.0, "mohm": 15.0, "pitch": 2.77, "ip": "IP20", "lock": "screw_clamp",
        "valid_counts": [9], "default_count": 9, "size": lambda n: (30.8, 12.6), "how": "solder",
        "source": "IEC 60807-2 / CiA 303-1", "kicad_fp": "Connector_Dsub:DSUB-9_Male_Horizontal_P2.77x2.84mm_EdgePinOffset4.94mm",
    },
    "sma": {
        "label": "SMA 50 Ohm RF", "part": "SMA-50", "rows": 1, "gauge": [18, 30], "wire": 5.0,
        "amps": 1.0, "volts": 335.0, "peak_amps": 1.0, "mohm": 3.0, "pitch": None, "ip": "IP67", "lock": "threaded",
        "valid_counts": [1, 2], "default_count": 2, "size": lambda n: (8.0, 8.0), "how": "crimp",
        "source": "MIL-STD-348 SMA", "kicad_fp": "Connector_Coaxial:SMA_Amphenol_132289_EdgeMount",
    },
    "u-fl": {
        "label": "U.FL / IPEX RF", "part": "U.FL-R-SMT-1", "rows": 1, "gauge": [30, 36], "wire": 1.37,
        "amps": 0.5, "volts": 60.0, "peak_amps": 0.5, "mohm": 20.0, "pitch": None, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2], "default_count": 2, "size": lambda n: (3.0, 3.0), "how": "fixed",
        "source": "Hirose U.FL data sheet", "kicad_fp": "Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical",
    },
    "mmcx": {
        "label": "MMCX 50 Ohm RF", "part": "MMCX-50", "rows": 1, "gauge": [24, 32], "wire": 2.8,
        "amps": 1.0, "volts": 170.0, "peak_amps": 1.0, "mohm": 5.0, "pitch": None, "ip": "IP20", "lock": "friction",
        "valid_counts": [1, 2], "default_count": 2, "size": lambda n: (4.5, 4.5), "how": "crimp",
        "source": "CECC 22340 MMCX", "kicad_fp": "Connector_Coaxial:MMCX_Molex_73415-1471_Vertical",
    },
    "bnc": {
        "label": "BNC Coaxial", "part": "BNC-50", "rows": 1, "gauge": [18, 28], "wire": 6.5,
        "amps": 1.0, "volts": 500.0, "peak_amps": 1.0, "mohm": 3.0, "pitch": None, "ip": "IP54", "lock": "bayonet",
        "valid_counts": [1, 2], "default_count": 2, "size": lambda n: (14.5, 14.5), "how": "crimp",
        "source": "IEC 61169-8 BNC", "kicad_fp": "Connector_Coaxial:BNC_Amphenol_B6252HB-NPP3G-50_Horizontal",
    },
    # --- Board-to-Board, Headers, Debug, FPC ---
    "pin-header-254": {
        "label": "2.54 mm Pin Header", "part": "Header-1x{n}-2.54", "rows": 1, "gauge": [22, 28], "wire": 1.6,
        "amps": 3.0, "volts": 250.0, "peak_amps": 3.0, "mohm": 20.0, "pitch": 2.54, "ip": "IP20", "lock": "friction",
        "valid_counts": list(range(1, 41)), "default_count": 4, "size": _row_size(2.54, 2.54, 2.54), "how": "crimp",
        "source": "Standard 2.54mm header", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
    },
    "pin-header-254-2r": {
        "label": "2.54 mm Dual-Row Header", "part": "Header-2x{n}-2.54", "rows": 2, "gauge": [22, 28], "wire": 1.6,
        "amps": 3.0, "volts": 250.0, "peak_amps": 3.0, "mohm": 20.0, "pitch": 2.54, "ip": "IP20", "lock": "friction",
        "valid_counts": list(range(4, 41, 2)), "default_count": 10, "size": _row_size(2.54, 2.54, 5.08, rows=2), "how": "idc",
        "source": "Standard 2.54mm dual-row header", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_2x05_P2.54mm_Vertical",
    },
    "pin-header-200": {
        "label": "2.00 mm Pin Header", "part": "Header-1x{n}-2.00", "rows": 1, "gauge": [24, 30], "wire": 1.3,
        "amps": 2.0, "volts": 250.0, "peak_amps": 2.0, "mohm": 20.0, "pitch": 2.0, "ip": "IP20", "lock": "friction",
        "valid_counts": list(range(2, 41)), "default_count": 4, "size": _row_size(2.0, 2.0, 2.0), "how": "crimp",
        "source": "Standard 2.00mm header", "kicad_fp": "Connector_PinHeader_2.00mm:PinHeader_1x04_P2.00mm_Vertical",
    },
    "pin-header-127": {
        "label": "1.27 mm Header", "part": "Header-1.27-{n}", "rows": 2, "gauge": [28, 32], "wire": 0.9,
        "amps": 1.0, "volts": 100.0, "peak_amps": 1.0, "mohm": 20.0, "pitch": 1.27, "ip": "IP20", "lock": "friction",
        "valid_counts": list(range(4, 41, 2)), "default_count": 10, "size": _row_size(1.27, 2.54, 3.4, rows=2), "how": "idc",
        "source": "Samtec FTSH 1.27mm", "kicad_fp": "Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical",
    },
    "swd-10": {
        "label": "ARM Cortex SWD 10-Pin", "part": "FTSH-105-01-L-DV-K", "rows": 2, "gauge": [28, 30], "wire": 0.8,
        "amps": 1.0, "volts": 100.0, "peak_amps": 1.0, "mohm": 20.0, "pitch": 1.27, "ip": "IP20", "lock": "friction",
        "valid_counts": [10], "default_count": 10, "size": lambda n: (12.7, 5.5), "how": "idc",
        "source": "ARM CoreSight 10-pin spec", "kicad_fp": "Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical_SMD",
    },
    "jtag-20": {
        "label": "ARM JTAG 20-Pin", "part": "IDC-2x10-2.54", "rows": 2, "gauge": [26, 28], "wire": 1.2,
        "amps": 1.0, "volts": 100.0, "peak_amps": 1.0, "mohm": 20.0, "pitch": 2.54, "ip": "IP20", "lock": "friction",
        "valid_counts": [20], "default_count": 20, "size": lambda n: (33.0, 9.0), "how": "idc",
        "source": "ARM JTAG 20-pin spec", "kicad_fp": "Connector_IDC:IDC-Header_2x10_P2.54mm_Vertical",
    },
    "dupont": {
        "label": "DuPont 2.54 mm", "part": "DUPONT-1x{n}", "rows": 1, "gauge": [22, 28], "wire": 1.6,
        "amps": 3.0, "amps_at": {22: 3.0, 24: 2.5, 26: 2.0, 28: 1.5}, "volts": 250.0, "peak_amps": 3.0, "mohm": 20.0,
        "pitch": 2.54, "ip": "IP20", "lock": "friction", "valid_counts": list(range(1, 21)),
        "default_count": 3, "size": _row_size(2.54, 2.54, 2.54), "how": "crimp",
        "source": "Amphenol Mini-PV / DuPont 2.54mm", "kicad_fp": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical",
    },
    "fpc-05": {
        "label": "FPC/FFC 0.5 mm", "part": "FH12-{n}S-0.5SH", "rows": 1, "gauge": [30, 36], "wire": 0.3,
        "amps": 0.5, "volts": 50.0, "peak_amps": 0.5, "mohm": 40.0, "pitch": 0.5, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": [4, 6, 8, 10, 12, 15, 16, 20, 22, 24, 30, 40, 50], "default_count": 15,
        "size": _row_size(0.5, 5.0, 2.0), "how": "fixed", "source": "Hirose FH12 0.5mm",
        "kicad_fp": "Connector_FFC-FPC:Hirose_FH12-15S-0.5SH_1x15-1MP_P0.50mm_Horizontal",
    },
    "fpc-10": {
        "label": "FPC/FFC 1.0 mm", "part": "FH12-{n}S-1SH", "rows": 1, "gauge": [28, 34], "wire": 0.3,
        "amps": 1.0, "volts": 50.0, "peak_amps": 1.0, "mohm": 30.0, "pitch": 1.0, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": [4, 6, 8, 10, 12, 15, 16, 20, 24, 30], "default_count": 10,
        "size": _row_size(1.0, 5.0, 2.5), "how": "fixed", "source": "Hirose FH12 1.0mm",
        "kicad_fp": "Connector_FFC-FPC:Hirose_FH12-10S-1SH_1x10-1MP_P1.00mm_Horizontal",
    },
    "hirose-df40": {
        "label": "Hirose DF40 0.4 mm", "part": "DF40C-{n}DS-0.4V", "rows": 2, "gauge": [34, 36], "wire": None,
        "amps": 0.3, "volts": 30.0, "peak_amps": 0.3, "mohm": 90.0, "pitch": 0.4, "ip": "IP20", "lock": "friction",
        "valid_counts": [20, 30, 40, 50, 60, 80, 100], "default_count": 100,
        "size": _row_size(0.4, 3.0, 3.38, rows=2), "how": "fixed", "source": "Hirose DF40 data sheet",
        "kicad_fp": "Connector_Hirose:Hirose_DF40C-100DS-0.4V_2x50_P0.40mm_Vertical",
    },
    "idc-box": {
        "label": "Shrouded IDC 2.54 mm", "part": "IDC-BOX-2x{n}", "rows": 2, "gauge": [26, 28], "wire": 1.2,
        "amps": 1.0, "volts": 250.0, "peak_amps": 3.0, "mohm": 20.0, "pitch": 2.54, "ip": "IP20", "lock": "positive_latch",
        "valid_counts": [6, 8, 10, 14, 16, 20, 26, 34, 40], "default_count": 10,
        "size": _row_size(2.54, 7.6, 8.8, rows=2), "how": "idc", "source": "3M/Amphenol IDC 2.54mm",
        "kicad_fp": "Connector_IDC:IDC-Header_2x05_P2.54mm_Vertical",
    },
    # --- Terminal Blocks, Lugs & Fuse Holders ---
    "phoenix-381": {
        "label": "Phoenix MC 3.81 mm", "part": "MC 1,5/{n}-ST-3,81", "rows": 1, "gauge": [16, 28], "wire": 2.5,
        "amps": 8.0, "volts": 160.0, "peak_amps": 8.0, "mohm": 5.0, "pitch": 3.81, "ip": "IP20", "lock": "screw_clamp",
        "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16], "default_count": 4,
        "size": _row_size(3.81, 4.6, 11.1), "how": "ferrule", "source": "Phoenix MC 3.81 data sheet",
        "kicad_fp": "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MC-1,5-4-G-3.81_1x04_P3.81mm_Horizontal",
    },
    "phoenix-508": {
        "label": "Phoenix MSTB 5.08 mm", "part": "MSTB 2,5/{n}-ST-5,08", "rows": 1, "gauge": [12, 24], "wire": 3.5,
        "amps": 12.0, "volts": 320.0, "peak_amps": 15.0, "mohm": 5.0, "pitch": 5.08, "ip": "IP20", "lock": "screw_clamp",
        "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16], "default_count": 2,
        "size": _row_size(5.08, 5.08, 15.0), "how": "ferrule", "source": "Phoenix MSTB 5.08 data sheet",
        "kicad_fp": "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MSTBA-2,5-2-G-5.08_1x02_P5.08mm_Horizontal",
    },
    "mkds-15": {
        "label": "Phoenix MKDS 1.5 (5.08 mm)", "part": "MKDS 1,5/{n}-5,08", "rows": 1, "gauge": [14, 26], "wire": 3.2,
        "amps": 15.0, "volts": 300.0, "peak_amps": 15.0, "mohm": 5.0, "pitch": 5.08, "ip": "IP20", "lock": "screw_clamp",
        "valid_counts": [2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 16], "default_count": 2,
        "size": _row_size(5.08, 5.08, 13.8), "how": "ferrule", "source": "Phoenix MKDS 1,5/..-5,08 data sheet",
        "kicad_fp": "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal",
    },
    "kf301": {
        "label": "Degson KF301 5.0 mm", "part": "KF301-{n}P", "rows": 1, "gauge": [14, 22], "wire": 3.2,
        "amps": 16.0, "volts": 300.0, "peak_amps": 16.0, "mohm": 10.0, "pitch": 5.0, "ip": "IP20", "lock": "screw_clamp",
        "valid_counts": [2, 3, 4, 5, 6, 8, 10, 12], "default_count": 2,
        "size": _row_size(5.0, 5.0, 10.0), "how": "ferrule", "source": "Degson KF301 data sheet",
        "kicad_fp": "TerminalBlock:TerminalBlock_bornier-2_P5.08mm",
    },
    "wago-221": {
        "label": "WAGO 221 Lever", "part": "221-41{n}", "rows": 1, "gauge": [12, 24], "wire": 4.5,
        "amps": 20.0, "volts": 450.0, "peak_amps": 32.0, "mohm": 3.0, "pitch": 5.5, "ip": "IP20", "lock": "lever",
        "valid_counts": [2, 3, 5], "default_count": 2, "size": lambda n: (5.5 * n + 2.0, 8.3), "how": "strip",
        "bare": True, "share": True, "source": "WAGO 221-41x data sheet",
        "kicad_fp": "TerminalBlock_WAGO:TerminalBlock_WAGO_221-412_1x02_P5.50mm",
    },
    "wago-221-612": {
        "label": "WAGO 221 Heavy 6mm²", "part": "221-61{n}", "rows": 1, "gauge": [10, 20], "wire": 6.0,
        "amps": 30.0, "volts": 450.0, "peak_amps": 41.0, "mohm": 2.0, "pitch": 7.5, "ip": "IP20", "lock": "lever",
        "valid_counts": [2, 3, 5], "default_count": 2, "size": lambda n: (7.5 * n + 3.0, 10.1), "how": "strip",
        "bare": True, "share": True, "source": "WAGO 221-61x data sheet",
        "kicad_fp": "TerminalBlock_WAGO:TerminalBlock_WAGO_221-612_1x02_P7.50mm",
    },
    "ring-lug-m4": {
        "label": "M4 Ring Lug", "part": "RING-M4", "rows": 1, "gauge": [10, 22], "wire": 5.5,
        "amps": 30.0, "volts": 600.0, "peak_amps": 50.0, "mohm": 0.5, "pitch": None, "ip": "IP20", "lock": "bolted",
        "valid_counts": [1], "default_count": 1, "size": lambda n: (8.0, 8.0), "how": "crimp", "bare": True, "share": True,
        "source": "UL 486A/B M4 Ring Lug", "kicad_fp": "MountingHole:MountingHole_4.3mm_M4_Pad",
    },
    "ring-lug-m6": {
        "label": "M6 Ring Lug", "part": "RING-M6", "rows": 1, "gauge": [4, 14], "wire": 10.0,
        "amps": 80.0, "volts": 600.0, "peak_amps": 150.0, "mohm": 0.25, "pitch": None, "ip": "IP20", "lock": "bolted",
        "valid_counts": [1], "default_count": 1, "size": lambda n: (12.0, 12.0), "how": "crimp", "bare": True, "share": True,
        "source": "UL 486A/B M6 Ring Lug", "kicad_fp": "MountingHole:MountingHole_6.4mm_M6_Pad",
    },
    "ring-lug-m8": {
        "label": "M8 Ring Lug", "part": "RING-M8", "rows": 1, "gauge": [0, 10], "wire": 16.0,
        "amps": 175.0, "volts": 600.0, "peak_amps": 350.0, "mohm": 0.15, "pitch": None, "ip": "IP20", "lock": "bolted",
        "valid_counts": [1], "default_count": 1, "size": lambda n: (16.0, 16.0), "how": "crimp", "bare": True, "share": True,
        "source": "UL 486A/B M8 Ring Lug", "kicad_fp": "MountingHole:MountingHole_8.4mm_M8_Pad",
    },
    "midi-fuse": {
        "label": "MIDI Bolt-Down Fuse", "part": "0498-MIDI", "rows": 1, "gauge": [4, 12], "wire": 10.0,
        "amps": 150.0, "volts": 58.0, "peak_amps": 200.0, "mohm": 1.0, "pitch": 30.0, "ip": "IP20", "lock": "bolted",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (41.0, 12.0), "how": "crimp",
        "source": "Littelfuse MIDI 498 data sheet", "kicad_fp": "Fuse:Fuseholder_Bolted_Littelfuse_MIDI",
    },
    "mega-fuse": {
        "label": "MEGA Bolt-Down Fuse", "part": "0298-MEGA", "rows": 1, "gauge": [0, 6], "wire": 16.0,
        "amps": 300.0, "volts": 70.0, "peak_amps": 500.0, "mohm": 0.4, "pitch": 50.8, "ip": "IP20", "lock": "bolted",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (68.6, 19.0), "how": "crimp",
        "source": "Littelfuse MEGA 298 data sheet", "kicad_fp": "Fuse:Fuseholder_Bolted_Littelfuse_MEGA",
    },
    "ato-blade": {
        "label": "ATO Blade Fuse", "part": "ATO-HOLDER", "rows": 1, "gauge": [10, 18], "wire": 4.5,
        "amps": 30.0, "volts": 58.0, "peak_amps": 40.0, "mohm": 3.0, "pitch": 10.9, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (19.1, 5.1), "how": "crimp",
        "source": "Littelfuse ATO 257/287 data sheet", "kicad_fp": "Fuse:Fuseholder_Blade_ATO_Keystone_3522",
    },
    "mini-blade": {
        "label": "MINI Blade Fuse", "part": "MINI-HOLDER", "rows": 1, "gauge": [12, 20], "wire": 3.5,
        "amps": 20.0, "volts": 58.0, "peak_amps": 30.0, "mohm": 4.0, "pitch": 7.4, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (10.9, 3.8), "how": "crimp",
        "source": "Littelfuse MINI 297 data sheet", "kicad_fp": "Fuse:Fuseholder_Blade_Mini_Keystone_3568",
    },
    "micro2-fuse": {
        "label": "MICRO2 Blade Fuse", "part": "MICRO2", "rows": 1, "gauge": [14, 22], "wire": 3.0,
        "amps": 20.0, "volts": 32.0, "peak_amps": 30.0, "mohm": 5.0, "pitch": 5.0, "ip": "IP20", "lock": "friction",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (9.1, 3.8), "how": "crimp",
        "source": "Littelfuse MICRO2 0327 data sheet", "kicad_fp": "Fuse:Fuseholder_Blade_Mini_Keystone_3568",
    },
    "fuse-5x20": {
        "label": "5x20 mm Cartridge Fuse", "part": "5x20mm-HOLDER", "rows": 1, "gauge": [16, 24], "wire": 3.0,
        "amps": 10.0, "volts": 250.0, "peak_amps": 15.0, "mohm": 15.0, "pitch": 22.5, "ip": "IP20", "lock": "spring_clip",
        "valid_counts": [2], "default_count": 2, "size": lambda n: (24.0, 8.5), "how": "fixed",
        "source": "IEC 60127-2 5x20mm", "kicad_fp": "Fuse:Fuseholder_Cylinder-5x20mm_Schurter_0031_8201_Horizontal_Open",
    },
    "penetrator-splice": {
        "label": "Sealed Penetrator Splice", "part": "SPLICE-IP68", "rows": 1, "gauge": [10, 24], "wire": 8.0,
        "amps": 30.0, "volts": 300.0, "peak_amps": 50.0, "mohm": 0.5, "pitch": None, "ip": "IP68", "lock": "none",
        "valid_counts": [1, 2, 3, 4], "default_count": 2, "size": None, "how": "crimp", "bare": True,
        "source": "TE DuraSeal IP68 Splice", "kicad_fp": "Connector_Wire:SolderWire-1.5sqmm_1x02_P4.0mm",
    },
    # --- Original Generic / Bare Terminations (100% Backwards-Compatible) ---
    "screw": {
        "label": "Barrier / screw terminal", "part": "", "rows": 1, "gauge": [8, 30], "amps": 30.0,
        "volts": 300.0, "peak_amps": 30.0, "mohm": 5.0, "pitch": 9.5, "ip": "IP20", "lock": "screw_clamp",
        "size": None, "how": "ferrule", "bare": True, "kicad_fp": "",
    },
    "stud": {
        "label": "Screw post, ring or fork", "part": "", "rows": 1, "gauge": [8, 22], "amps": 30.0,
        "volts": 600.0, "peak_amps": 50.0, "mohm": 0.5, "pitch": None, "ip": "IP20", "lock": "bolted",
        "size": lambda n: (8.0, 5.0), "how": "crimp", "bare": True, "share": True,
        "kicad_fp": "MountingHole:MountingHole_4.3mm_M4_Pad",
    },
    "spade": {
        "label": "6.3 mm spade", "part": "", "rows": 1, "gauge": [10, 22], "amps": 15.0,
        "volts": 300.0, "peak_amps": 20.0, "mohm": 2.0, "pitch": None, "ip": "IP20", "lock": "friction",
        "size": lambda n: (10.0, 7.0), "how": "crimp", "bare": True, "kicad_fp": "Connector:FASTON_6.35x0.81mm_Vertical",
    },
    "lever": {
        "label": "Lever connector", "part": "", "rows": 1, "gauge": [12, 24], "amps": 20.0,
        "volts": 450.0, "peak_amps": 32.0, "mohm": 3.0, "pitch": 5.5, "ip": "IP20", "lock": "lever",
        "size": None, "how": "strip", "bare": True, "share": True,
        "kicad_fp": "TerminalBlock_WAGO:TerminalBlock_WAGO_221-412_1x02_P5.50mm",
    },
    "solder": {
        "label": "Solder joint", "part": "", "rows": 1, "gauge": [10, 34], "amps": 30.0,
        "volts": 600.0, "peak_amps": 60.0, "mohm": 0.2, "pitch": None, "ip": "IP20", "lock": "none",
        "size": None, "how": "solder", "bare": True, "kicad_fp": "Connector_Wire:SolderWire-0.5sqmm_1x01_D0.9mm_OD2.1mm",
    },
    "lead": {
        "label": "Leads fixed to the part", "part": "", "rows": 1, "gauge": [8, 34], "amps": 30.0,
        "volts": 300.0, "peak_amps": 30.0, "mohm": 0.5, "pitch": None, "ip": "IP20", "lock": "none",
        "size": None, "how": "fixed", "bare": True, "kicad_fp": "",
    },
    "plug": {
        "label": "Plug", "part": "", "rows": 1, "gauge": [8, 34], "amps": 30.0,
        "volts": 250.0, "peak_amps": 30.0, "mohm": 10.0, "pitch": None, "ip": "IP20", "lock": "friction",
        "size": None, "how": "crimp", "kicad_fp": "",
    },
}

# Wire outer diameter over insulation (mm), from UL/MIL/SAE datasheet tables.
WIRES: Dict[str, Dict[int, float]] = {
    "ul3135": {8: 6.2, 10: 5.5, 12: 4.5, 14: 3.5, 16: 3.1, 18: 2.8, 20: 2.5, 22: 2.3, 24: 2.2, 26: 1.5, 28: 1.2, 30: 1.0},
    "ul1332": {14: 2.7, 16: 2.25, 18: 1.95, 20: 1.6, 22: 1.45, 24: 1.3, 26: 1.15, 28: 1.05, 30: 0.95},
    "ul1007": {14: 2.9, 16: 2.4, 18: 2.0, 20: 1.8, 22: 1.6, 24: 1.4, 26: 1.3, 28: 1.2, 30: 1.1},
    "ul1015": {8: 5.5, 10: 4.5, 12: 3.9, 14: 3.4, 16: 3.05, 18: 2.75, 20: 2.5, 22: 2.35, 24: 2.2, 26: 2.1},
    "ul1061": {16: 2.0, 18: 1.75, 20: 1.5, 22: 1.3, 24: 1.15, 26: 1.0, 28: 0.9, 30: 0.8},
    "ul1571": {22: 1.25, 24: 1.1, 26: 0.95, 28: 0.85, 30: 0.72, 32: 0.62},
    "ul3239": {12: 4.6, 14: 3.9, 16: 3.3, 18: 2.9, 20: 2.6, 22: 2.4, 24: 2.1, 26: 1.85, 28: 1.6},
    "m22759": {10: 3.8, 12: 3.05, 14: 2.5, 16: 2.0, 18: 1.75, 20: 1.48, 22: 1.22, 24: 1.04, 26: 0.89, 28: 0.76, 30: 0.66},
    "silicone": {8: 6.0, 10: 5.5, 12: 4.5, 14: 3.5, 16: 3.0, 18: 2.3, 20: 1.8, 22: 1.7, 24: 1.6, 26: 1.5, 28: 1.2},
    "txl": {8: 5.2, 10: 4.4, 12: 3.6, 14: 2.9, 16: 2.45, 18: 2.15, 20: 1.9, 22: 1.65},
    "gxl": {8: 5.6, 10: 4.7, 12: 4.0, 14: 3.2, 16: 2.75, 18: 2.45, 20: 2.15},
    "gpt": {8: 5.8, 10: 4.9, 12: 4.2, 14: 3.5, 16: 3.0, 18: 2.6, 20: 2.3},
}

# Conservative continuous chassis/harness ampacity (A) per copper AWG (AS50881 / NEC / chassis baseline).
WIRE_AMPACITY_A: Dict[int, float] = {
    0: 245.0, 1: 211.0, 2: 181.0, 3: 158.0, 4: 135.0, 5: 117.0, 6: 101.0, 7: 86.0,
    8: 73.0, 9: 63.0, 10: 55.0, 11: 47.0, 12: 41.0, 13: 36.0, 14: 32.0, 15: 26.5,
    16: 22.0, 17: 18.8, 18: 16.0, 19: 13.3, 20: 11.0, 21: 8.8, 22: 7.0, 23: 4.9,
    24: 3.5, 25: 2.8, 26: 2.2, 27: 1.75, 28: 1.4, 29: 1.1, 30: 0.86, 31: 0.67,
    32: 0.53, 33: 0.42, 34: 0.33, 35: 0.26, 36: 0.21,
}


def _amps_at_gauge(
    amps_at: Mapping[int, float],
    g: Optional[int],
    fallback: Optional[float],
) -> Optional[float]:
    """Return contact current rating (A) at AWG `g`, interpolating between neighboring gauge keys."""
    if g is None or not amps_at:
        return fallback
    if g in amps_at:
        return float(amps_at[g])
    ks = sorted(amps_at.keys())
    if g < ks[0]:
        return float(amps_at[ks[0]])
    if g > ks[-1]:
        return float(amps_at[ks[-1]])
    k_lo = max(k for k in ks if k < g)
    k_hi = min(k for k in ks if k > g)
    v_lo, v_hi = float(amps_at[k_lo]), float(amps_at[k_hi])
    frac = (g - k_lo) / (k_hi - k_lo)
    return round(v_lo + (v_hi - v_lo) * frac, 2)


def _wire_ampacity(g: Optional[int]) -> Optional[float]:
    """Return conservative continuous copper wire ampacity (A) for AWG `g` (interpolating if needed)."""
    if g is None:
        return None
    if g in WIRE_AMPACITY_A:
        return WIRE_AMPACITY_A[g]
    ks = sorted(WIRE_AMPACITY_A.keys())
    if g < ks[0]:
        return WIRE_AMPACITY_A[ks[0]]
    if g > ks[-1]:
        # Scale down ~0.794x per +1 AWG beyond 36 AWG
        return round(WIRE_AMPACITY_A[ks[-1]] * (0.7943 ** (g - ks[-1])), 3)
    k_lo = max(k for k in ks if k < g)
    k_hi = min(k for k in ks if k > g)
    v_lo, v_hi = WIRE_AMPACITY_A[k_lo], WIRE_AMPACITY_A[k_hi]
    frac = (g - k_lo) / (k_hi - k_lo)
    return round(v_lo + (v_hi - v_lo) * frac, 2)

# Standard metric cross-section (mm^2) -> nearest AWG gauge.
_METRIC_MM2_AWG: Tuple[Tuple[float, int], ...] = (
    (0.05, 30), (0.08, 28), (0.14, 26), (0.20, 24), (0.25, 24), (0.34, 22),
    (0.50, 20), (0.75, 18), (1.00, 18), (1.50, 16), (2.50, 14), (4.00, 12),
    (6.00, 10), (10.0, 8), (16.0, 6), (25.0, 4), (35.0, 2), (50.0, 0),
)

_LOGIC_SUFFIX_RE = re.compile(
    r"(?:^|[_\-\s])(en|enable|pg|pgood|sense|sns|fb|det|ok|flt|fault|int|rst|reset|cs|sck|clk|sda|scl|tx|rx|pwm|step|dir|sw|ctrl|mon|adc|stat|led|sig|signal|alert|n?fault|ready|rdy)(?:$|[_\-\s\d])",
    re.I,
)
_ISO_GND_RE = re.compile(r"(?:^|[_\-\s])(gnd[_\-]?iso|iso[_\-]?gnd|gnd[_\-]?2|isolated[_\-]?gnd)(?:$|[_\-\s])", re.I)
_GND_RE = re.compile(
    r"^(?:[apdscmb]?gnd[a-z0-9_]*|gnd|0\s*v|0v0|ground|dc-|exc-|v-|vss|com|rtn|return|bat-|batt-|pack-)(?:$|[_\-\s])",
    re.I,
)
_EARTH_RE = re.compile(r"^(?:pe|earth|fg|chassis[_\-]?gnd|frame[_\-]?gnd)\b", re.I)
_AC_LINE_RE = re.compile(r"^(?:ac[_\-\s]+(?:l|line|hot)|mains[_\-\s]*(?:l|line|hot)|line|hot|l[123])\b", re.I)
_AC_NEUTRAL_RE = re.compile(r"^(?:ac[_\-\s]+(?:n|neutral)|mains[_\-\s]*(?:n|neutral)|neutral)\b", re.I)
_VOLT_SHORTHAND_RE = re.compile(r"(?:^|[_\-\s])([+\-])?\s*(\d{1,3})v(\d{1,2})(?:$|[_\-\s])", re.I)
_VOLT_DECIMAL_RE = re.compile(r"(?:^|[_\-\s])([+\-])?\s*(\d{1,3}(?:\.\d+)?)\s*v(?:dc|ac)?(?:$|[_\-\s])", re.I)
_NAMED_RAIL_RE = (
    (re.compile(r"^(?:vbat|vbatt|batt?\+|pack\+|b\+)\b", re.I), "vbat"),
    (re.compile(r"^vbus\b", re.I), "vbus"),
    (re.compile(r"^vin\b", re.I), "vin"),
    (re.compile(r"^vsys\b", re.I), "vsys"),
    (re.compile(r"^vmot\b", re.I), "vmot"),
    (re.compile(r"^vcc\b", re.I), "vcc"),
    (re.compile(r"^vdd\b", re.I), "vdd"),
)


def _fmt_volts(sign: str, val: float) -> str:
    if abs(val) < 1e-9:
        return "0 V"
    num = f"{val:g}"
    prefix = "-" if sign == "-" else "+"
    return f"{prefix}{num} V"


def rail(signal: str) -> str:
    """The canonical supply rail a signal belongs to, or empty string for a data/control line."""
    s = str(signal or "").strip()
    if not s:
        return ""
    sl = s.lower()

    # Reject logic/control/sense/bus lines before power-rail matching (e.g. 5V_EN, 24V_SENSE, SDA, SCL, STEP, DIR)
    if _LOGIC_SUFFIX_RE.search(sl):
        return ""

    if _ISO_GND_RE.search(sl):
        return "0 V (isolated)"
    if _EARTH_RE.search(sl):
        return "earth"
    if _GND_RE.search(sl):
        return "0 V"
    if _AC_LINE_RE.search(sl):
        return "line"
    if _AC_NEUTRAL_RE.search(sl):
        return "neutral"

    # Match shorthand voltages like 3V3, +3V3, -3V3, 5V0, VCC_3V3, VDD_1V8
    m_short = _VOLT_SHORTHAND_RE.search(sl)
    if m_short:
        sign = m_short.group(1) or "+"
        val = float(f"{m_short.group(2)}.{m_short.group(3)}")
        return _fmt_volts(sign, val)

    # Match decimal/integer voltages like 3.3V, +5.0V, -12V, 24V, VCC_24V
    m_dec = _VOLT_DECIMAL_RE.search(sl)
    if m_dec:
        sign = m_dec.group(1) or "+"
        val = float(m_dec.group(2))
        return _fmt_volts(sign, val)

    # Match named power rails without explicit voltage number (VBAT, VBUS, VIN, VCC, VDD, VSYS, VMOT)
    for rx, canonical in _NAMED_RAIL_RE:
        if rx.search(sl):
            return canonical

    return ""


def _resolve_family(name: str) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """Find a family definition and optional explicit pin count from `name`."""
    if name in FAMILIES:
        f = FAMILIES[name]
        return f, int(f.get("default_count") or 1)

    m = re.fullmatch(r"(.+?)-(\d+)", name)
    if m:
        base, cnt = m.group(1), int(m.group(2))
        if base in FAMILIES:
            return FAMILIES[base], cnt
        # Also allow underscored alias lookup (e.g. jst_xh-4, microfit-4)
        norm_base = base.replace("_", "-")
        if norm_base in FAMILIES:
            return FAMILIES[norm_base], cnt

    norm_name = name.replace("_", "-")
    if norm_name in FAMILIES:
        f = FAMILIES[norm_name]
        return f, int(f.get("default_count") or 1)

    # Fallback: resolve against YAML electronics_lib catalog if installed
    try:
        from env_core.electronics_lib import resolve_connector

        rec = resolve_connector(name)
        if rec:
            cnt = int(rec.get("requested_pins") or rec.get("default_pins") or (rec.get("pin_counts") or [1])[0])
            size_val = rec.get("size_mm")
            syn: Dict[str, Any] = {
                "label": rec.get("label") or name,
                "part": rec.get("part_pattern") or "",
                "rows": int(rec.get("rows") or 1),
                "gauge": [int(rec["awg_min"]), int(rec["awg_max"])] if rec.get("awg_min") is not None and rec.get("awg_max") is not None else [8, 34],
                "wire": rec.get("wire_od_max_mm"),
                "amps": rec.get("rated_current_a"),
                "amps_at": {int(k): float(v) for k, v in (rec.get("amps_by_awg") or {}).items()},
                "volts": rec.get("rated_voltage_v"),
                "peak_amps": rec.get("peak_current_a"),
                "mohm": rec.get("contact_resistance_mohm"),
                "pitch": rec.get("pitch_mm"),
                "ip": rec.get("ip_rating") or "IP20",
                "lock": rec.get("locking") or "friction",
                "valid_counts": rec.get("pin_counts"),
                "default_count": int(rec.get("default_pins") or cnt),
                "size": tuple(size_val) if isinstance(size_val, list) and len(size_val) == 2 else None,
                "how": rec.get("termination") or "crimp",
                "source": rec.get("source") or "",
                "kicad_fp": rec.get("kicad_footprint_hint") or "",
            }
            return syn, cnt
    except Exception:
        pass
    return None, None


def kind(name: str, extra: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """A connector type by name, such as jst-xh-4 or xt60. Projects can add their own or correct one."""
    own = extra.get(name) if isinstance(extra.get(name), dict) else {}
    f, parsed_n = _resolve_family(name)
    if not f and not own:
        return None

    m = re.fullmatch(r"(.+?)-(\d+)", name)
    if own.get("count") is not None:
        n = int(own["count"])
    elif parsed_n is not None:
        n = parsed_n
    elif m:
        n = int(m.group(2))
    else:
        n = 1

    if not 0 < n <= 200:
        return None

    if f and not own.get("count"):
        valid = f.get("valid_counts")
        if valid is not None and n not in valid:
            return None
        if f.get("rows") == 2 and valid is None and n % 2 != 0:
            return None

    f = f or {
        "label": name, "part": "", "rows": 1, "gauge": [8, 34], "amps": None, "size": None,
        "how": "crimp", "volts": None, "peak_amps": None, "mohm": None, "ip": "IP20",
        "lock": "", "pitch": None, "kicad_fp": "",
    }
    size = f["size"](n) if callable(f["size"]) else f["size"]

    derate_fn = f.get("derate_by_count")
    derate = float(derate_fn(n)) if callable(derate_fn) else 1.0
    base_amps = round(float(f["amps"]) * derate, 1) if f.get("amps") is not None else None
    amps_at = {
        int(k): round(float(v) * derate, 1)
        for k, v in (f.get("amps_at") or {}).items()
    }

    part_tmpl = f.get("part") or ""
    part_str = part_tmpl.format(n=n) if part_tmpl and "{n" in part_tmpl else part_tmpl

    out: Dict[str, Any] = {
        "type": name,
        "label": f["label"],
        "part": part_str,
        "rows": f["rows"],
        "count": n,
        "gauge": f["gauge"],
        "wire": f.get("wire"),
        "amps": base_amps,
        "amps_at": amps_at,
        "volts": f.get("volts"),
        "peak_amps": f.get("peak_amps"),
        "mohm": f.get("mohm"),
        "ip": f.get("ip", "IP20"),
        "lock": f.get("lock", ""),
        "pitch": f.get("pitch"),
        "kicad_fp": f.get("kicad_fp", ""),
        "size": [round(x, 1) for x in size] if size else None,
        "how": f["how"],
        "mark": f.get("mark", ""),
        "bare": f.get("bare", False),
        "share": f.get("share", False),
        "source": f.get("source", ""),
        "latch": "",
    }
    override_keys = (
        "label", "part", "rows", "gauge", "wire", "amps", "amps_at", "size", "how",
        "mark", "latch", "source", "bare", "share", "volts", "peak_amps", "mohm",
        "ip", "lock", "pitch", "kicad_fp",
    )
    for k in override_keys:
        if k in own:
            out[k] = own[k]
    out["art"] = art(own.get("art"))
    return out


FILLS = ("white", "black", "yellow", "green", "gray", "metal", "dark", "body", "red", "blue", "orange", "natural", "clear")


def art(v: Any) -> Optional[Dict[str, Any]]:
    """A plug drawing from a project: plain shapes only, or nothing if it can't be drawn."""
    num = lambda q: type(q) in (int, float) and abs(q) < 500  # noqa: E731
    two = lambda q: isinstance(q, list) and len(q) == 2 and all(num(x) for x in q)  # noqa: E731
    if not isinstance(v, dict) or not two(v.get("size")) or min(v["size"]) <= 0 or not isinstance(v.get("pins"), dict) or not isinstance(v.get("shapes"), list):
        return None
    pins = {str(k)[:8]: q for k, q in v["pins"].items() if two(q)}
    shapes = []
    for q in v["shapes"][:80]:
        if not isinstance(q, dict) or q.get("fill", "body") not in FILLS:
            return None
        row: Dict[str, Any] = {"fill": q.get("fill", "body")}
        if isinstance(q.get("d"), str) and re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz0-9 .,+\-eE]{3,2000}", q["d"]):
            row["d"] = q["d"]
        elif two(q.get("at")) and num(q.get("r")) and q["r"] > 0:
            row.update(at=q["at"], r=q["r"])
        elif two(q.get("at")) and two(q.get("size")) and min(q["size"]) > 0:
            row.update(at=q["at"], size=q["size"], round=q["round"] if num(q.get("round")) else 0)
        else:
            return None
        shapes.append(row)
    return {"size": v["size"], "pin": v["pin"] if num(v.get("pin")) and v["pin"] > 0 else 2.0, "pins": pins, "shapes": shapes} if pins and shapes else None


def parse(s: Any) -> Optional[Tuple[str, List[str], str]]:
    """device.PORT.pin, where PORT may be A|B"""
    p = str(s or "").split(".")
    return (p[0], [x for x in p[1].split("|") if x], p[2]) if len(p) == 3 and all(p) else None


def awg(v: Any) -> Optional[int]:
    """Parse AWG wire gauge from int, bare numeric string, '18 AWG'/'18g', or metric '0.75 mm2'."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if 0 <= v <= 40 else None
    if isinstance(v, float) and v.is_integer():
        iv = int(v)
        return iv if 0 <= iv <= 40 else None
    s = str(v).strip()
    if not s:
        return None
    m = re.search(r"(\d{1,2})\s*(?:awg|g\b)", s, re.I)
    if m:
        return int(m.group(1))
    m_bare = re.fullmatch(r"(\d{1,2})", s)
    if m_bare:
        iv = int(m_bare.group(1))
        return iv if 0 <= iv <= 40 else None
    m_mm2 = re.search(r"(\d+(?:\.\d+)?)\s*(?:mm\s*(?:\^?2|²)|sqmm)", s, re.I)
    if m_mm2:
        area = float(m_mm2.group(1))
        if area > 0:
            best = min(_METRIC_MM2_AWG, key=lambda pair: abs(pair[0] - area))
            return best[1]
    return None


def _wire_style_key(spec: str) -> Optional[str]:
    s = str(spec or "").strip().lower()
    if not s:
        return None
    m_ul = re.search(r"ul\s*-?\s*(\d{4,5})", s)
    if m_ul:
        k = f"ul{m_ul.group(1)}"
        if k in WIRES:
            return k
    if re.search(r"\b(?:mil[- ]?w[- ]?22759|m22759|tefzel|etfe)\b", s):
        return "m22759"
    if re.search(r"\btxl\b", s):
        return "txl"
    if re.search(r"\bgxl\b", s):
        return "gxl"
    if re.search(r"\bgpt\b", s):
        return "gpt"
    if re.search(r"\bfep\b", s):
        return "ul1332"
    if re.search(r"\bsilicone\b", s):
        return "silicone"
    return None


def thick(h: Mapping[str, Any], w: Mapping[str, Any], g: Optional[int]) -> Optional[float]:
    """Wire thickness over the insulation: what the project says, or a typical value for that wire style."""
    for q in (w.get("od"), h.get("od")):
        if type(q) in (int, float):
            return float(q)
    if g is None:
        return None
    style = _wire_style_key(str(w.get("wire") or h.get("wire") or ""))
    return WIRES.get(style, {}).get(g) if style else None


def devices(raw: Any, extra: Mapping[str, Any], bad: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for d, v in (raw if isinstance(raw, dict) else {}).items():
        if not isinstance(v, dict):
            bad.append(f"{d}: a device needs ports")
            continue
        ports = {}
        for p, q in (v.get("ports") if isinstance(v.get("ports"), dict) else {}).items():
            q = q if isinstance(q, dict) else {}
            t = kind(str(q.get("type") or ""), extra)
            if t is None:
                bad.append(f"{d}.{p}: there is no connector type called {q.get('type') or 'nothing'}")
                t = kind("plug-" + str(max(1, len(q.get("pins") or {}))), {})
            assert t is not None
            pins = {str(k): str(s)[:60] for k, s in (q.get("pins") if isinstance(q.get("pins"), dict) else {}).items()}
            for k in pins:
                if k.isdigit() and (int(k) < 1 or int(k) > t["count"]):
                    bad.append(f"{d}.{p}: pin {k} doesn't exist on a {t['label']} with {t['count']}")
            ports[str(p)] = {
                **t,
                "name": str(q.get("label") or p)[:60],
                "pins": pins,
                "leave": [str(x) for x in q.get("leave") or []] if isinstance(q.get("leave"), list) else [],
                "confirm": str(q.get("confirm") or "")[:200],
            }
        out[str(d)] = {"label": str(v.get("label") or d)[:60], "ports": ports}
    return out


def check(
    h: Dict[str, Any],
    devs: Mapping[str, Any],
    *,
    seen: Optional[Dict[Tuple[str, str, str], str]] = None,
) -> None:
    """Add the plugs on each end of one harness, and what is wrong with it.

    Pass a shared `seen` dict across multiple harnesses to catch cross-harness pin collisions.
    """
    say: List[Dict[str, str]] = []
    plugs: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    local_seen: Dict[Tuple[str, str, str, str], str] = {}
    base = awg(h.get("gauge"))
    open_ends = 0
    done = set()

    def note(level: str, text: str) -> None:
        if text not in done:
            done.add(text)
            say.append({"level": level, "text": text})

    for w in h.get("pins") or []:
        g = awg(w.get("gauge"))
        if g is None:
            g = base
        amps = w["amps"] if w.get("amps") is not None else h.get("amps")
        rails = []
        for e in ("a", "b"):
            if not w.get(e):
                open_ends += 1
                continue
            p = parse(w[e])
            dev = devs.get(p[0]) if p else None
            ports = [(n, dev["ports"][n]) for n in p[1] if n in dev["ports"]] if dev and p else []
            if not p or not dev or len(ports) != len(p[1]):
                note("fail", f"{w[e]} isn't a port in the drawing")
                continue
            n, t = ports[0]
            pin = p[2]
            if len({x[1]["type"] for x in ports}) > 1:
                note("fail", f"{'|'.join(p[1])} are different connectors, so one plug can't fit both")
            if pin.isdigit() and (int(pin) < 1 or int(pin) > t["count"]):
                note("fail", f"{w[e]}: {t['label']} has only {t['count']} pins (pin {pin} is out of range)")
                continue
            key = (e, p[0], "|".join(p[1]))
            pl = plugs.setdefault(
                key,
                {
                    "end": e,
                    "device": p[0],
                    "on": dev["label"],
                    "ports": p[1],
                    "name": " or ".join(x[1]["name"] for x in ports),
                    **{
                        k: t[k]
                        for k in (
                            "type", "label", "part", "rows", "count", "size", "how", "mark",
                            "bare", "latch", "source", "confirm", "art",
                            "volts", "peak_amps", "mohm", "ip", "lock", "pitch", "kicad_fp",
                        )
                        if k in t
                    },
                    "pins": {},
                    "leave": t["leave"],
                    "signals": t["pins"],
                },
            )
            if pin in t["leave"]:
                note("fail", f"{t['name']} pin {pin} ({t['pins'].get(pin, 'no signal given')}) must stay empty, but has a {w.get('color') or ''} wire")

            twice = local_seen.get((*key, pin))
            if twice and not t["share"] and not w.get("pair"):
                note("fail", f"{t['name']} pin {pin} has two wires, {twice} and {w.get('color') or 'another'}. If they share one contact, set pair: true on both")
            local_seen[(*key, pin)] = str(w.get("color") or "a wire")

            if seen is not None:
                for pname in p[1]:
                    gkey = (p[0], pname, pin)
                    other = seen.get(gkey)
                    hid = str(h.get("id") or "another harness")
                    if other and other != hid and not t["share"] and not w.get("pair"):
                        note("fail", f"{t['name']} pin {pin} is already used by {other} (cross-harness pin collision)")
                    seen[gkey] = hid

            pl["pins"].setdefault(pin, []).append({"color": w.get("color", ""), "signal": t["pins"].get(pin, "")})
            if pin not in t["pins"]:
                note("warn", f"{t['name']} pin {pin} has no signal written down")
            rails.append((rail(t["pins"].get(pin, "")), t["pins"].get(pin, ""), f"{t['name']} pin {pin}"))
            if g is not None and not t["gauge"][0] <= g <= t["gauge"][1]:
                note("fail", f"{g} AWG wire doesn't suit {t['label']}{' (' + t['part'] + ')' if t['part'] else ''} at {dev['label']}. It takes {t['gauge'][1]} to {t['gauge'][0]} AWG")
            od = thick(h, w, g)
            if od and t.get("wire") and od > t["wire"] + 0.02:
                note("fail", f"The wire is about {od:g} mm thick with its insulation, and {t['label']} at {dev['label']} holds {t['wire']:g} mm at most. Use a thin-wall wire, such as UL1332")
            top = _amps_at_gauge(t["amps_at"], g, t["amps"])
            if amps is not None and amps > 0 and top and amps > top:
                note("fail", f"{amps:g} A is over the {top:g} A limit of {t['label']} at {dev['label']}")
            elif amps is not None and amps > 0 and top and amps > 0.95 * top:
                note("warn", f"{amps:g} A is right at the {top:g} A limit of {t['label']} at {dev['label']}")

            # Check wire conductor ampacity alongside connector rating
            wire_max = _wire_ampacity(g)
            if amps is not None and amps > 0 and wire_max:
                if amps > wire_max:
                    note("fail", f"{amps:g} A exceeds the {wire_max:g} A continuous ampacity of {g} AWG copper wire")
                elif amps > 0.90 * wire_max:
                    note("warn", f"{amps:g} A is near the {wire_max:g} A continuous limit of {g} AWG copper wire")

        if len(rails) == 2 and rails[0][0] and rails[1][0] and rails[0][0] != rails[1][0]:
            note("fail", f"{'The ' + w['color'] if w.get('color') else 'A'} wire joins {rails[0][1]} ({rails[0][2]}) to {rails[1][1]} ({rails[1][2]})")
    if open_ends:
        note("warn", f"{open_ends} wire {'end has' if open_ends == 1 else 'ends have'} no pin given")
    if h.get("type") != "hose" and not h.get("pins"):
        note("warn", "No pins are written down")
    for pl in plugs.values():
        if pl["confirm"]:
            note("warn", f"{pl['name']}: {pl['confirm']}")
    for pl in plugs.values():
        flat_pins: List[Dict[str, Any]] = []
        for k, entries in sorted(
            pl["pins"].items(),
            key=lambda q: (not q[0].isdigit(), int(q[0]) if q[0].isdigit() else 0, q[0]),
        ):
            for entry in entries:
                flat_pins.append({"n": k, **entry})
        pl["pins"] = flat_pins
    h["plugs"] = list(plugs.values())
    h["checks"] = sorted(say, key=lambda s: {"fail": 0, "warn": 1}.get(s["level"], 2))


def bom_rollup(harnesses_list: List[Mapping[str, Any]], *, terminal_spare_ratio: float = 0.20) -> Dict[str, Any]:
    """Compute a connector housing & crimp-terminal BOM rollup from checked harnesses."""
    housings: Dict[Tuple[str, str], Dict[str, Any]] = {}
    terminals: Dict[str, int] = {}
    for h in harnesses_list:
        for pl in h.get("plugs") or []:
            if pl.get("bare"):
                continue
            key = (str(pl.get("type") or ""), str(pl.get("part") or ""))
            row = housings.setdefault(
                key,
                {
                    "type": pl.get("type", ""),
                    "label": pl.get("label", ""),
                    "part": pl.get("part", ""),
                    "how": pl.get("how", ""),
                    "qty": 0,
                    "contacts_used": 0,
                },
            )
            row["qty"] += 1
            used = len(pl.get("pins") or [])
            row["contacts_used"] += used
            if pl.get("how") == "crimp" and used > 0:
                tkey = f"{pl.get('label', '')} crimp terminal"
                terminals[tkey] = terminals.get(tkey, 0) + used
    terminal_rows = [
        {"item": k, "used": v, "order_qty": int(math.ceil(v * (1.0 + terminal_spare_ratio)))}
        for k, v in sorted(terminals.items())
    ]
    return {"housings": list(housings.values()), "terminals": terminal_rows}


__all__ = [
    "FAMILIES",
    "FILLS",
    "WIRES",
    "WIRE_AMPACITY_A",
    "art",
    "awg",
    "bom_rollup",
    "check",
    "devices",
    "kind",
    "parse",
    "rail",
    "thick",
]
