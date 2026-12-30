"""
Coaching Management Portal — Pure-Python ISO/IEC 18004 QR Code Generator (`core/qr_generator.py`)
Zero external dependencies. Produces:
  - `build_qr_matrix(text)` for crisp vector QR rendering inside A4 PDFs
  - `generate_qr_svg(text, size_px)` for inline HTML/SVG rendering on Admit Cards & Web
Supports Version 1..6 ECC-L payloads up to 134 bytes (sufficient for full verification URLs).
"""

from __future__ import annotations

from typing import List, Tuple

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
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
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, c in enumerate(poly):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, root)
        poly = nxt
    return poly


def _rs_remainder(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data):]


# Version -> (size, data_codewords_L, ec_codewords_L, align_centers)
_VERSION_SPECS: List[Tuple[int, int, int, int, Tuple[int, ...]]] = [
    (1, 21, 19, 7, ()),
    (2, 25, 34, 10, (6, 18)),
    (3, 29, 55, 15, (6, 22)),
    (4, 33, 80, 20, (6, 26)),
    (5, 37, 108, 26, (6, 30)),
    (6, 41, 136, 36, (6, 34)),
]

_FORMAT_BITS_L = [
    0x77C4, 0x72F3, 0x7DAA, 0x789D,
    0x662F, 0x6318, 0x6C41, 0x6976,
]


def _encode_byte_codewords(payload: bytes) -> Tuple[int, int, List[int], Tuple[int, ...]]:
    for ver, size, data_cw, ec_cw, align in _VERSION_SPECS:
        if len(payload) <= data_cw - 2:
            bits: List[int] = [0, 1, 0, 0]  # Byte mode
            n = len(payload)
            for shift in range(7, -1, -1):
                bits.append((n >> shift) & 1)
            for byte in payload:
                for shift in range(7, -1, -1):
                    bits.append((byte >> shift) & 1)
            max_bits = data_cw * 8
            bits.extend([0] * min(4, max_bits - len(bits)))
            while len(bits) % 8 != 0:
                bits.append(0)
            codewords = []
            for i in range(0, len(bits), 8):
                val = 0
                for j in range(8):
                    val = (val << 1) | bits[i + j]
                codewords.append(val)
            pad_bytes = (0xEC, 0x11)
            pi = 0
            while len(codewords) < data_cw:
                codewords.append(pad_bytes[pi % 2])
                pi += 1
            if ver == 6:
                # Version 6-L uses 2 blocks of 68 data + 18 EC codewords each (ISO 18004)
                b1_d, b2_d = codewords[:68], codewords[68:]
                b1_e, b2_e = _rs_remainder(b1_d, 18), _rs_remainder(b2_d, 18)
                interleaved: List[int] = []
                for idx in range(68):
                    interleaved.append(b1_d[idx])
                    interleaved.append(b2_d[idx])
                for idx in range(18):
                    interleaved.append(b1_e[idx])
                    interleaved.append(b2_e[idx])
                return ver, size, interleaved, align
            ec = _rs_remainder(codewords, ec_cw)
            return ver, size, codewords + ec, align
    return _encode_byte_codewords(payload[:134])


def _place_finder(grid: List[List[int]], reserved: List[List[bool]], r0: int, c0: int, size: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = r0 + dr, c0 + dc
            if 0 <= r < size and 0 <= c < size:
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dark = dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    grid[r][c] = 1 if dark else 0
                else:
                    grid[r][c] = 0
                reserved[r][c] = True


def _place_alignment(grid: List[List[int]], reserved: List[List[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = cr + dr, cc + dc
            grid[r][c] = 1 if max(abs(dr), abs(dc)) != 1 else 0
            reserved[r][c] = True


def build_qr_matrix(text: str) -> List[List[int]]:
    """Build a 2D binary QR code matrix (1 = dark module, 0 = light module)."""
    payload = (text or "AS-SUITE").encode("utf-8")
    _ver, size, all_cw, align = _encode_byte_codewords(payload)
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    _place_finder(grid, reserved, 0, 0, size)
    _place_finder(grid, reserved, 0, size - 7, size)
    _place_finder(grid, reserved, size - 7, 0, size)

    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        grid[6][i] = bit
        reserved[6][i] = True
        grid[i][6] = bit
        reserved[i][6] = True

    grid[size - 8][8] = 1
    reserved[size - 8][8] = True

    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(size - 8, size):
        reserved[8][i] = True
        reserved[i][8] = True

    for r in align:
        for c in align:
            if not reserved[r][c]:
                _place_alignment(grid, reserved, r, c)

    bitstream: List[int] = []
    for cw in all_cw:
        for shift in range(7, -1, -1):
            bitstream.append((cw >> shift) & 1)

    bi = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    grid[r][c] = bitstream[bi] if bi < len(bitstream) else 0
                    bi += 1
        col -= 2
        upward = not upward

    # Mask 0
    for r in range(size):
        for c in range(size):
            if not reserved[r][c] and ((r + c) % 2 == 0):
                grid[r][c] ^= 1

    fmt = _FORMAT_BITS_L[0]
    f_bits = [(fmt >> i) & 1 for i in range(14, -1, -1)]
    tl_r = [0, 1, 2, 3, 4, 5, 7, 8, 8, 8, 8, 8, 8, 8, 8]
    tl_c = [8, 8, 8, 8, 8, 8, 8, 8, 7, 5, 4, 3, 2, 1, 0]
    for i in range(15):
        grid[tl_r[i]][tl_c[i]] = f_bits[14 - i]
    for i in range(8):
        grid[8][size - 1 - i] = f_bits[14 - i]
    for i in range(7):
        grid[size - 7 + i][8] = f_bits[6 - i]

    return grid


def generate_qr_svg(data: str, size_px: int = 108, border: int = 2) -> str:
    """Return a crisp, self-contained inline `<svg>` QR code."""
    safe_size = max(16, min(2048, int(size_px)))
    safe_border = max(0, min(16, int(border)))
    matrix = build_qr_matrix(str(data or ""))
    n = len(matrix)
    vb = n + safe_border * 2
    rects = [
        f'<rect x="{c + safe_border}" y="{r + safe_border}" width="1" height="1"/>'
        for r, row in enumerate(matrix)
        for c, val in enumerate(row)
        if val
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'width="{safe_size}" height="{safe_size}" shape-rendering="crispEdges" role="img" aria-label="Verification QR Code">'
        f'<rect width="{vb}" height="{vb}" fill="#ffffff"/>'
        f'<g fill="#0f172a">{"".join(rects)}</g></svg>'
    )


def pdf_qr_draw_ops(data: str, x: float, y: float, size_pt: float) -> List[str]:
    """Return raw PDF vector operations drawing a scannable QR code at (x, y) bottom-left."""
    matrix = build_qr_matrix(str(data or ""))
    n = len(matrix)
    quiet = 1
    total = n + quiet * 2
    cell = size_pt / float(total)
    ops = [f"1 1 1 rg {x:.2f} {y:.2f} {size_pt:.2f} {size_pt:.2f} re f", "0.06 0.09 0.16 rg"]
    for r, row in enumerate(matrix):
        # PDF y increases upwards, so row 0 is at the top of the QR box
        py = y + (total - 1 - (r + quiet)) * cell
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                px = x + (start + quiet) * cell
                w = (c - start) * cell
                ops.append(f"{px:.2f} {py:.2f} {w:.2f} {cell:.2f} re f")
            else:
                c += 1
    return ops
