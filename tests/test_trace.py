"""apg_image_trace: logo/silhouette -> extrude features -> a valid solid of the right area."""

import json
import math

import numpy as np
import pytest
from PIL import Image, ImageDraw

from apgl.threed import trace as T

pytestmark = pytest.mark.unit


def _ring(path, island=False):
    im = Image.new("L", (600, 600), 255)
    d = ImageDraw.Draw(im)
    d.ellipse((50, 50, 550, 550), fill=0)
    d.ellipse((175, 175, 425, 425), fill=255)
    if island:
        d.ellipse((250, 250, 350, 350), fill=0)
    im.save(path)
    return path


def test_loops_orientation_and_saddle():
    import numpy as np
    m = np.zeros((4, 4), bool)
    m[1, 1] = m[2, 2] = True  # diagonal touch: two separate pixels, not one figure-eight
    loops = T._loops(m)
    assert len(loops) == 2 and all(len(lp) == 4 for lp in loops)


def test_ring_features(tmp_path):
    rep = T.trace(_ring(tmp_path / "ring.png"), width_mm=50)
    assert (rep["outer"], rep["holes"]) == (1, 1) and rep["size_mm"] == [50.0, 50.0]
    add, hole = rep["features"]
    assert add["op"] == "extrude" and add.get("mode", "add") == "add" and hole["mode"] == "subtract"
    assert T.area(np.array(add["profile"]["points"])) > 0 > T.area(np.array(hole["profile"]["points"])[::-1])
    with pytest.raises(ValueError, match="no material"):
        T.trace(_ring(tmp_path / "r2.png"), width_mm=50, min_area_mm2=1e9)


@pytest.mark.cad
@pytest.mark.parametrize("island", [False, True])
def test_traced_part_builds(tmp_path, island):
    pytest.importorskip("build123d")
    from apgl.threed import cad_build
    rep = T.trace_file(_ring(tmp_path / "logo.png", island), tmp_path, width_mm=50)
    assert rep["output"] == "apg/.trans/trace/logo.json"
    data = json.loads((tmp_path / rep["output"]).read_text())
    p = tmp_path / "logo.cad.json"
    p.write_text(json.dumps({"format": "apgl-cad", "version": 1, "units": "mm", "params": data["params"],
                             "parts": {"Logo": {"features": data["features"]}}, "exports": []}))
    if island:
        from apgl.threed import cad_model
        m = cad_model.load(p)
        cad_model.set_expect(m, "Logo", {"solids": 2})
        m.save()
        with pytest.raises(cad_model.CadError, match="expect keys"):
            cad_model.set_expect(cad_model.load(p), "Logo", {"solid": 2})
    st = cad_build.build(p, tmp_path).stats["Logo"]
    want = math.pi * (25 ** 2 - 12.5 ** 2) + (math.pi * 5 ** 2 if island else 0)
    assert st["valid"] and st["closed"] and st["solids"] == (2 if island else 1)
    assert st["volume"] / 3 == pytest.approx(want, rel=0.01)
    from apgl.threed.checks import check
    assert check(p, root=tmp_path)["ok"]  # the declared solid count satisfies the mesh check
    from apgl.threed import image_ref
    exp = tmp_path / "logo.3mf"
    from apgl.threed import cad_model as CM
    model = CM.load(p)
    cad_build.export(cad_build.Evaluator(model, tmp_path), model, ["Logo"], exp)
    kept = image_ref.compare_file(exp, tmp_path / "logo.png", "top", tmp_path, holes=True)
    outer = image_ref.compare_file(exp, tmp_path / "logo.png", "top", tmp_path)
    assert kept["iou"] > 0.97 and outer["iou"] > 0.97  # consistent either way
