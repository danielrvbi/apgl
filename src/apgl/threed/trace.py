"""Trace a logo / silhouette image into `.cad.json` extrude features.

The foreground mask's pixel-edge boundary is followed into closed loops (each fg pixel side that
faces background is a unit edge, oriented clockwise around the pixel in image coordinates, so outer
boundaries and holes come out with opposite winding; at a diagonal "saddle" vertex the walk turns
towards the pixel it is hugging, which keeps 4-connected regions apart). Loops are simplified with
Douglas–Peucker, scaled to millimetres (y up, centred on the origin) and nested by containment:
even depth = material (`extrude`, mode add), odd depth = a hole (`extrude`, mode subtract, through).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .image_ref import load_mask

TRACE_MAX_SIDE = 1200


def _loops(mask: np.ndarray) -> list[np.ndarray]:
    h, w = mask.shape
    pad = np.zeros((h + 2, w + 2), bool)
    pad[1:-1, 1:-1] = mask
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def add(a, b):
        edges.setdefault(a, []).append(b)

    rs, cs = np.nonzero(mask)
    for r, c in zip(rs.tolist(), cs.tolist()):
        pr, pc = r + 1, c + 1
        if not pad[pr - 1, pc]:
            add((c, r), (c + 1, r))          # top, moving +x
        if not pad[pr, pc + 1]:
            add((c + 1, r), (c + 1, r + 1))  # right, moving +y (down)
        if not pad[pr + 1, pc]:
            add((c + 1, r + 1), (c, r + 1))  # bottom, moving -x
        if not pad[pr, pc - 1]:
            add((c, r + 1), (c, r))          # left, moving -y
    loops = []
    while edges:
        start = next(iter(edges))
        pts = [start]
        cur, prev_dir = start, None
        while True:
            outs = edges[cur]
            if len(outs) == 1 or prev_dir is None:
                nxt = outs[0]
            else:  # saddle: turn right (towards the hugged pixel) — (dx, dy) -> (-dy, dx) in y-down
                want = (cur[0] - prev_dir[1], cur[1] + prev_dir[0])
                nxt = want if want in outs else outs[0]
            outs.remove(nxt)
            if not outs:
                del edges[cur]
            prev_dir = (nxt[0] - cur[0], nxt[1] - cur[1])
            cur = nxt
            if cur == start:
                break
            pts.append(cur)
        loops.append(np.array(pts, dtype=float))
    return loops


def _dp(pts: np.ndarray, tol: float) -> np.ndarray:
    """Douglas–Peucker on an open polyline (keeps both ends)."""
    if len(pts) < 3:
        return pts
    keep = np.zeros(len(pts), bool)
    keep[[0, -1]] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        p, q = pts[a], pts[b]
        seg = pts[a + 1:b]
        d = q - p
        n = np.hypot(*d)
        rel = seg - p
        dist = np.abs(d[0] * rel[:, 1] - d[1] * rel[:, 0]) / n if n > 1e-12 else np.hypot(*rel.T)
        i = int(np.argmax(dist))
        if dist[i] > tol:
            keep[a + 1 + i] = True
            stack += [(a, a + 1 + i), (a + 1 + i, b)]
    return pts[keep]


def simplify_loop(loop: np.ndarray, tol: float) -> np.ndarray:
    far = int(np.argmax(np.hypot(*(loop - loop[0]).T)))
    a = _dp(np.vstack([loop[:far + 1]]), tol)
    b = _dp(np.vstack([loop[far:], loop[:1]]), tol)
    out = np.vstack([a, b[1:-1]])
    return out if len(out) >= 3 else loop


def area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


def _inside(pt, poly: np.ndarray) -> bool:
    x, y = pt
    xs, ys = poly[:, 0], poly[:, 1]
    xj, yj = np.roll(xs, 1), np.roll(ys, 1)
    cross = ((ys > y) != (yj > y)) & (x < (xj - xs) * (y - ys) / np.where(yj - ys == 0, 1e-12, yj - ys) + xs)
    return bool(np.count_nonzero(cross) % 2)


def trace(image: Path, width_mm: float, height_mm: float | None = None, threshold: float | None = None,
          invert: bool = False, simplify_px: float = 1.0, min_area_mm2: float = 0.5) -> dict:
    mask = load_mask(image, threshold, invert, holes=True)
    if max(mask.shape) > TRACE_MAX_SIDE:
        from .image_ref import _resize
        k = TRACE_MAX_SIDE / max(mask.shape)
        mask = _resize(mask, int(mask.shape[1] * k), int(mask.shape[0] * k))
    ys, xs = np.nonzero(mask)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    sx = width_mm / (x1 - x0)
    sy = (height_mm / (y1 - y0)) if height_mm else sx
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    polys = []
    for lp in _loops(mask):
        sp = simplify_loop(lp, simplify_px)
        mm = np.stack([(sp[:, 0] - cx) * sx, (cy - sp[:, 1]) * sy], axis=1)
        a = area(mm)
        if abs(a) >= min_area_mm2:
            polys.append(mm)
    # nesting depth by containment (outer loops CCW / positive area after the y flip)
    depth = [sum(1 for j, q in enumerate(polys) if j != i and abs(area(q)) > abs(area(p)) and _inside(p[0] + 1e-9, q))
             for i, p in enumerate(polys)]
    order = sorted(range(len(polys)), key=lambda i: (depth[i], -abs(area(polys[i]))))
    feats, n_out, n_hole = [], 0, 0
    for i in order:
        p = polys[i]
        if area(p) < 0:
            p = p[::-1]
        pts = [[round(float(x), 3), round(float(y), 3)] for x, y in p]
        if depth[i] % 2 == 0:
            n_out += 1
            feats.append({"id": f"trace_{n_out}", "op": "extrude", "profile": {"kind": "polygon", "points": pts},
                          "height": "thickness"})
        else:
            n_hole += 1
            feats.append({"id": f"trace_hole_{n_hole}", "op": "extrude", "profile": {"kind": "polygon", "points": pts},
                          "height": "thickness + 2", "at": [0, 0, -1], "mode": "subtract"})
    if not n_out:
        raise ValueError("no material contour survived (lower min_area_mm2, or check threshold/invert)")
    return {"image": str(image), "size_mm": [round(float((x1 - x0) * sx), 3), round(float((y1 - y0) * sy), 3)],
            "outer": n_out, "holes": n_hole, "points": sum(len(f["profile"]["points"]) for f in feats),
            "params": {"thickness": {"value": 3, "min": 0.4}}, "features": feats}


def trace_file(image: Path, root: Path | None, **kw) -> dict:
    from .. import paths
    rep = trace(image, **kw)
    out = (root or image.parent) / paths.TRANS / "trace" / f"{image.stem}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"params": rep["params"], "features": rep["features"]}, indent=1))
    rep["output"] = paths.rel(root, out) if root else str(out)
    if root:
        rep["image"] = paths.rel(root, image)
    return rep


def trace_text(rep: dict) -> str:
    return (f"traced {rep['image']}: {rep['outer']} material contour(s), {rep['holes']} hole(s), {rep['points']} points, "
            f"{rep['size_mm'][0]} x {rep['size_mm'][1]} mm\n"
            f"features + `thickness` param written to {rep['output']} — add the param (`apg_cad_edit` op add-param, args "
            f"[thickness, 3, --min, 0.4]) "
            f"and each feature in order (op add-feature, args [<part>, <feature json>]); holes cut through, islands sit inside them."
            + (f"\n{rep['outer']} separate material contours = {rep['outer']} bodies: `apg_cad_edit` op set-expect, args "
               f"[<part>, '{{\"solids\": {rep['outer']}}}'], or join them with a backing plate." if rep["outer"] > 1 else "")
            + "\nCompare it with `apg_render_compare {file, image, view: top, holes: true}`.")
