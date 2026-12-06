"""Printed sizes from sliced G-code, and the fit between a hole and the part that fills it.

Bambu/Orca G-code marks layers (`; CHANGE_LAYER`, `; Z_HEIGHT:`, `; LAYER_HEIGHT:`), features
(`; FEATURE: Outer wall`) and extrusion widths (`; LINE_WIDTH:`). An extruded path's printed edge is its
centreline +- width/2, so:

- a plug's printed size is its outer-wall loop's centreline extent + one width;
- a hole's printed opening is the smallest wall loop around the point, minus one width; a hole that is not
  closed in the layer (a pocket in a side wall) is measured by in-layer rays from the point to the nearest
  extrusion on each side, minus half a width each;
- a feature's z extent is the run of layers in which the point is open (not covered by any extrusion).

The first layer is reported apart: elephant-foot compensation (`elefant_foot_compensation`, 0.15 mm on the
A1) shrinks it on purpose.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

WALLS = ("Outer wall", "Inner wall")


class FitError(ValueError):
    pass


@dataclass
class Path2:
    feature: str
    width: float
    pts: list = field(default_factory=list)

    def closed(self, tol: float | None = None) -> bool:
        if len(self.pts) < 4:
            return False
        tol = tol if tol is not None else max(1.0, 3 * self.width)
        return math.dist(self.pts[0], self.pts[-1]) <= tol


@dataclass
class Layer:
    z: float
    height: float
    paths: list = field(default_factory=list)

    def segments(self, features=None) -> tuple[np.ndarray, np.ndarray]:
        """(n, 2, 2) extrusion segments and their widths."""
        segs, ws = [], []
        for p in self.paths:
            if features and p.feature not in features:
                continue
            for a, b in zip(p.pts, p.pts[1:]):
                segs.append((a, b))
                ws.append(p.width)
        return np.array(segs, float).reshape(-1, 2, 2), np.array(ws, float)


_WORD = re.compile(r"([A-Z])([-+]?\d*\.?\d+)")


def parse(path: str | Path) -> list[Layer]:
    """Extrusion paths per layer. Absolute XY is assumed (G90, what Bambu writes); E may be relative or
    absolute (M83/M82). Arcs (G2/G3 with I/J) are flattened to chords every ~0.2 mm."""
    layers: list[Layer] = []
    cur: Layer | None = None
    feature, width = "", 0.4
    x = y = 0.0
    e_abs, e_last = False, 0.0
    run: Path2 | None = None

    def flush():
        nonlocal run
        if run is not None and cur is not None and len(run.pts) >= 2:
            cur.paths.append(run)
        run = None

    pending_z, pending_h = None, None
    for raw in Path(path).read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            c = line[1:].strip()
            if c.startswith("CHANGE_LAYER"):
                flush()
                pending_z = pending_h = None
            elif c.startswith("Z_HEIGHT:"):
                pending_z = float(c.split(":", 1)[1])
            elif c.startswith("LAYER_HEIGHT:"):
                pending_h = float(c.split(":", 1)[1])
                if pending_z is not None:  # Bambu can emit several blocks at one z (objects, supports): merge them
                    cur = next((lay for lay in layers if abs(lay.z - pending_z) < 1e-6), None)
                    if cur is None:
                        cur = Layer(pending_z, pending_h)
                        layers.append(cur)
            elif c.startswith("FEATURE:"):
                flush()
                feature = c.split(":", 1)[1].strip()
            elif c.startswith("LINE_WIDTH:"):
                w = float(c.split(":", 1)[1])
                if abs(w - width) > 1e-9:
                    flush()
                width = w
            continue
        code = line.split(";", 1)[0].strip()
        if code.startswith("M83"):
            e_abs = False
        elif code.startswith("M82"):
            e_abs = True
        elif code.startswith("G92"):
            w = dict((k, float(v)) for k, v in _WORD.findall(code))
            if "E" in w:
                e_last = w["E"]
        if not code or code[0] != "G" or code.split()[0] not in ("G0", "G1", "G2", "G3"):
            continue
        g = code.split()[0]
        w = dict((k, float(v)) for k, v in _WORD.findall(code[len(g):]))
        nx, ny = w.get("X", x), w.get("Y", y)
        de = 0.0
        if "E" in w:
            de = w["E"] - e_last if e_abs else w["E"]
            if e_abs:
                e_last = w["E"]
        moving = (nx, ny) != (x, y)
        if g != "G0" and de > 1e-7 and moving and cur is not None:
            if run is None or run.feature != feature or abs(run.width - width) > 1e-9 or run.pts[-1] != (x, y):
                flush()
                run = Path2(feature, width, [(x, y)])
            if g in ("G2", "G3") and ("I" in w or "J" in w):
                run.pts.extend(_arc((x, y), (nx, ny), (x + w.get("I", 0), y + w.get("J", 0)), g == "G2")[1:])
            else:
                run.pts.append((nx, ny))
        elif moving:
            flush()
        x, y = nx, ny
    flush()
    return sorted((lay for lay in layers if lay.paths), key=lambda lay: lay.z)


def _arc(a, b, c, cw: bool, step: float = 0.2) -> list:
    r = math.dist(a, c)
    t0, t1 = math.atan2(a[1] - c[1], a[0] - c[0]), math.atan2(b[1] - c[1], b[0] - c[0])
    if cw:
        while t1 >= t0:
            t1 -= 2 * math.pi
    else:
        while t1 <= t0:
            t1 += 2 * math.pi
    n = max(2, int(abs(t1 - t0) * r / step))
    pts = [(c[0] + r * math.cos(t0 + (t1 - t0) * k / n), c[1] + r * math.sin(t0 + (t1 - t0) * k / n)) for k in range(n)]
    return pts + [tuple(b)]  # end exactly where the move ends, so the next move joins the path


# ------------------------------------------------------------------ geometry

def _inside(pts: np.ndarray, p) -> bool:
    xs, ys = pts[:, 0], pts[:, 1]
    xj, yj = np.roll(xs, 1), np.roll(ys, 1)
    dy = np.where(yj - ys == 0, 1e-12, yj - ys)
    return bool((((ys > p[1]) != (yj > p[1])) & (p[0] < (xj - xs) * (p[1] - ys) / dy + xs)).sum() % 2)


def _area(pts: np.ndarray) -> float:
    return 0.5 * abs(float(np.dot(pts[:, 0], np.roll(pts[:, 1], -1)) - np.dot(pts[:, 1], np.roll(pts[:, 0], -1))))


def loop_around(layer: Layer, p, features=("Outer wall",)) -> Path2 | None:
    """The smallest closed wall loop of `features` that encloses `p`."""
    best, best_a = None, None
    for path in layer.paths:
        if path.feature not in features or not path.closed():
            continue
        pts = np.array(path.pts, float)
        if _inside(pts, p):
            a = _area(pts)
            if best is None or a < best_a:
                best, best_a = path, a
    return best


def covered(layer: Layer, p, margin: float = 0.0) -> bool:
    """Whether any extrusion's printed footprint (centreline +- width/2) covers point `p`."""
    segs, ws = layer.segments()
    if not len(segs):
        return False
    a, b = segs[:, 0], segs[:, 1]
    ab = b - a
    t = np.clip(((np.asarray(p) - a) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-12), 0, 1)
    d = np.linalg.norm(a + ab * t[:, None] - np.asarray(p), axis=1)
    return bool((d <= ws / 2 + margin).any())


def ray_edge(layer: Layer, p, d) -> float | None:
    """Distance from `p` along unit `d` to the printed edge of the nearest extrusion it crosses
    (centreline crossing minus half that path's width)."""
    segs, ws = layer.segments()
    if not len(segs):
        return None
    p, d = np.asarray(p, float), np.asarray(d, float)
    a, b = segs[:, 0], segs[:, 1]
    e = b - a
    den = d[0] * e[:, 1] - d[1] * e[:, 0]
    ok = np.abs(den) > 1e-12
    ap = a - p
    t = np.where(ok, (ap[:, 0] * e[:, 1] - ap[:, 1] * e[:, 0]) / np.where(ok, den, 1), -1)
    s = np.where(ok, (ap[:, 0] * d[1] - ap[:, 1] * d[0]) / np.where(ok, den, 1), -1)
    hit = ok & (t > 1e-9) & (s >= -1e-9) & (s <= 1 + 1e-9)
    if not hit.any():
        return None
    i = np.argmin(np.where(hit, t, np.inf))
    return float(t[i] - ws[i] / 2)


def _bbox(path: Path2) -> tuple[np.ndarray, np.ndarray]:
    pts = np.array(path.pts, float)
    return pts.min(0), pts.max(0)


def plug_size(layer: Layer, p) -> dict | None:
    loop = loop_around(layer, p)
    if loop is None:
        return None
    lo, hi = _bbox(loop)
    return {"x": round(float(hi[0] - lo[0] + loop.width), 4), "y": round(float(hi[1] - lo[1] + loop.width), 4),
            "how": "outer wall loop + width", "width": loop.width}


def hole_size(layer: Layer, p, max_span: float = 50.0) -> dict | None:
    """The opening around `p`: a closed wall loop minus one width, else in-layer rays per axis."""
    if covered(layer, p):
        return None
    loop = loop_around(layer, p, WALLS)
    out: dict = {}
    if loop is not None:
        lo, hi = _bbox(loop)
        span = hi - lo
        if max(span) <= max_span:
            return {"x": round(float(span[0] - loop.width), 4), "y": round(float(span[1] - loop.width), 4),
                    "how": "wall loop - width", "width": loop.width}
    for ax, (dp, dn) in {"x": ((1, 0), (-1, 0)), "y": ((0, 1), (0, -1))}.items():
        a, b = ray_edge(layer, p, dp), ray_edge(layer, p, dn)
        out[ax] = round(a + b, 4) if a is not None and b is not None and a + b <= max_span else None
    out["how"] = "in-layer rays to the nearest extrusion"
    return out if (out["x"] is not None or out["y"] is not None) else None


def _layer_at(layers: list[Layer], z: float) -> Layer:
    return min(layers, key=lambda lay: abs(lay.z - z))


def feature(layers: list[Layer], at, kind: str) -> dict:
    """Size of a hole or plug at the point (x, y[, z]): per layer, the first layer, the reference layer
    (`z`, else the middle of the run) and the z extent of the run of layers it exists in."""
    p = (float(at[0]), float(at[1]))
    fn = hole_size if kind == "hole" else plug_size
    per = []
    for lay in layers:
        s = fn(lay, p)
        if s is not None:
            per.append((lay, s))
    if not per:
        raise FitError(f"no {kind} at {p[0]},{p[1]} in any layer")
    # the run of consecutive layers around the reference z
    idx = {id(lay): i for i, lay in enumerate(layers)}
    zs = [lay.z for lay, _ in per]
    ref_z = float(at[2]) if len(at) > 2 else zs[len(zs) // 2]
    ref_i = min(range(len(per)), key=lambda i: abs(per[i][0].z - ref_z))
    lo_i = hi_i = ref_i
    while lo_i > 0 and idx[id(per[lo_i - 1][0])] == idx[id(per[lo_i][0])] - 1:
        lo_i -= 1
    while hi_i < len(per) - 1 and idx[id(per[hi_i + 1][0])] == idx[id(per[hi_i][0])] + 1:
        hi_i += 1
    run = per[lo_i:hi_i + 1]
    first_lay, first = run[0]
    ref_lay, ref = per[ref_i]
    z0 = first_lay.z - first_lay.height
    z1 = run[-1][0].z
    def med(ax):
        vals = [s[ax] for _, s in run if s.get(ax) is not None]
        return round(float(np.median(vals)), 4) if vals else None
    return {"kind": kind, "at": list(p), "layers": len(run), "z_from": round(z0, 4), "z_to": round(z1, 4),
            "z": round(z1 - z0, 4), "x": med("x"), "y": med("y"), "how": ref["how"],
            "first_layer": {"z": first_lay.z, "x": first.get("x"), "y": first.get("y"), "is_bed_layer": layers[0] is first_lay},
            "reference_layer": {"z": ref_lay.z, "x": ref.get("x"), "y": ref.get("y")}}


def fit(hole_gcode, hole_at, plug_gcode, plug_at, pairs: str = "x:x,y:y") -> dict:
    """Clearance per side between a printed hole and the printed plug that fills it. `pairs` maps hole axes to
    plug axes (`x:y,z:x` for a side-wall pocket filled by a plug printed flat, ...)."""
    hole = feature(parse(hole_gcode), hole_at, "hole")
    plug = feature(parse(plug_gcode), plug_at, "plug")
    out = []
    for pr in [x.strip() for x in pairs.split(",") if x.strip()]:
        ha, pa = (s.strip().lower() for s in pr.split(":"))
        if ha not in "xyz" or pa not in "xyz":
            raise FitError(f"bad axis pair {pr!r}: use x/y/z, e.g. x:x,z:y")
        h, pl = hole.get(ha), plug.get(pa)
        out.append({"hole_axis": ha, "plug_axis": pa, "hole": h, "plug": pl,
                    "clearance_per_side": round((h - pl) / 2, 4) if h is not None and pl is not None else None})
    return {"hole": hole, "plug": plug, "pairs": out,
            "note": "x/y: median over the feature's layers (printed edge = centreline +- width/2); z: layer run. "
                    "The first layer is listed apart: elephant-foot compensation shrinks it on purpose."}


def render(rep: dict) -> str:
    h, p = rep["hole"], rep["plug"]
    lines = [f"hole at {h['at']}: {h['x']} x {h['y']} mm over z {h['z_from']}–{h['z_to']} ({h['layers']} layers, {h['how']}); "
             f"first layer {h['first_layer']['x']} x {h['first_layer']['y']}",
             f"plug at {p['at']}: {p['x']} x {p['y']} mm, {p['z']} mm tall ({p['layers']} layers); "
             f"first layer {p['first_layer']['x']} x {p['first_layer']['y']}"
             + (" (bed layer: elephant-foot compensated)" if p["first_layer"]["is_bed_layer"] else "")]
    for pr in rep["pairs"]:
        c = pr["clearance_per_side"]
        lines.append(f"  hole {pr['hole_axis']} {pr['hole']} vs plug {pr['plug_axis']} {pr['plug']}: "
                     + (f"{c:+.3f} mm per side" + (" (interference)" if c < 0 else "") if c is not None else "n/a"))
    return "\n".join(lines)
