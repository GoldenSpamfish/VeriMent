"""Zero-Dependency Pure-Python QR Code Matrix & SVG Generator (`env_core.qr_svg`).

Implements ISO/IEC 18004 Byte-mode QR Codes (Versions 1-6, Error Correction Level L)
so local Wi-Fi URLs can be rendered as crisp, monochrome SVG QR codes without external libraries.
"""

from __future__ import annotations

from typing import List, Tuple

# (version, total_codewords, data_codewords, ec_codewords_per_block, num_blocks, alignment_centers)
_VERSION_SPECS: List[Tuple[int, int, int, int, int, Tuple[int, ...]]] = [
    (1, 26, 19, 7, 1, ()),
    (2, 44, 34, 10, 1, (6, 18)),
    (3, 70, 55, 15, 1, (6, 22)),
    (4, 100, 80, 20, 1, (6, 26)),
    (5, 134, 108, 26, 1, (6, 30)),
    (6, 172, 136, 18, 2, (6, 34)),
]

# Precompute GF(256) log / antilog tables using primitive polynomial 0x11D (285).
_GF_EXP: List[int] = [0] * 512
_GF_LOG: List[int] = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        nxt = [0] * (len(poly) + 1)
        for j, p in enumerate(poly):
            for k, f in enumerate(factor):
                nxt[j + k] ^= _gf_mul(p, f)
        poly = nxt
    return poly


def _rs_remainder(data: List[int], ec_count: int) -> List[int]:
    gen = _rs_generator(ec_count)
    res = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data) :]


def _select_version(byte_len: int) -> Tuple[int, int, int, int, int, Tuple[int, ...]]:
    for spec in _VERSION_SPECS:
        # 4-bit mode + 8-bit char count (versions 1..9) = 12 bits overhead, 4-bit terminator -> fits if 2 + byte_len <= data_codewords
        if 2 + byte_len <= spec[2]:
            return spec
    raise ValueError(f"Payload length {byte_len} bytes exceeds supported QR Versions 1-6 ECC-L capacity (134 bytes).")


def _build_codewords(payload: bytes) -> Tuple[int, Tuple[int, ...], List[int]]:
    ver, _tot_cw, data_cw, ec_cw_per_blk, num_blks, align = _select_version(len(payload))
    bits: List[int] = []

    def _push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    _push(0b0100, 4)  # Byte mode
    _push(len(payload), 8)
    for b in payload:
        _push(b, 8)

    cap_bits = data_cw * 8
    term = min(4, cap_bits - len(bits))
    _push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes = [0] * (len(bits) // 8)
    for i, bit in enumerate(bits):
        data_bytes[i // 8] = (data_bytes[i // 8] << 1) | bit

    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(data_bytes) < data_cw:
        data_bytes.append(pad_cycle[idx % 2])
        idx += 1

    # Split into equal blocks (Versions 1..6 ECC-L all have equal block sizes)
    blk_size = data_cw // num_blks
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    for b in range(num_blks):
        blk = data_bytes[b * blk_size : (b + 1) * blk_size]
        data_blocks.append(blk)
        ec_blocks.append(_rs_remainder(blk, ec_cw_per_blk))

    final_bytes: List[int] = []
    for i in range(blk_size):
        for blk in data_blocks:
            final_bytes.append(blk[i])
    for i in range(ec_cw_per_blk):
        for ec in ec_blocks:
            final_bytes.append(ec[i])
    return ver, align, final_bytes


def _place_function_patterns(size: int, align_centers: Tuple[int, ...]) -> Tuple[List[List[int]], List[List[bool]]]:
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def _set(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            reserved[r][c] = True

    def _finder(top: int, left: int) -> None:
        for r in range(-1, 8):
            for c in range(-1, 8):
                rr, cc = top + r, left + c
                if not (0 <= rr < size and 0 <= cc < size):
                    continue
                if r in (-1, 7) or c in (-1, 7):
                    _set(rr, cc, 0)
                elif r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4):
                    _set(rr, cc, 1)
                else:
                    _set(rr, cc, 0)

    _finder(0, 0)
    _finder(0, size - 7)
    _finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        bit = 1 if (i % 2 == 0) else 0
        _set(6, i, bit)
        _set(i, 6, bit)

    # Alignment patterns
    for cr in align_centers:
        for cc in align_centers:
            if (cr <= 8 and cc <= 8) or (cr <= 8 and cc >= size - 9) or (cr >= size - 9 and cc <= 8):
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    val = 1 if (max(abs(r), abs(c)) in (0, 2)) else 0
                    _set(cr + r, cc + c, val)

    # Dark module
    _set(size - 8, 8, 1)

    # Reserve format info cells (15 bits mirrored)
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    return grid, reserved


def _apply_format_bits(grid: List[List[int]], size: int, mask_id: int) -> None:
    # ECC Level L format indicator is 0b01 -> 5-bit data = (0b01 << 3) | mask_id
    data = (0b01 << 3) | (mask_id & 0x07)
    rem = data << 10
    gen = 0b10100110111
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 10)
    fmt = ((data << 10) | rem) ^ 0b101010000010010

    # Bit 14 (MSB) -> (8,0)..(8,5), (8,7), (8,8), (7,8), (5,8)..(0,8)
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for bit_idx in range(15):
        bit = (fmt >> (14 - bit_idx)) & 1
        ra, ca = coords_a[bit_idx]
        rb, cb = coords_b[bit_idx]
        grid[ra][ca] = bit
        grid[rb][cb] = bit


def _mask_fn(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty_score(grid: List[List[int]]) -> int:
    n = len(grid)
    score = 0
    # Rule 1: 5+ consecutive same color in row/col
    for r in range(n):
        run = 1
        for c in range(1, n):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(n):
        run = 1
        for r in range(1, n):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    # Rule 2: 2x2 same-color blocks
    for r in range(n - 1):
        for c in range(n - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    # Rule 4: dark ratio vs 50%
    dark = sum(sum(row) for row in grid)
    pct = (dark * 100) // (n * n)
    score += min(abs(pct - 50) // 5, 10) * 10
    return score


def encode_qr_matrix(text: str) -> List[List[bool]]:
    """Encode UTF-8 text into a boolean QR matrix (True = dark module)."""
    payload = text.encode("utf-8")
    ver, align, codewords = _build_codewords(payload)
    size = 17 + 4 * ver
    base_grid, reserved = _place_function_patterns(size, align)

    # Place data bits in zig-zag columns skipping vertical timing column 6
    data_bits: List[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            data_bits.append((cw >> shift) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not reserved[r][c]:
                    b = data_bits[bit_idx] if bit_idx < len(data_bits) else 0
                    base_grid[r][c] = b
                    bit_idx += 1
        upward = not upward
        col -= 2

    best_grid: List[List[int]] | None = None
    best_score = 10**9
    for mask_id in range(8):
        cand = [list(row) for row in base_grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_fn(mask_id, r, c):
                    cand[r][c] ^= 1
        _apply_format_bits(cand, size, mask_id)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    assert best_grid is not None
    return [[bool(cell) for cell in row] for row in best_grid]


def render_qr_svg(text: str, *, box_size: int = 6, border: int = 4, dark: str = "#111113", light: str = "#ffffff") -> str:
    """Render a crisp, quiet-zone-padded SVG QR code for any URL or short string."""
    matrix = encode_qr_matrix(text)
    n = len(matrix)
    dim = (n + 2 * border) * box_size
    rects: List[str] = []
    for r, row in enumerate(matrix):
        for c, on in enumerate(row):
            if on:
                x = (c + border) * box_size
                y = (r + border) * box_size
                rects.append(f'<rect x="{x}" y="{y}" width="{box_size}" height="{box_size}"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges" role="img" aria-label="QR code">'
        f'<rect width="{dim}" height="{dim}" fill="{light}"/>'
        f'<g fill="{dark}">{"".join(rects)}</g>'
        f"</svg>"
    )
