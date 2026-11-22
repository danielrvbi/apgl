"""The `.cad.json` model, without OpenCascade: expressions, dependencies, impact, edits."""

import copy
import json

import pytest

from apgl.threed import cad_model as M
from apgl.threed.cad_model import CadError

pytestmark = pytest.mark.unit

BASE = {
    "format": "apgl-cad", "version": 1, "units": "mm",
    "params": {"width": {"value": 60, "min": 20, "max": 200}, "wall": {"value": 2.0, "min": 1.2},
               "inner": {"expr": "width - 2*wall"}, "h": 40, "pin_r": 1.5},
    "parts": {
        "Case": {"features": [
            {"id": "body", "op": "box", "size": ["width", "width", "h"]},
            {"id": "cavity", "op": "box", "size": ["inner", "inner", "h"], "at": [0, 0, "wall"], "mode": "subtract"},
            {"id": "round", "op": "fillet", "radius": 1, "select": "edges|Z"}]},
        "Lid": {"features": [
            {"id": "plate", "op": "box", "size": ["width", "width", "wall"], "at": [0, 0, "h"]},
            {"id": "fit", "op": "subtract", "part": "Case"}]},
        "Pin": {"features": [{"id": "rod", "op": "cylinder", "radius": "pin_r", "height": 10}]},
        "Clip": {"features": [{"id": "gen", "op": "script", "code": "result = Box(10, 5, P['wall'] * h)",
                               "inputs": {"params": ["wall"]}}]},
    },
    "exports": [{"path": "prints/case.3mf", "parts": ["Case", "Lid"]}, {"path": "out/pin.step", "parts": ["Pin"]}],
}


def model(tmp_path, raw=None):
    p = tmp_path / "case.cad.json"
    p.write_text(json.dumps(raw or BASE))
    return M.load(p)


def test_expressions():
    v = {"a": 2.0, "b": 3.0}
    assert M.eval_expr("a * b + 1", v) == 7.0
    assert M.eval_expr("max(a, b) ** 2 - -1", v) == 10.0
    assert M.eval_expr(4, v) == 4.0
    assert M.expr_names("min(a, c) + pi") == {"a", "c"}
    for bad in ("__import__('os')", "a.b", "a if b else 0", "[a]"):
        with pytest.raises(CadError):
            M.eval_expr(bad, v)
    with pytest.raises(CadError, match="unknown parameter"):
        M.eval_expr("zz", v)
    with pytest.raises(CadError, match="division by zero"):
        M.eval_expr("a / 0", v)


def test_values_cycles_and_bounds(tmp_path):
    m = model(tmp_path)
    assert m.values()["inner"] == 56.0 and m.violations() == []
    raw = copy.deepcopy(BASE)
    raw["params"]["wall"] = {"expr": "inner / 10"}
    with pytest.raises(CadError, match="parameter cycle"):
        model(tmp_path, raw)
    raw = copy.deepcopy(BASE)
    raw["params"]["width"]["value"] = 10
    assert model(tmp_path, raw).violations() == ["parameter width = 10 is below its min 20"]


def test_validation_messages(tmp_path):
    raw = copy.deepcopy(BASE)
    raw["parts"]["Case"]["features"][0]["sizee"] = 1
    raw["parts"]["Case"]["features"][2]["select"] = "edges|W"
    raw["parts"]["Lid"]["features"][1]["part"] = "Nope"
    raw["parts"]["Pin"]["features"].insert(0, {"id": "f", "op": "fillet", "radius": 1})
    raw["exports"].append({"path": "x.obj"})
    p = tmp_path / "bad.cad.json"
    p.write_text(json.dumps(raw))
    errs = M.load(p, strict=False).errors
    text = "\n".join(errs)
    assert "unknown keys ['sizee']" in text and "select must be" in text and "unknown part 'Nope'" in text
    assert "first feature must create material" in text and "format must be" in text
    with pytest.raises(CadError):
        M.load(p)


def test_dependencies_and_impact(tmp_path):
    m = model(tmp_path)
    assert m.part_order().index("Case") < m.part_order().index("Lid")
    assert m.part_refs("Lid") == ({"width", "wall", "h"}, {"Case"}, set())
    # script: only the declared inputs count (the code's `h` is not a dependency)
    assert m.part_refs("Clip") == ({"wall"}, set(), set())
    a = m.affected(["wall"])
    assert a["params"] == ["inner", "wall"]
    assert a["parts"] == ["Case", "Lid", "Clip"]
    assert "Lid#fit" in a["features"] and "Case#round" not in a["features"]
    assert a["exports"] == ["prints/case.3mf"]
    assert m.affected(["pin_r"]) == {"params": ["pin_r"], "features": ["Pin#rod"], "parts": ["Pin"],
                                    "exports": ["out/pin.step"]}
    assert m.affected(["h"])["parts"] == ["Case", "Lid"]  # Clip's code mentions h but does not declare it


def test_edits_roundtrip_and_refusals(tmp_path):
    m = model(tmp_path)
    M.set_param(m, "wall", "2.5")
    M.set_param(m, "h", "width / 2")
    M.add_param(m, "gap", "0.2", min=0)
    fid = M.add_feature(m, "Lid", {"op": "chamfer", "length": "gap", "select": ">Z"})
    assert fid == "chamfer1"
    M.update_feature(m, "Case", "round", {"radius": "wall / 2"})
    M.add_part(m, "Foot", {"name": "TPU", "color": "#111111"})
    M.add_feature(m, "Foot", {"op": "cylinder", "radius": 4, "height": 2})
    M.add_export(m, "prints/case.3mf", ["Case", "Lid", "Foot"], into="prints/template.3mf")
    m.save()
    again = M.load(m.path)
    assert again.values()["wall"] == 2.5 and again.values()["h"] == 30.0
    assert list(again.params()) == ["width", "wall", "inner", "h", "pin_r", "gap"]  # key order kept
    assert [f["id"] for f in again.features("Lid")] == ["plate", "fit", "chamfer1"]
    assert again.exports()[-1] == {"path": "prints/case.3mf", "parts": ["Case", "Lid", "Foot"],
                                   "into": "prints/template.3mf"}
    assert len(again.exports()) == 2
    with pytest.raises(CadError, match="below its min"):
        M.set_param(again, "width", "5")
    assert M.load(m.path).values()["width"] == 60  # refused edit not saved, and in memory reverted
    with pytest.raises(CadError, match="still used by"):
        M.rm_param(again, "gap")
    with pytest.raises(CadError, match="still used by Lid#fit"):
        M.rm_part(again, "Case")
    with pytest.raises(CadError, match="unknown parameter"):
        M.add_feature(again, "Pin", {"op": "fillet", "radius": "nope"})
    with pytest.raises(CadError, match="id and op are fixed"):
        M.update_feature(again, "Pin", "rod", {"op": "box"})
    before = again.dumps()
    with pytest.raises(CadError):
        M.update_feature(again, "Pin", "rod", {"radius": "1/0"})
    assert again.dumps() == before
    M.rm_feature(again, "Lid", "chamfer1")
    M.rm_param(again, "gap")
    assert "gap" not in again.params()
