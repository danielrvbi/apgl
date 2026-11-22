"""Reference images: foreground masks and silhouette comparison against a model view.

A reference photo/drawing has no absolute scale, so the comparison is shape-only: both masks are
cropped to their bounding boxes and the reference is scaled to the model's height (keeping its
aspect ratio). It returns IoU, the aspect ratios and a 3x3 grid of missing/extra material, plus a
diff PNG (red = in the reference but not the model, blue = in the model but not the reference).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

MAX_SIDE = 1600
CELLS = ["top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom", "bottom-right"]


def otsu(gray: np.ndarray) -> float:
    hist = np.bincount(gray.ravel(), minlength=256).astype(float)
    p = hist / max(hist.sum(), 1)
    omega = np.cumsum(p)
    mu = np.cumsum(p * np.arange(256))
    with np.errstate(divide="ignore", invalid="ignore"):
        sb = (mu[-1] * omega - mu) ** 2 / (omega * (1 - omega))
    return float(np.nanargmax(sb))


def fill_holes(mask: np.ndarray) -> np.ndarray:
    """Material = everything not reachable from the border through background."""
    from PIL import Image, ImageDraw
    h, w = mask.shape
    img = Image.new("L", (w + 2, h + 2), 0)
    img.paste(Image.fromarray((mask * 255).astype(np.uint8)), (1, 1))
    ImageDraw.floodfill(img, (0, 0), 128)
    a = np.array(img)[1:-1, 1:-1]
    return a != 128


def load_mask(path: Path, threshold: float | None = None, invert: bool = False, holes: bool = False) -> np.ndarray:
    """Foreground mask (True = object). Alpha channel when the image has transparency; otherwise
    an Otsu (or given 0-255) threshold, with the background taken as the border's majority class.
    `holes=False` fills interior holes (silhouette); `True` keeps them (tracing)."""
    from PIL import Image
    im = Image.open(path)
    im.load()
    if max(im.size) > MAX_SIDE:
        k = MAX_SIDE / max(im.size)
        im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.LANCZOS)
    mask = None
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        a = np.array(im.convert("RGBA"))[:, :, 3]
        if a.min() < 250:
            mask = a > 127
    if mask is None:
        g = np.array(im.convert("L"))
        t = otsu(g) if threshold is None else float(threshold)
        mask = g <= t
        border = np.concatenate([mask[0], mask[-1], mask[:, 0], mask[:, -1]])
        if border.mean() > 0.5:  # the border is mostly "dark": the object is the light part
            mask = ~mask
    if invert:
        mask = ~mask
    if not mask.any():
        raise ValueError(f"{path}: no foreground found (try `threshold` or `invert`)")
    return mask if holes else fill_holes(mask)


def crop(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(mask)
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _resize(mask: np.ndarray, w: int, h: int) -> np.ndarray:
    from PIL import Image
    return np.array(Image.fromarray((mask * 255).astype(np.uint8)).resize((max(1, w), max(1, h)), Image.BILINEAR)) > 127


def compare(model: np.ndarray, ref: np.ndarray, diff_png: Path | None = None) -> dict:
    m, r = crop(model), crop(ref)
    mh, mw = m.shape
    rh, rw = r.shape
    r = _resize(r, round(rw * mh / rh), mh)
    w = max(mw, r.shape[1])
    cm = np.zeros((mh, w), bool)
    cr = np.zeros((mh, w), bool)
    cm[:, (w - mw) // 2:(w - mw) // 2 + mw] = m
    cr[:, (w - r.shape[1]) // 2:(w - r.shape[1]) // 2 + r.shape[1]] = r
    inter, union = (cm & cr).sum(), (cm | cr).sum()
    missing, extra = cr & ~cm, cm & ~cr
    grid = {}
    ys = np.linspace(0, mh, 4).astype(int)
    xs = np.linspace(0, w, 4).astype(int)
    for i in range(3):
        for j in range(3):
            sl = (slice(ys[i], ys[i + 1]), slice(xs[j], xs[j + 1]))
            area = max(1, (ys[i + 1] - ys[i]) * (xs[j + 1] - xs[j]))
            mi, ex = missing[sl].sum() / area * 100, extra[sl].sum() / area * 100
            if mi >= 1 or ex >= 1:
                grid[CELLS[i * 3 + j]] = {"missing_pct": round(float(mi), 1), "extra_pct": round(float(ex), 1)}
    if diff_png is not None:
        from PIL import Image
        img = np.full((mh, w, 3), 250, np.uint8)
        img[cm & cr] = (150, 150, 150)
        img[missing] = (220, 40, 40)
        img[extra] = (40, 90, 220)
        diff_png.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(img).save(diff_png)
    return {"iou": round(float(inter / max(union, 1)), 4),
            "aspect_model": round(mw / mh, 4), "aspect_ref": round(rw / rh, 4),
            "aspect_delta_pct": round(abs(mw / mh - rw / rh) / (rw / rh) * 100, 2),
            "grid": grid}


def compare_file(model_file: Path, image: Path, view: str, root: Path | None, threshold: float | None = None,
                 invert: bool = False, objects: list[str] | None = None, holes: bool = False) -> dict:
    """`holes=False` compares outer silhouettes (robust for photos: highlights never read as holes);
    `holes=True` keeps through-holes on both sides (clean drawings, logos, cut-outs)."""
    from .. import paths
    from .checks import meshes_of
    from .render import silhouette
    sil, _ = silhouette(meshes_of(model_file, objects, root), view)
    if not holes:
        sil = fill_holes(sil)
    ref = load_mask(image, threshold, invert, holes=holes)
    out = (root or model_file.parent) / paths.TRANS / "render" / model_file.name.split(".")[0] / f"compare-{view}-{image.stem}.png"
    rep = compare(sil, ref, out)
    rel = (lambda p: paths.rel(root, p)) if root else str
    rep.update({"file": rel(model_file), "image": rel(image), "view": view, "holes": holes, "diff_png": rel(out)})
    return rep


def compare_text(rep: dict) -> str:
    lines = [f"{rep['file']} [{rep['view']}{', holes kept' if rep.get('holes') else ', outer silhouette'}] vs {rep['image']}: "
             f"IoU {rep['iou']}, aspect model {rep['aspect_model']} "
             f"vs reference {rep['aspect_ref']} ({rep['aspect_delta_pct']} % off)"]
    if rep["grid"]:
        lines.append("regions (share of the cell): " + "; ".join(
            f"{k}: {v['missing_pct']} % missing, {v['extra_pct']} % extra" for k, v in rep["grid"].items()))
    else:
        lines.append("regions: no cell differs by 1 % or more")
    lines.append(f"diff: {rep['diff_png']} (red = in the reference, not the model; blue = in the model, not the reference)")
    return "\n".join(lines)
