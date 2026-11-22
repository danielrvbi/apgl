"""apg_render / apg_render_compare: pure-Python views, silhouettes and reference comparison."""

import json
import sys

import numpy as np
import pytest
from PIL import Image, ImageDraw

from apgl.threed import image_ref, render
from apgl.threed.checks import meshes_of
from conftest import REPO, cli

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.unit


def _png(path, draw, size=400, mode="L"):
    im = Image.new(mode, (size, size), 255 if mode == "L" else (255, 255, 255, 0))
    draw(ImageDraw.Draw(im))
    im.save(path)
    return path


def test_render_views_and_silhouette(tmp_path):
    f = tmp_path / "cube.3mf"
    make_3mf.simple_cube(f)
    rep = render.render(f, tmp_path, size=256)
    assert set(rep["views"]) == {"front", "right", "top", "iso", "back", "left"}
    assert (tmp_path / rep["sheet"]).exists() and rep["views"]["front"]["extent_mm"] == [20.0, 20.0]
    img = np.array(Image.open(tmp_path / rep["views"]["iso"]["png"]).convert("L"))
    assert img.min() < 200 and img[0, 0] > 240  # something drawn, background at the corner
    sil, mmpp = render.silhouette(meshes_of(f), "front", size=200)
    ys, xs = np.nonzero(sil)
    h, w = np.ptp(ys) + 1, np.ptp(xs) + 1
    assert abs(h - w) <= 1 and sil[ys.min():ys.max() + 1, xs.min():xs.max() + 1].mean() > 0.99  # a filled square
    assert mmpp == pytest.approx(20 / (h - 1), rel=0.03)


def test_compare_square_vs_circle(tmp_path):
    f = tmp_path / "cube.3mf"
    make_3mf.simple_cube(f)
    sq = _png(tmp_path / "square.png", lambda d: d.rectangle((100, 120, 260, 280), fill=0))
    circ = _png(tmp_path / "circle.png", lambda d: d.ellipse((100, 100, 300, 300), fill=0))
    good = image_ref.compare_file(f, sq, "front", tmp_path)
    assert good["iou"] > 0.97 and good["aspect_delta_pct"] < 2 and not good["grid"]
    bad = image_ref.compare_file(f, circ, "front", tmp_path)
    assert 0.6 < bad["iou"] < 0.85 and {"top-left", "bottom-right"} <= set(bad["grid"])
    assert bad["grid"]["top-left"]["extra_pct"] > 5  # the cube's corner is where the circle has nothing
    assert (tmp_path / bad["diff_png"]).exists()


def test_masks_alpha_light_object_and_holes(tmp_path):
    rgba = _png(tmp_path / "a.png", lambda d: d.rectangle((50, 50, 150, 100), fill=(0, 0, 0, 255)), mode="RGBA")
    m = image_ref.load_mask(rgba)
    assert m.sum() == pytest.approx(101 * 51, rel=0.02)
    light = tmp_path / "light.png"
    im = Image.new("L", (200, 200), 10)
    ImageDraw.Draw(im).ellipse((40, 40, 160, 160), fill=230)
    ImageDraw.Draw(im).ellipse((80, 80, 120, 120), fill=10)
    im.save(light)
    filled = image_ref.load_mask(light)
    holed = image_ref.load_mask(light, holes=True)
    assert filled[100, 100] and not holed[100, 100] and not filled[5, 5]


def test_cad_render_matches_its_export(tmp_path):
    pytest.importorskip("build123d")
    from apgl.threed import cad_build
    p = tmp_path / "plate.cad.json"
    p.write_text(json.dumps({"format": "apgl-cad", "version": 1, "units": "mm", "params": {"w": 40},
                             "parts": {"Plate": {"features": [{"id": "b", "op": "box", "size": ["w", 20, 5]}]}},
                             "exports": [{"path": "plate.3mf"}]}))
    cad_build.build(p, tmp_path)
    a, _ = render.silhouette(meshes_of(p, root=tmp_path), "top", size=200)
    b, _ = render.silhouette(meshes_of(tmp_path / "plate.3mf"), "top", size=200)
    assert image_ref.compare(a, b)["iou"] > 0.99


def test_tools_registered(tmp_path, project):
    f = project / "models/cube.3mf"
    f.parent.mkdir(exist_ok=True)
    make_3mf.simple_cube(f)
    rc, out, err = cli(project, "tool", "apg_render", input=json.dumps({"input": {"file": "models/cube.3mf", "views": ["front"]},
                                                                       "agent": "codebase-navigator"}), check=False)
    assert rc == 0 and "front" in out and "20.0 x 20.0 mm" in out, (out, err)
