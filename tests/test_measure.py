"""apg_measure: ray-cast wall thickness / depth and cross-section feature sizes."""

import os
import sys
from pathlib import Path

import numpy as np
import pytest

from apgl.threed import measure as M
from apgl.threed import measure_cmd
from apgl.threed.threemf_io import add_mesh_object, new_model
from conftest import REPO

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402


def _box(tmp_path, depth=1.2, name="box.3mf"):
    f = tmp_path / name
    m = new_model(f)
    v, t = make_3mf.pocket_box(depth=depth)
    add_mesh_object(m, "Box", v, t)
    m.save()
    return f


@pytest.mark.unit
def test_pocket_size_and_depth(tmp_path):
    rep = M.measure(_box(tmp_path), "pocket", "10,15,10")
    assert (rep["width"], rep["height"], rep["depth"]) == (5.5, 13.0, 1.2)
    assert rep["size"] == "5.50 x 13.00 x 1.20 mm" and rep["axes"] == ["x", "y"]


@pytest.mark.unit
def test_ray_wall_thickness(tmp_path):
    f = _box(tmp_path, depth=10 - 2.07)  # pocket floor 2.07 mm thick
    rep = M.measure(f, "ray", "10,15,9", along="-z")
    assert rep["first_hit"] == pytest.approx(9 - 2.07) and rep["wall"]["thickness"] == pytest.approx(2.07)
    side = M.measure(f, "ray", "10,15,5", along="1,0,0")  # pocket wall at x 12.75 to the outside at 20
    assert side["wall"]["thickness"] == pytest.approx(7.25)
    inside = M.measure(f, "ray", "1,1,1", along="+x")  # starting inside the material
    assert inside["wall"]["from"] == 0.0 and inside["wall"]["thickness"] == pytest.approx(19.0)
    assert M.measure(f, "ray", "10,15,20", along="+z")["first_hit"] is None


@pytest.mark.unit
def test_section_picks_the_smallest_outline_around_the_point(tmp_path):
    f = _box(tmp_path)
    rep = M.measure(f, "section", "10,15,9.5")
    assert (rep["feature"]["width"], rep["feature"]["height"]) == (5.5, 13.0)
    assert len(rep["loops_around"]) == 2  # the pocket and the outer wall
    rep = M.measure(f, "section", "10,15,5", plane="xz")
    assert (rep["feature"]["width"], rep["feature"]["height"]) == (20.0, 10.0) and rep["axes"] == ["x", "z"]
    assert M.measure(f, "section", "50,50,5")["feature"] is None


@pytest.mark.unit
def test_spans_and_hits_math():
    assert M.spans([(1.0, 1), (3.0, -1), (5.0, 1), (6.0, -1)]) == [(1.0, 3.0), (5.0, 6.0)]
    assert M.spans([(2.0, -1), (4.0, 1), (5.0, -1)]) == [(0.0, 2.0), (4.0, 5.0)]
    v, t = make_3mf.cube(10.0)
    h = M.ray_hits(v.astype(float), t, np.array([5.0, 5.0, -5.0]), np.array([0, 0, 1.0]))
    assert h == [(5.0, 1), (15.0, -1)]  # the diagonal edge is crossed once, not twice
    assert M.direction("-y").tolist() == [0, -1, 0]
    with pytest.raises(M.MeasureError):
        M.direction("0,0,0")


@pytest.mark.unit
def test_cli_and_errors(tmp_path, capsys):
    f = _box(tmp_path)
    assert measure_cmd.main(["pocket", str(f), "--at", "10,15,10"], tmp_path) == 0
    assert "5.50 x 13.00 x 1.20 mm" in capsys.readouterr().out
    with pytest.raises(M.MeasureError, match="no floor"):
        M.measure(f, "pocket", "50,50,10")
    with pytest.raises(M.MeasureError, match="no objects"):
        M.measure(f, "ray", "0,0,0", along="+z", objects=["Nope"])


GOLDEN = os.environ.get("APGL_GOLDEN_CLAWD")


@pytest.mark.blender
@pytest.mark.skipif(not GOLDEN, reason="set APGL_GOLDEN_CLAWD to the claudeairpods project (local, CC BY-NC)")
def test_golden_clawd_pocket_and_wall():
    """Handoff acceptance: the eye pocket on the case front and the back (wireless charging) wall."""
    from apgl.config import ApgConfig
    if not ApgConfig.from_dict({}).blender_exe():
        pytest.skip("no Blender")
    blend = Path(GOLDEN) / "models" / "clawd_case.blend"
    for x in (-19.25, 19.25):
        p = M.measure(blend, "pocket", f"{x},-14.02,26.5", normal="-y", objects=["Bottom"])
        assert p["size"] == "5.50 x 13.00 x 1.20 mm"
    wall = M.measure(blend, "ray", "0,0,15", along="+y", objects=["Bottom"])["wall"]
    assert round(wall["thickness"], 2) == 2.07
