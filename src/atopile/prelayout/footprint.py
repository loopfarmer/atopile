"""Read pads from a KiCad `.kicad_mod` and compare a land with a datasheet land.

Deliberately small: pad number, centre, size and type are all the checks need,
and a regex over the s-expression is robust to KiCad 6-10 formatting.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

_PAD = re.compile(r'\(pad\s+"?([^"\s)]*)"?\s+(\w+)\s+\w+')
_AT = re.compile(r"\(at\s+(-?[\d.]+)\s+(-?[\d.]+)(?:\s+(-?[\d.]+))?\)")
_SIZE = re.compile(r"\(size\s+(-?[\d.]+)\s+(-?[\d.]+)\)")


@dataclass
class Pad:
    number: str
    kind: str  # smd, thru_hole, np_thru_hole, connect
    x: float
    y: float
    w: float
    h: float
    rot: float = 0.0


def _blocks(text: str) -> list[str]:
    """Top-level `(pad ...)` blocks, by paren matching."""
    out = []
    for m in re.finditer(r"\(pad\s", text):
        depth, i = 0, m.start()
        for j in range(i, len(text)):
            c = text[j]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    out.append(text[i : j + 1])
                    break
    return out


def read_pads(path: Path) -> list[Pad]:
    text = path.read_text(encoding="utf-8", errors="replace")
    pads = []
    for block in _blocks(text):
        m = _PAD.match(block)
        if not m:
            continue
        at = _AT.search(block)
        size = _SIZE.search(block)
        x, y, rot = (
            (float(at.group(1)), float(at.group(2)), float(at.group(3) or 0))
            if at
            else (0.0, 0.0, 0.0)
        )
        w, h = (float(size.group(1)), float(size.group(2))) if size else (0.0, 0.0)
        if rot % 180 == 90:
            w, h = h, w
        pads.append(Pad(m.group(1), m.group(2), x, y, w, h, rot))
    return pads


def electrical_pad_numbers(pads: list[Pad]) -> set[str]:
    return {p.number for p in pads if p.number and p.kind != "np_thru_hole"}


# -- land comparison --------------------------------------------------------

_TRANSFORMS = {
    "rot0": lambda x, y: (x, y),
    "rot90": lambda x, y: (-y, x),
    "rot180": lambda x, y: (-x, -y),
    "rot270": lambda x, y: (y, -x),
}
_MIRRORS = {
    f"mirror+{k}": (lambda f: lambda x, y: f(-x, y))(f) for k, f in _TRANSFORMS.items()
}


@dataclass
class LandMatch:
    ok: bool
    transform: str | None
    worst_mm: float
    detail: str


def _centroid(pts):
    n = len(pts)
    return sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n


def compare_land(
    pads: list[Pad],
    expected: dict[str, tuple[float, float]],
    pad_size: tuple[float, float] | None = None,
    tol_mm: float = 0.05,
) -> LandMatch:
    """Does the footprint's pad arrangement match the datasheet land?

    Positions are compared about each land's centroid under the four
    rotations. If only a mirrored arrangement fits, the footprint is a mirror
    image: the error class of a pinout that "looks right" but is reflected.
    """
    by_num: dict[str, list[Pad]] = {}
    for p in pads:
        by_num.setdefault(p.number, []).append(p)
    missing = [n for n in expected if n not in by_num]
    if missing:
        return LandMatch(False, None, math.inf, f"pads {missing} not in footprint")
    fp_pts = {n: (by_num[n][0].x, by_num[n][0].y) for n in expected}
    cx, cy = _centroid(list(fp_pts.values()))
    ex, ey = _centroid(list(expected.values()))

    def worst(fn) -> float:
        w = 0.0
        for n, (x, y) in expected.items():
            tx, ty = fn(x - ex, y - ey)
            fx, fy = fp_pts[n]
            w = max(w, math.hypot(fx - cx - tx, fy - cy - ty))
        return w

    best = min(((worst(f), k) for k, f in _TRANSFORMS.items()), key=lambda t: t[0])
    if best[0] <= tol_mm:
        size_note = ""
        if pad_size:
            rotated = best[1] in ("rot90", "rot270")
            ew, eh = (pad_size[1], pad_size[0]) if rotated else pad_size
            bad = [
                n
                for n in expected
                if abs(by_num[n][0].w - ew) > tol_mm
                or abs(by_num[n][0].h - eh) > tol_mm
            ]
            if bad:
                p = by_num[bad[0]][0]
                return LandMatch(
                    False,
                    best[1],
                    best[0],
                    f"pad size {p.w:.2f} x {p.h:.2f} mm on pads {bad}; datasheet land "
                    f"{ew:.2f} x {eh:.2f} mm",
                )
            size_note = ", pad sizes match"
        return LandMatch(True, best[1], best[0], f"matches ({best[1]}{size_note})")
    mirror = min(((worst(f), k) for k, f in _MIRRORS.items()), key=lambda t: t[0])
    if mirror[0] <= max(tol_mm, 0.25 * best[0]):
        return LandMatch(
            False,
            mirror[1],
            best[0],
            f"pad arrangement is a mirror image of the datasheet land "
            f"(best rotation off by {best[0]:.2f} "
            f"mm, mirrored within {mirror[0]:.2f} mm)",
        )
    return LandMatch(
        False,
        best[1],
        best[0],
        f"pad positions differ from the datasheet land by up to {best[0]:.2f} mm",
    )
