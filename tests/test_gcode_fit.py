"""Printed hole/plug sizes and clearance from sliced G-code."""

import os
import zipfile
from pathlib import Path

import pytest

from apgl.threed import gcode_fit as G
from apgl.threed import measure_cmd


def _loop(x0, y0, x1, y1, e=0.1):
    return [f"G1 X{x0} Y{y0} F30000", f"G1 X{x1} Y{y0} E{e}", f"G1 X{x1} Y{y1} E{e}", f"G1 X{x0} Y{y1} E{e}",
            f"G1 X{x0} Y{y0 + 0.05} E{e}"]  # a seam gap, like the slicer leaves


def _gcode(path, layers, w=0.42):
    lines = ["G90", "M83", "; FEATURE: Custom", "G1 X5 Y5 E5"]  # a prime line before layer 1 is ignored
    z = 0.0
    for i, loops in enumerate(layers):
        h = 0.2 if i == 0 else 0.16
        z = round(z + h, 4)
        lines += ["; CHANGE_LAYER", f"; Z_HEIGHT: {z}", f"; LAYER_HEIGHT: {h}", "; FEATURE: Outer wall",
                  f"; LINE_WIDTH: {w}"]
        for lp in loops:
            lines += _loop(*lp)
    Path(path).write_text("\n".join(lines) + "\n")
    return path


@pytest.mark.unit
def test_plug_and_hole_sizes_and_fit(tmp_path):
    # plug: 5.3 x 12.8 printed (centreline 4.88 x 12.38 at w 0.42); its bed layer shrunk 0.15 per side
    plug = _gcode(tmp_path / "plug.gcode", [[(100.15, 100.15, 104.73, 112.23)]] +
                  [[(100, 100, 104.88, 112.38)]] * 6)
    # hole: 5.5 x 13.0 opening in a 30 x 30 plate (hole loop centreline 5.92 x 13.42)
    hole = _gcode(tmp_path / "hole.gcode", [[(50, 50, 80, 80), (61.79, 58.29, 67.71, 71.71)]] * 8)
    rep = G.fit(hole, (64.75, 65.0), plug, (102.4, 106.2))
    assert rep["plug"]["x"] == pytest.approx(5.3) and rep["plug"]["y"] == pytest.approx(12.8)
    assert rep["plug"]["first_layer"]["x"] == pytest.approx(5.0) and rep["plug"]["first_layer"]["is_bed_layer"]
    assert rep["plug"]["z"] == pytest.approx(0.2 + 6 * 0.16)
    assert rep["hole"]["x"] == pytest.approx(5.5) and rep["hole"]["y"] == pytest.approx(13.0)
    assert [p["clearance_per_side"] for p in rep["pairs"]] == [pytest.approx(0.1), pytest.approx(0.1)]
    assert "+0.100 mm per side" in G.render(rep)


@pytest.mark.unit
def test_side_notch_by_rays_and_layer_run(tmp_path):
    # a wall loop with a 5.5 mm notch cut into its +y side between layers 3 and 7 (z 0.52..1.16)
    w = 0.42
    full = [(0, 0, 40, 10)]
    lines = ["G90", "M83"]
    z = 0.0
    for i in range(10):
        h = 0.2 if i == 0 else 0.16
        z = round(z + h, 4)
        lines += ["; CHANGE_LAYER", f"; Z_HEIGHT: {z}", f"; LAYER_HEIGHT: {h}", "; FEATURE: Outer wall",
                  f"; LINE_WIDTH: {w}"]
        if 2 <= i <= 6:  # notch: x 17.25..22.75 printed, so centrelines at 17.04 / 22.96, 1.2 deep
            pts = [(0, 0), (40, 0), (40, 10), (22.96, 10), (22.96, 8.8), (17.04, 8.8), (17.04, 10), (0, 10), (0, 0.05)]
            lines += [f"G1 X{pts[0][0]} Y{pts[0][1]} F30000"] + [f"G1 X{x} Y{y} E0.1" for x, y in pts[1:]]
        else:
            lines += _loop(*full[0])
    f = tmp_path / "notch.gcode"
    f.write_text("\n".join(lines) + "\n")
    h = G.feature(G.parse(f), (20, 9.85), "hole")  # inside the 1-line wall's footprint where there is no notch
    assert h["x"] == pytest.approx(5.5) and h["how"].startswith("in-layer rays")
    assert (h["z_from"], h["z_to"], h["layers"]) == (pytest.approx(0.36), pytest.approx(1.16), 5)


@pytest.mark.unit
def test_parse_merges_same_z_blocks_and_arcs(tmp_path):
    f = tmp_path / "a.gcode"
    f.write_text("G90\nM83\n; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; LAYER_HEIGHT: 0.2\n; FEATURE: Outer wall\n"
                 "G1 X10 Y0 F30000\nG3 X-10 Y0 I-10 J0 E1\nG3 X10 Y0 I10 J0 E1\n"
                 "; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n; LAYER_HEIGHT: 0.2\n; FEATURE: Inner wall\nG1 X50 Y50\nG1 X60 Y50 E1\n")
    layers = G.parse(f)
    assert len(layers) == 1 and len(layers[0].paths) == 2
    circle = layers[0].paths[0]
    assert circle.closed() and len(circle.pts) > 100
    s = G.plug_size(layers[0], (0, 0))
    assert s["x"] == pytest.approx(20 + 0.4, abs=0.01)
    with pytest.raises(G.FitError, match="no hole"):
        G.feature(layers, (200, 200), "hole")


@pytest.mark.unit
def test_fit_cli(tmp_path, capsys):
    plug = _gcode(tmp_path / "p.gcode", [[(0, 0, 4.88, 12.38)]] * 3)
    hole = _gcode(tmp_path / "h.gcode", [[(50, 50, 80, 80), (61.79, 58.29, 67.71, 71.71)]] * 3)
    assert measure_cmd.main(["fit", "--hole", str(hole), "--hole-at", "64.75,65", "--plug", str(plug),
                             "--plug-at", "2,6"], tmp_path) == 0
    assert "+0.100 mm per side" in capsys.readouterr().out


GOLDEN = os.environ.get("APGL_GOLDEN_CLAWD")


@pytest.mark.slicer
@pytest.mark.skipif(not GOLDEN, reason="set APGL_GOLDEN_CLAWD to the claudeairpods project (local, CC BY-NC)")
def test_golden_clawd_eye_fit(tmp_path):
    """The glue-in eyes: 0.08–0.10 mm clearance per side in the sliced golden projects."""
    from apgl.threed import slice as S
    if not S.slicer_exe(None):
        pytest.skip("no Bambu Studio")
    root = Path(GOLDEN) / "models" / "print"
    case = S.slice_3mf(root / "clawd_case_print.3mf", tmp_path)["gcode"][0]
    eyes = S.slice_3mf(root / "clawd_eyes_print.3mf", tmp_path)["gcode"][0]
    rep = G.fit(tmp_path / case, (108.75, 120.4, 7.5), tmp_path / eyes, (145, 128), "x:x,z:y")
    c = [p["clearance_per_side"] for p in rep["pairs"]]
    assert all(0.07 <= x <= 0.11 for x in c), c
