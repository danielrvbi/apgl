"""Pure-Python preview renders and silhouettes of a 3D asset (numpy + Pillow, no GPU, no Blender).

Orthographic views, rasterised with a z-buffer and Lambert-shaded. Good enough for an agent
(or a person) to see the shape, and exact for silhouettes, which `image_ref.compare` measures
against a reference image.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

# view -> (camera direction (towards the viewer), up)
VIEWS = {
    "front": ((0, -1, 0), (0, 0, 1)),
    "back": ((0, 1, 0), (0, 0, 1)),
    "left": ((-1, 0, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)),
    "top": ((0, 0, 1), (0, 1, 0)),
    "bottom": ((0, 0, -1), (0, -1, 0)),
    "iso": ((1, -1, 0.9), (0, 0, 1)),
}
PALETTE = [(196, 160, 110), (110, 150, 200), (150, 190, 120), (200, 120, 120), (170, 130, 190), (120, 180, 180)]
BG = (246, 246, 244)


def basis(view: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if view not in VIEWS:
        raise ValueError(f"view must be one of {', '.join(VIEWS)}")
    c, up = (np.array(x, dtype=float) for x in VIEWS[view])
    c /= np.linalg.norm(c)
    right = np.cross(up, c)
    right /= np.linalg.norm(right)
    return right, np.cross(c, right), c


def _project(meshes, view):
    r, u, c = basis(view)
    allv = np.vstack([v for _, v, _ in meshes if len(v)]) if meshes else np.zeros((0, 3))
    if not len(allv):
        raise ValueError("nothing to render (no triangles)")
    uv = np.stack([allv @ r, allv @ u], axis=1)
    lo, hi = uv.min(axis=0), uv.max(axis=0)
    return r, u, c, lo, hi


def _fit(lo, hi, size: int, margin: float):
    span = np.maximum(hi - lo, 1e-9)
    s = (size * (1 - 2 * margin)) / span.max()  # px per mm
    off = (size - span * s) / 2
    return s, off


def _to_px(v, r, u, lo, s, off, size):
    x = (v @ r - lo[0]) * s + off[0]
    y = size - ((v @ u - lo[1]) * s + off[1])
    return np.stack([x, y], axis=1)


def render_view(meshes, view: str, size: int = 512, margin: float = 0.08, ss: int = 2):
    """RGB image of one view (z-buffered, Lambert-shaded), its mm per px and bbox extents (mm, right x up)."""
    from PIL import Image
    r, u, c, lo, hi = _project(meshes, view)
    big = size * ss
    s, off = _fit(lo, hi, big, margin)
    zbuf = np.full((big, big), -np.inf)
    rgb = np.empty((big, big, 3), dtype=np.uint8)
    rgb[:] = BG
    light = c * 0.8 + np.array([0.2, -0.3, 0.6])
    light /= np.linalg.norm(light)
    for k, (_, v, t) in enumerate(meshes):
        if not len(t):
            continue
        tri = v[t]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        shade = 0.28 + 0.72 * np.abs(n @ light)
        px = _to_px(tri.reshape(-1, 3), r, u, lo, s, off, big).reshape(-1, 3, 2)
        dz = (tri @ c)
        base = np.array(PALETTE[k % len(PALETTE)], dtype=float)
        for i in range(len(t)):
            (x0, y0), (x1, y1), (x2, y2) = px[i]
            den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
            if abs(den) < 1e-12:
                continue  # edge-on
            xa, xb = int(max(min(x0, x1, x2), 0)), int(min(max(x0, x1, x2) + 1, big))
            ya, yb = int(max(min(y0, y1, y2), 0)), int(min(max(y0, y1, y2) + 1, big))
            if xa >= xb or ya >= yb:
                continue
            gx, gy = np.meshgrid(np.arange(xa, xb) + 0.5, np.arange(ya, yb) + 0.5)
            w0 = ((y1 - y2) * (gx - x2) + (x2 - x1) * (gy - y2)) / den
            w1 = ((y2 - y0) * (gx - x2) + (x0 - x2) * (gy - y2)) / den
            w2 = 1 - w0 - w1
            inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
            if not inside.any():
                continue
            z = w0 * dz[i, 0] + w1 * dz[i, 1] + w2 * dz[i, 2]
            zb = zbuf[ya:yb, xa:xb]
            hit = inside & (z > zb)
            zb[hit] = z[hit]
            rgb[ya:yb, xa:xb][hit] = (base * shade[i]).astype(np.uint8)
    img = Image.fromarray(rgb, "RGB").resize((size, size), Image.LANCZOS)
    return img, 1.0 / (s / ss), [round(float(x), 3) for x in (hi - lo)]


def silhouette(meshes, view: str, size: int = 512, margin: float = 0.04) -> tuple[np.ndarray, float]:
    """Boolean mask of the projected shape (True = material) and its mm per px."""
    from PIL import Image, ImageDraw
    r, u, c, lo, hi = _project(meshes, view)
    s, off = _fit(lo, hi, size, margin)
    img = Image.new("1", (size, size), 0)
    d = ImageDraw.Draw(img)
    for _, v, t in meshes:
        if not len(t):
            continue
        px = _to_px(v[t].reshape(-1, 3), r, u, lo, s, off, size).reshape(-1, 3, 2)
        for p in px:
            d.polygon([tuple(q) for q in p], fill=1, outline=1)
    return np.array(img, dtype=bool), 1.0 / s


def render(path: Path, root: Path | None, views: list[str] | None = None, size: int = 512,
           objects: list[str] | None = None, out_dir: Path | None = None) -> dict:
    from PIL import Image, ImageDraw
    from .. import paths
    from .checks import meshes_of
    views = views or ["front", "right", "top", "iso", "back", "left"]
    meshes = meshes_of(path, objects, root)
    stem = path.name.split(".")[0]
    out_dir = out_dir or ((root or path.parent) / paths.TRANS / "render" / stem)
    out_dir.mkdir(parents=True, exist_ok=True)
    files, info, tiles = {}, {}, []
    for v in views:
        img, mmpp, ext = render_view(meshes, v, size)
        f = out_dir / f"{v}.png"
        img.save(f)
        files[v] = f
        info[v] = {"mm_per_px": round(mmpp, 4), "extent_mm": ext}
        tiles.append((v, img))
    cols = min(3, len(tiles))
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * size, rows * size), BG)
    dd = ImageDraw.Draw(sheet)
    for i, (v, img) in enumerate(tiles):
        x, y = (i % cols) * size, (i // cols) * size
        sheet.paste(img, (x, y))
        dd.text((x + 8, y + 6), f"{v}  {info[v]['extent_mm'][0]} x {info[v]['extent_mm'][1]} mm", fill=(40, 40, 40))
    sheet_f = out_dir / "sheet.png"
    sheet.save(sheet_f)
    rel = (lambda p: paths.rel(root, p)) if root else str
    return {"file": rel(path), "objects": [n for n, _, _ in meshes], "sheet": rel(sheet_f),
            "views": {v: dict(info[v], png=rel(files[v])) for v in views}}


def render_text(rep: dict) -> str:
    lines = [f"rendered {rep['file']} ({', '.join(rep['objects'])}) — contact sheet: {rep['sheet']} (read it to see every view)"]
    for v, i in rep["views"].items():
        lines.append(f"{v}: {i['png']} — {i['extent_mm'][0]} x {i['extent_mm'][1]} mm (right x up), {i['mm_per_px']} mm/px")
    return "\n".join(lines)
