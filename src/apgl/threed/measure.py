"""Measure printed geometry: ray-cast distances (wall thickness, pocket depth) and feature sizes in a
cross-section. Pure numpy over the world-space meshes `checks.meshes_of` reads (.3mf, .blend, .cad.json,
.step/.brep), so no ray or polygon library is needed.

- `ray`: every surface a ray from `at` along `dir` crosses, and the material spans between them
  (entry -> exit, by the triangle's facing). The span the ray starts in or first reaches is the wall thickness.
- `section`: the closed loops where a plane through `at` cuts the mesh; the smallest loop around `at` is the
  feature (a pocket, hole or boss), reported as its in-plane width x height.
- `pocket`: a pocket's opening size (section just under the rim) x its depth (ray from the rim to the floor).
"""

from __future__ import annotations

import numpy as np

AXES = {"x": 0, "y": 1, "z": 2}
PLANES = {"xy": (0, 1, 2), "xz": (0, 2, 1), "yz": (1, 2, 0)}  # (in-plane u, in-plane v, normal)
EPS = 1e-9


class MeasureError(ValueError):
    pass


def vec(s, n: int = 3) -> np.ndarray:
    if isinstance(s, str):
        v = [float(x) for x in s.replace(" ", "").split(",")]
    else:
        v = [float(x) for x in s]
    if len(v) != n:
        raise MeasureError(f"expected {n} numbers, got {s!r}")
    return np.array(v, dtype=float)


def direction(s) -> np.ndarray:
    """`0,0,-1`, or an axis name: `+z`, `-x`, `y`."""
    if isinstance(s, str) and s.strip().lstrip("+-").lower() in AXES:
        d = np.zeros(3)
        d[AXES[s.strip().lstrip("+-").lower()]] = -1.0 if s.strip().startswith("-") else 1.0
        return d
    d = vec(s)
    n = np.linalg.norm(d)
    if n < EPS:
        raise MeasureError("direction is zero")
    return d / n


# ---------------------------------------------------------------- ray casting

def ray_hits(verts: np.ndarray, tris: np.ndarray, origin: np.ndarray, d: np.ndarray) -> list[tuple[float, int]]:
    """(distance, +1 entering / -1 leaving) for every triangle the ray crosses at t > 0 (Möller–Trumbore)."""
    if len(tris) == 0:
        return []
    a, b, c = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
    e1, e2 = b - a, c - a
    p = np.cross(d, e2)
    det = (e1 * p).sum(1)
    ok = np.abs(det) > EPS
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    s = origin - a
    u = (s * p).sum(1) * inv
    qv = np.cross(s, e1)
    v = (qv * d).sum(1) * inv
    t = (e2 * qv).sum(1) * inv
    tol = 1e-9
    hit = ok & (u >= -tol) & (v >= -tol) & (u + v <= 1 + tol) & (t > 1e-7)
    normals = np.cross(e1, e2)
    facing = np.sign(-(normals[hit] @ d))  # +1: ray enters the solid through this face
    out = sorted(zip(t[hit].tolist(), facing.astype(int).tolist()))
    merged: list[tuple[float, int]] = []
    for tt, f in out:  # a ray through a shared edge/vertex hits 2+ triangles at one distance
        if merged and abs(tt - merged[-1][0]) < 1e-6 and f == merged[-1][1]:
            continue
        merged.append((tt, f))
    return merged


def spans(hits: list[tuple[float, int]]) -> list[tuple[float, float]]:
    """Material spans along the ray: (enter, exit) distances; a ray starting inside the solid enters at 0."""
    out, start = [], None
    for i, (t, f) in enumerate(hits):
        if f > 0 and start is None:
            start = t
        elif f < 0:
            if start is None and not out and i == 0:
                start = 0.0
            if start is not None:
                out.append((start, t))
                start = None
    return out


def ray(meshes: list[tuple[str, np.ndarray, np.ndarray]], at, along) -> dict:
    origin, d = vec(at), direction(along)
    per = []
    for name, v, t in meshes:
        h = ray_hits(v, t, origin, d)
        if h:
            per.append({"object": name, "hits": [round(x, 4) for x, _ in h],
                        "spans": [{"from": round(a, 4), "to": round(b, 4), "thickness": round(b - a, 4)} for a, b in spans(h)]})
    per.sort(key=lambda o: o["hits"][0])
    first = per[0] if per else None
    wall = first["spans"][0] if first and first["spans"] else None
    return {"op": "ray", "at": origin.round(4).tolist(), "dir": d.round(6).tolist(),
            "first_hit": first["hits"][0] if first else None, "object": first["object"] if first else None,
            "wall": wall, "objects": per}


# ---------------------------------------------------------------- sections

def _plane(spec, at: np.ndarray) -> tuple[int, int, int]:
    s = (spec or "xy").lower()
    if s not in PLANES:
        raise MeasureError(f"plane must be one of {', '.join(PLANES)}")
    return PLANES[s]


def section_segments(verts: np.ndarray, tris: np.ndarray, axis: int, level: float) -> np.ndarray:
    """(n, 2, 3) segments where the plane `coord[axis] == level` cuts the triangles."""
    dist = verts[:, axis] - level
    dist = np.where(np.abs(dist) < 1e-9, 1e-9, dist)  # nudge vertices exactly on the plane
    dt = dist[tris]
    cut = (dt.min(1) < 0) & (dt.max(1) > 0)
    segs = []
    for tri, dd in zip(tris[cut], dt[cut]):
        pts = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            if (dd[i] < 0) != (dd[j] < 0):
                pa, pb = verts[tri[i]], verts[tri[j]]
                pts.append(pa + (pb - pa) * (dd[i] / (dd[i] - dd[j])))
        if len(pts) == 2:
            segs.append(pts)
    return np.array(segs, dtype=float).reshape(-1, 2, 3)


def loops(segs: np.ndarray, decimals: int = 6) -> list[np.ndarray]:
    """Chains section segments into closed polylines (open chains are dropped)."""
    key = lambda p: tuple(np.round(p, decimals))  # noqa: E731
    adj: dict = {}
    for i, (a, b) in enumerate(segs):
        adj.setdefault(key(a), []).append((i, 1))
        adj.setdefault(key(b), []).append((i, 0))
    used = np.zeros(len(segs), bool)
    out = []
    for s0 in range(len(segs)):
        if used[s0]:
            continue
        used[s0] = True
        chain = [segs[s0][0], segs[s0][1]]
        start, cur = key(segs[s0][0]), key(segs[s0][1])
        while cur != start:
            nxt = next(((i, end) for i, end in adj.get(cur, []) if not used[i]), None)
            if nxt is None:
                break
            i, end = nxt
            used[i] = True
            chain.append(segs[i][end])
            cur = key(segs[i][end])
        if cur == start and len(chain) > 3:
            out.append(np.array(chain[:-1]))
    return out


def _area(p2: np.ndarray) -> float:
    x, y = p2[:, 0], p2[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _inside(p2: np.ndarray, pt) -> bool:
    x, y = pt
    xs, ys = p2[:, 0], p2[:, 1]
    xj, yj = np.roll(xs, 1), np.roll(ys, 1)
    cross = ((ys > y) != (yj > y)) & (x < (xj - xs) * (y - ys) / np.where(yj - ys == 0, 1e-12, yj - ys) + xs)
    return bool(cross.sum() % 2)


def section(meshes, at, plane: str = "xy") -> dict:
    origin = vec(at)
    u, v, n = _plane(plane, origin)
    found = []
    for name, verts, tris in meshes:
        for lp in loops(section_segments(verts, tris, n, origin[n])):
            p2 = lp[:, [u, v]]
            if _inside(p2, origin[[u, v]]):
                lo, hi = p2.min(0), p2.max(0)
                found.append({"object": name, "width": round(float(hi[0] - lo[0]), 4),
                              "height": round(float(hi[1] - lo[1]), 4), "area": round(abs(_area(p2)), 4),
                              "min": lo.round(4).tolist(), "max": hi.round(4).tolist(), "points": len(lp)})
    found.sort(key=lambda r: r["area"])
    axes = "xyz"
    return {"op": "section", "at": origin.round(4).tolist(), "plane": plane, "level": round(float(origin[n]), 4),
            "axes": [axes[u], axes[v]], "feature": found[0] if found else None, "loops_around": found}


def pocket(meshes, at, normal="+z", inset: float = 0.05) -> dict:
    """A pocket whose opening is at `at` (on the rim plane, inside the opening) and whose floor is along -normal:
    width x height from a section `inset` mm below the rim, depth from a ray to the floor."""
    origin, nv = vec(at), direction(normal)
    axis = int(np.argmax(np.abs(nv)))
    if abs(abs(nv[axis]) - 1) > 1e-6:
        raise MeasureError("pocket normal must be an axis (+x, -y, +z, ...)")
    r = ray(meshes, origin, -nv)
    if r["first_hit"] is None:
        raise MeasureError("no floor below the point along -normal")
    depth = r["first_hit"]
    probe = origin - nv * min(inset, depth / 2)
    plane = {0: "yz", 1: "xz", 2: "xy"}[axis]
    sec = section(meshes, probe, plane)
    if not sec["feature"]:
        raise MeasureError("no closed outline around the point just under the rim")
    f = sec["feature"]
    return {"op": "pocket", "at": origin.round(4).tolist(), "normal": nv.round(6).tolist(), "object": f["object"],
            "width": f["width"], "height": f["height"], "depth": round(depth, 4), "axes": sec["axes"],
            "size": f"{f['width']:.2f} x {f['height']:.2f} x {depth:.2f} mm", "section": f}


def render(rep: dict) -> str:
    if rep["op"] == "ray":
        if rep["first_hit"] is None:
            return f"ray from {rep['at']} along {rep['dir']}: no hit"
        lines = [f"ray from {rep['at']} along {rep['dir']}: first hit {rep['first_hit']} mm ({rep['object']})"]
        if rep["wall"]:
            w = rep["wall"]
            lines.append(f"wall: {w['thickness']} mm (from {w['from']} to {w['to']} mm along the ray)")
        for o in rep["objects"]:
            lines.append(f"  {o['object']}: material spans "
                         + ", ".join(f"{s['from']}–{s['to']} ({s['thickness']} mm)" for s in o["spans"]))
        return "\n".join(lines)
    if rep["op"] == "section":
        f = rep["feature"]
        if not f:
            return f"section {rep['plane']} at {rep['at']}: no closed outline around the point"
        return (f"section {rep['plane']} at {rep['level']}: feature around {rep['at']} in {f['object']} is "
                f"{f['width']} x {f['height']} mm ({rep['axes'][0]} x {rep['axes'][1]}), area {f['area']} mm², "
                f"{len(rep['loops_around'])} outline(s) around the point")
    return (f"pocket at {rep['at']} in {rep['object']}: {rep['size']} "
            f"({rep['axes'][0]} x {rep['axes'][1]} x depth)")


def measure(path, op: str, at, along=None, plane=None, normal=None, objects=None, root=None) -> dict:
    from pathlib import Path
    from .checks import meshes_of
    meshes = meshes_of(Path(path), objects or None, root)
    if not meshes:
        raise MeasureError(f"no objects in {path}" + (f" named {', '.join(objects)}" if objects else ""))
    if op == "ray":
        if along is None:
            raise MeasureError("ray needs --dir")
        return ray(meshes, at, along)
    if op == "section":
        return section(meshes, at, plane or "xy")
    if op == "pocket":
        return pocket(meshes, at, normal or "+z")
    raise MeasureError("op must be ray, section or pocket")
