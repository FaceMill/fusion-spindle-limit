"""
Draws the Spindle Limit toolbar icon: a tachometer whose needle is stopped at the
start of the red limit zone. Pure Python (no PIL), anti-aliased by supersampling.

    python3 tools/make_icon.py

writes SpindleLimit/resources/{16x16,32x32,64x64}.png and the @2x variants.
"""
import math
import os
import struct
import zlib

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "SpindleLimit", "resources")

# Geometry in a 0..1 square, y down.
CX, CY = 0.5, 0.54
R_OUT, R_IN = 0.47, 0.31
START, SWEEP = 225.0, 270.0      # gauge runs clockwise from 225 deg through 270 deg
LIMIT = 0.70                     # fraction of the sweep where the red zone starts
GAP = 0.018                      # gap between the blue and red parts (fraction of sweep)

BLUE = (0x2F, 0x8F, 0xE0)
BLUE_DARK = (0x1E, 0x5F, 0xA8)
RED = (0xE8, 0x40, 0x34)
NEEDLE = (0xFF, 0xA9, 0x1F)
HUB = (0xEE, 0xEE, 0xEE)
HUB_RIM = (0x33, 0x33, 0x33)


def polar(x, y):
    dx, dy = x - CX, CY - y
    return math.hypot(dx, dy), math.degrees(math.atan2(dy, dx))


def sweep_fraction(a):
    """Fraction (0..1) along the gauge for angle a, or None in the bottom gap."""
    a = a % 360.0
    t = ((START - a) % 360.0) / SWEEP
    return t if t <= 1.0 else None


def point_at(t, r):
    a = math.radians(START - t * SWEEP)
    return CX + r * math.cos(a), CY - r * math.sin(a)


def seg_dist(px, py, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / (vx * vx + vy * vy)))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy)), t


def shade(x, y):
    """Colour (r, g, b) at a sample point, or None for transparent. Painter's order."""
    col = None
    r, a = polar(x, y)
    band = (R_OUT - R_IN) / 2
    mid = (R_OUT + R_IN) / 2

    # Gauge band, with round caps at both ends.
    t = sweep_fraction(a)
    on_band = R_IN <= r <= R_OUT and t is not None
    for tc in (0.0, 1.0):
        ex, ey = point_at(tc, mid)
        if math.hypot(x - ex, y - ey) <= band:
            on_band, t = True, tc
    if on_band:
        if t < LIMIT - GAP / 2:
            col = BLUE if r > mid - band * 0.15 or t == 0.0 else BLUE_DARK
        elif t > LIMIT + GAP / 2:
            col = RED

    # Needle: tapered from the hub to the limit line.
    tip = point_at(LIMIT, R_OUT - 0.02)
    d, s = seg_dist(x, y, CX, CY, tip[0], tip[1])
    if d <= 0.075 * (1 - s) + 0.022:
        col = NEEDLE

    # Hub.
    h = math.hypot(x - CX, y - CY)
    if h <= 0.115:
        col = HUB_RIM
    if h <= 0.075:
        col = HUB
    return col


def render(size, ss=8):
    rows = []
    n = ss * ss
    for py in range(size):
        row = bytearray()
        for px in range(size):
            acc = [0, 0, 0]
            hits = 0
            for sy in range(ss):
                for sx in range(ss):
                    c = shade((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size)
                    if c:
                        hits += 1
                        acc[0] += c[0]
                        acc[1] += c[1]
                        acc[2] += c[2]
            if hits:
                row += bytes((acc[0] // hits, acc[1] // hits, acc[2] // hits,
                              round(255 * hits / n)))
            else:
                row += b"\0\0\0\0"
        rows.append(bytes(row))
    return rows


def write_png(path, rows):
    h, w = len(rows), len(rows[0]) // 4
    raw = b"".join(b"\0" + r for r in rows)

    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 9)))
        f.write(chunk(b"IEND", b""))


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, size in (("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64),
                       ("64x64", 64), ("64x64@2x", 128)):
        write_png(os.path.join(OUT, f"{name}.png"), render(size))
    print("wrote", os.path.normpath(OUT))


if __name__ == "__main__":
    main()
