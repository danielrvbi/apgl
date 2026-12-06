"""Parametric CAD through build123d: build/cache, STEP/BREP, validation, and the
complete CAD -> Graph -> 3MF (Bambu project) workflow, with a Blender-derived
object sharing the print project."""

import json
import sys
import zipfile

import pytest

pytest.importorskip("build123d")

from apgl.threed import cad_build, cad_model  # noqa: E402
from apgl.threed.checks import check  # noqa: E402
from apgl.threed.edit_3mf import from_mesh_dump  # noqa: E402
from apgl.threed.threemf_io import ThreeMF  # noqa: E402
from conftest import REPO, cli, set_targets  # noqa: E402

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.cad

CASE = {
    "format": "apgl-cad", "version": 1, "units": "mm",
    "params": {"width": {"value": 40, "min": 20, "max": 200}, "wall": {"value": 2.0, "min": 1.2},
               "inner": {"expr": "width - 2*wall"}, "h": 20, "pin_r": {"value": 1.5, "min": 0.5}},
    "parts": {
        "Case": {"material": {"name": "PETG", "color": "#2266FF"}, "expect": {"max_dims": [210, 210, 210]},
                 "features": [
                     {"id": "body", "op": "box", "size": ["width", "width", "h"]},
                     {"id": "cavity", "op": "box", "size": ["inner", "inner", "h"], "at": [0, 0, "wall"],
                      "mode": "subtract"},
                     {"id": "round", "op": "fillet", "radius": 1, "select": "edges|Z"}]},
        "Pin": {"features": [{"id": "rod", "op": "cylinder", "radius": "pin_r", "height": 8}]},
        "Lid": {"features": [
            {"id": "plate", "op": "box", "size": ["width", "width", "wall"]},
            {"id": "lip", "op": "box", "size": ["inner - 0.4", "inner - 0.4", 3], "at": [0, 0, "wall"]},
            {"id": "vent", "op": "subtract", "part": "Pin", "at": [10, 10, -1]}]},
    },
    "exports": [{"path": "prints/case.3mf", "parts": ["Case", "Lid"], "into": "prints/base.3mf"},
                {"path": "prints/case.step", "parts": ["Case"]}],
}


def q(root, cypher):
    _, out, _ = cli(root, "query", "--json", cypher)
    return json.loads(out)


def cube_dump(name, size=10.0):
    v, t = make_3mf.cube(size)
    return {"objects": [{"name": name, "vertices": [c for p in v for c in p], "triangles": [i for f in t for i in f]}]}


@pytest.fixture
def cad_project(project):
    set_targets(project, [{"name": "models", "include": ["models/**", "prints/**"], "scanners": ["3mf", "cad"]}])
    (project / "models").mkdir()
    (project / "prints").mkdir()
    return project


# --------------------------------------------------------------------- build

def test_build_cache_and_incremental_regeneration(tmp_path):
    p = tmp_path / "case.cad.json"
    raw = json.loads(json.dumps(CASE))
    raw["exports"] = [{"path": "case.step", "parts": ["Case"]}]
    p.write_text(json.dumps(raw))
    r = cad_build.build(p, tmp_path)
    assert sorted(r.built) == ["Case", "Lid", "Pin"] and not r.failed and r.exports == ["case.step"]
    s = r.stats["Case"]
    assert s["valid"] and s["closed"] and s["solids"] == 1 and s["dims"] == [40.0, 40.0, 20.0]
    corner = 1 - 3.14159265 / 4  # r=1 fillet: removed on the 4 outer edges (h 20), added on the 4 inner (h 18)
    assert s["volume"] == pytest.approx(40 * 40 * 20 - 36 * 36 * 18 - 4 * corner * 20 + 4 * corner * 18, abs=0.01)
    r = cad_build.build(p, tmp_path)
    assert r.built == [] and sorted(r.cached) == ["Case", "Lid", "Pin"] and r.unchanged_exports == ["case.step"]
    m = cad_model.load(p)
    cad_model.set_param(m, "pin_r", "2")
    m.save()
    r = cad_build.build(p, tmp_path)
    assert r.built == ["Pin", "Lid"] and r.cached == ["Case"]  # Case never sees pin_r
    assert r.unchanged_exports == ["case.step"]  # the STEP holds only Case
    assert r.stats["Pin"]["dims"][:2] == [4.0, 4.0]
    names = [n for n, _ in cad_build.load_brep_file(tmp_path / "case.step")]
    assert names == ["Case"]


def test_reexport_keeps_stamped_profile_and_material(tmp_path):
    """A rebuild rewrites a template-less .3mf in place: the slicer profile and a material assigned in the
    package survive; objects this source stops exporting are dropped."""
    from apgl.threed.edit_3mf import op_set_material, op_set_profile

    p = tmp_path / "case.cad.json"
    raw = json.loads(json.dumps(CASE))
    raw["exports"] = [{"path": "plain.3mf", "parts": ["Case", "Pin"]}]
    p.write_text(json.dumps(raw))
    cad_build.build(p, tmp_path)
    out = tmp_path / "plain.3mf"
    m = ThreeMF.load(out)
    op_set_profile(m, {"layer_height": "0.2", "wall_loops": "3"})
    op_set_material(m, "Pin", "PLA", "#808080")
    m.save(out)

    mod = cad_model.load(p)
    cad_model.set_param(mod, "pin_r", "2")
    mod.save()
    r = cad_build.build(p, tmp_path)
    assert r.exports == ["plain.3mf"]
    m = ThreeMF.load(out)
    cfg = json.loads(m.entries["Metadata/project_settings.config"])
    assert cfg["layer_height"] in ("0.2", ["0.2"]) and cfg["wall_loops"] in ("3", ["3"])
    names = {m.display_name(o): o for (part, _), o in m.objects.items() if part == m.root_part}
    assert set(names) == {"Case", "Pin"} and names["Pin"].elem.get("pid") is not None

    raw = json.loads(p.read_text())
    raw["exports"] = [{"path": "plain.3mf", "parts": ["Case"]}]
    p.write_text(json.dumps(raw))
    cad_build.build(p, tmp_path)
    m = ThreeMF.load(out)
    assert {m.display_name(o) for (part, _), o in m.objects.items() if part == m.root_part} == {"Case"}
    assert "Metadata/project_settings.config" in m.entries


def test_script_import_and_brep_roundtrip(tmp_path):
    raw = {"format": "apgl-cad", "version": 1, "units": "mm", "params": {"t": 3},
           "parts": {"Block": {"features": [{"id": "b", "op": "box", "size": [10, 10, 10]}]},
                     "Gen": {"features": [{"id": "s", "op": "script",
                                           "code": "result = PARTS['Block'] + Pos(10, 0, 0) * Box(5, 5, P['t'])",
                                           "inputs": {"params": ["t"], "parts": ["Block"]}}]}},
           "exports": [{"path": "block.brep", "parts": ["Block"]}]}
    p = tmp_path / "gen.cad.json"
    p.write_text(json.dumps(raw))
    r = cad_build.build(p, tmp_path)
    assert not r.failed and r.stats["Gen"]["volume"] == pytest.approx(1000 + 75, abs=0.01)
    imp = {"format": "apgl-cad", "version": 1, "units": "mm", "params": {},
           "parts": {"Copy": {"features": [{"id": "i", "op": "import", "file": "block.brep", "at": [0, 0, 5]}]}}}
    p2 = tmp_path / "imp.cad.json"
    p2.write_text(json.dumps(imp))
    r2 = cad_build.build(p2, tmp_path)
    assert r2.stats["Copy"]["bbox_min"][2] == pytest.approx(5.0)
    # a script that forgets `result` fails its part only
    raw["parts"]["Gen"]["features"][0]["code"] = "x = 1"
    p.write_text(json.dumps(raw))
    r = cad_build.build(p, tmp_path)
    assert "must assign `result`" in r.failed["Gen"] and "Block" in r.cached


# ---------------------------------------------------------------- validation

def test_validation_catches_bad_geometry_and_bounds(tmp_path):
    raw = json.loads(json.dumps(CASE))
    raw["exports"] = []
    raw["parts"]["Bad"] = {"features": [{"id": "b", "op": "box", "size": [10, 10, 10]},
                                        {"id": "f", "op": "fillet", "radius": 20}]}
    raw["parts"]["Two"] = {"features": [{"id": "a", "op": "box", "size": [5, 5, 5]},
                                        {"id": "b", "op": "box", "size": [5, 5, 5], "at": [20, 0, 0]}]}
    raw["parts"]["Case"]["expect"] = {"max_dims": [30, 30, 30]}
    raw["params"]["wall"]["value"] = 1.0  # below min 1.2
    p = tmp_path / "bad.cad.json"
    p.write_text(json.dumps(raw))
    rep = check(p, root=tmp_path)
    assert not rep["ok"]
    assert "parameter wall = 1 is below its min 1.2" in rep["issues"]
    by = {o["name"]: o for o in rep["objects"]}
    assert any("build failed" in i and "Bad#f (fillet)" in i for i in by["Bad"]["issues"])
    assert any("2 solids" in i for i in by["Two"]["issues"])
    assert any("exceed expected max_dims" in i for i in by["Case"]["issues"])
    assert by["Pin"]["issues"] == [] and by["Pin"]["brep"]["valid"] and by["Pin"]["manifold"]


# ------------------------------------------------------ CAD -> Graph -> 3MF

def test_cad_to_graph_to_bambu_3mf_workflow(cad_project):
    root = cad_project
    # A Bambu Studio project that already holds a Blender-exported object (Knob)
    make_3mf.bambu_project(root / "prints/template.3mf")
    from_mesh_dump(str(root / "prints/base.3mf"), cube_dump("Knob"), "models/knob.blend",
                   base=str(root / "prints/template.3mf"))
    (root / "models/case.cad.json").write_text(json.dumps(CASE, indent=2))

    _, out, _ = cli(root, "cad", "build", "models/case.cad.json")
    assert "built Case, Pin, Lid" in out and "wrote prints/case.3mf, prints/case.step" in out

    # the 3MF: Bambu settings/plates/thumbnail byte-preserved, Blender object kept, CAD objects stamped
    with zipfile.ZipFile(root / "prints/template.3mf") as a, zipfile.ZipFile(root / "prints/case.3mf") as b:
        for name in ("Metadata/project_settings.config", "Metadata/plate_1.png"):
            assert a.read(name) == b.read(name), name
    pkg = ThreeMF.load(root / "prints/case.3mf")
    assert pkg.metadata["apgl:source"] == "models/knob.blend,models/case.cad.json"
    objs = {pkg.display_name(o): o for o in pkg.objects.values()}
    assert {"Bracket", "Sheet", "Knob", "Case", "Lid"} <= set(objs)
    assert objs["Knob"].metadata["apgl:source"] == "models/knob.blend::Knob"
    assert objs["Case"].metadata["apgl:source"] == "models/case.cad.json::Case"

    rep = check(root / "prints/case.3mf", ["Case", "Lid"], root=root)
    assert rep["ok"], rep  # manifold, on the bed, inside the X1's 256 mm volume
    _, out, _ = cli(root, "mesh", "check", "models/case.cad.json")
    assert "OK" in out.splitlines()[0]

    _, out, _ = cli(root, "scan")
    assert "cad" in out
    # CAD structure in the graph
    params = q(root, "MATCH (p:Parameter) RETURN p.name AS n, p.value AS v, p.expr AS e ORDER BY n")
    assert {"n": "inner", "v": 36.0, "e": "width - 2*wall"} in params
    uses = q(root, "MATCH (f:Feature)-[:UsesParameter]->(p:Parameter {name: 'pin_r'}) RETURN f.fqn AS f")
    assert uses == [{"f": "models/case.cad.json::Pin#rod"}]
    chain = q(root, "MATCH (p:Parameter {name: 'inner'})-[:UsesParameter]->(d:Parameter) RETURN d.name AS dep ORDER BY dep")
    assert chain == [{"dep": "wall"}, {"dep": "width"}]
    feats = q(root, "MATCH (o:Object {fqn: 'models/case.cad.json::Case'})-[:HasFeature]->(f:Feature) "
                    "RETURN f.name AS id, f.op AS op, f.mode AS mode ORDER BY f.position")
    assert feats == [{"id": "body", "op": "box", "mode": "add"}, {"id": "cavity", "op": "box", "mode": "subtract"},
                     {"id": "round", "op": "fillet", "mode": "add"}]
    dep = q(root, "MATCH (:Feature {fqn: 'models/case.cad.json::Lid#vent'})-[:DependsOn]->(o:Object) RETURN o.fqn AS o")
    assert dep == [{"o": "models/case.cad.json::Pin"}]
    solid = q(root, "MATCH (o:Object {obj_type: 'cad_part'})-[:HasSolid]->(s:Solid) "
                    "RETURN o.name AS n, s.valid AS valid, s.closed AS closed, s.solids AS k ORDER BY n")
    assert solid == [{"n": n, "valid": True, "closed": True, "k": 1} for n in ("Case", "Lid", "Pin")]
    mesh = q(root, "MATCH (o:Object {fqn: 'models/case.cad.json::Case'})-[:HasMesh]->(m:Mesh) "
                   "RETURN m.manifold AS ok, m.dims_x AS x")
    assert mesh == [{"ok": True, "x": 40.0}]
    # derived representations, at asset and object level (identities preserved)
    derived = q(root, "MATCH (d:Asset)-[:DerivedFrom]->(s:Asset) RETURN d.fqn AS dst, s.fqn AS src ORDER BY dst")
    assert derived == [{"dst": "prints/case.3mf", "src": "models/case.cad.json"},
                       {"dst": "prints/case.step", "src": "models/case.cad.json"}]
    objs = q(root, "MATCH (d:Object)-[:DerivedFrom]->(s:Object) RETURN d.fqn AS dst, s.fqn AS src ORDER BY dst")
    assert objs == [{"dst": "prints/case.3mf::Case", "src": "models/case.cad.json::Case"},
                    {"dst": "prints/case.3mf::Lid", "src": "models/case.cad.json::Lid"}]
    knob = q(root, "MATCH (o:Object {fqn: 'prints/case.3mf::Knob'}) RETURN o.properties AS p")
    assert "models/knob.blend::Knob" in knob[0]["p"]  # the Blender object keeps its identity in the shared print
    step = q(root, "MATCH (a:Asset {fqn: 'prints/case.step'})-[:Contains]->(o:Object)-[:HasSolid]->(s:Solid) "
                   "RETURN a.format AS f, o.name AS n, s.valid AS v")
    assert step == [{"f": "step", "n": "Case", "v": True}]

    # a parametric change regenerates only what it touches, and the graph follows on rescan
    _, out, _ = cli(root, "cad", "set-param", "models/case.cad.json", "pin_r=2")
    assert "impact: params pin_r; parts Pin, Lid; exports prints/case.3mf" in out
    assert "built Pin, Lid; cache hits Case" in out
    assert "wrote prints/case.3mf" in out and "up to date prints/case.step" in out
    _, out, _ = cli(root, "scan")
    pin = q(root, "MATCH (p:Parameter {name: 'pin_r'}) RETURN p.value AS v")
    assert pin == [{"v": 2.0}]
    dims = q(root, "MATCH (o:Object {fqn: 'models/case.cad.json::Pin'})-[:HasSolid]->(s:Solid) "
                   "RETURN o.dims_x AS x, s.volume AS v")
    assert dims[0]["x"] == 4.0 and dims[0]["v"] == pytest.approx(3.14159265 * 4 * 8, abs=0.01)

    # graph reader and plan targets
    _, out, _ = cli(root, "tool", "apg_cad_params", input=json.dumps(
        {"input": {"path": "models/case.cad.json", "directory": str(root)}}))
    assert "pin_r" in out and "prints/case.3mf" in out and "Lid,2,vent,subtract,subtract" in out


def test_cad_tools_edit_and_refusal(cad_project):
    root = cad_project

    def tool(name, inp):
        _, out, _ = cli(root, "tool", name, input=json.dumps({"input": {**inp, "directory": str(root)}}))
        return out

    out = tool("apg_cad_edit", {"file": "models/bolt.cad.json", "op": "new", "args": ["--param", "d=6"]})
    assert "created" in out
    tool("apg_cad_edit", {"file": "models/bolt.cad.json", "op": "add-part", "args": ["Bolt"]})
    out = tool("apg_cad_edit", {"file": "models/bolt.cad.json", "op": "add-feature",
                                "args": ["Bolt", '{"op": "cylinder", "radius": "d/2", "height": 20}']})
    assert "added feature Bolt#cylinder1" in out and "built Bolt" in out
    out = tool("apg_cad_edit", {"file": "models/bolt.cad.json", "op": "add-feature",
                                "args": ["Bolt", '{"op": "fillet", "radius": "missing"}']})
    assert "unknown parameter 'missing'" in out
    assert "missing" not in (root / "models/bolt.cad.json").read_text()
    batch = json.dumps([["add-param", "len", "20"], ["update-feature", "Bolt", "cylinder1", '{"height": "len"}']])
    out = tool("apg_cad_edit", {"file": "models/bolt.cad.json", "op": "batch", "args": [batch]})
    assert "batch of 2 ops" in out, out
    out = tool("apg_cad_export", {"file": "models/bolt.cad.json", "out": "prints/bolt.3mf"})
    assert "wrote 1 objects" in out
    out = tool("apg_mesh_check", {"file": "prints/bolt.3mf"})
    assert "OK" in out.splitlines()[0]


def test_batch_bounds_replace_and_atomicity(cad_project):
    root = cad_project
    f = "models/bolt2.cad.json"
    cli(root, "cad", "new", f, "--param", "d=6", "--param", "old=1")
    cli(root, "cad", "add-part", f, "Bolt", "--no-build")
    cli(root, "cad", "add-feature", f, "Bolt", '{"op": "cylinder", "radius": "old", "height": 20}', "--no-build")
    # the old dance: rm-param of a still-referenced param is refused one-by-one ...
    assert cli(root, "cad", "rm-param", f, "old", "--no-build", check=False)[0] != 0
    # ... but a batch applies the whole sequence, validating once at the end
    ops = json.dumps([["update-feature", "Bolt", "cylinder1", '{"radius": "new_r"}'],
                      ["add-param", "new_r", "3", "--min", "1"], ["rm-param", "old"]])
    _, out, _ = cli(root, "cad", "batch", f, ops, "--no-build")
    assert "batch of 3 ops" in out
    text = (root / f).read_text()
    assert "new_r" in text and '"old"' not in text
    # an invalid batch writes nothing
    before = (root / f).read_text()
    bad = json.dumps([["add-param", "z", "1"], ["rm-param", "new_r"]])
    assert cli(root, "cad", "batch", f, bad, "--no-build", check=False)[0] != 0
    assert (root / f).read_text() == before
    # bounds can be narrowed/cleared; add-param --replace overwrites
    cli(root, "cad", "set-param", f, "new_r=", "--min", "none", "--max", "9", "--no-build")
    p = json.loads((root / f).read_text())["params"]["new_r"]
    assert "min" not in p and p["max"] == 9.0 and p["value"] == 3
    cli(root, "cad", "add-param", f, "new_r", "4", "--replace", "--no-build")
    assert json.loads((root / f).read_text())["params"]["new_r"] == {"value": 4}


@pytest.mark.blender
def test_blender_and_cad_objects_share_one_print(cad_project):
    """A .blend and a .cad.json export into the same 3MF; the graph keeps both
    identities: package -> both sources, every object -> its own source object."""
    from apgl.config import ApgConfig
    if ApgConfig.from_dict({}).blender_exe() is None:
        pytest.skip("no Blender")
    root = cad_project
    set_targets(root, [{"name": "models", "include": ["models/**", "prints/**"], "scanners": ["3mf", "blend", "cad"]}])
    cli(root, "blend", "new", "models/knob.blend", "--code",
        "import bpy; bpy.ops.mesh.primitive_cube_add(size=10, location=(0, 0, 5)); bpy.context.object.name = 'Knob'")
    cli(root, "blend", "export-3mf", "models/knob.blend", "prints/mixed.3mf")
    raw = json.loads(json.dumps(CASE))
    raw["exports"] = [{"path": "prints/mixed.3mf", "parts": ["Case"], "into": "prints/mixed.3mf"}]
    (root / "models/case.cad.json").write_text(json.dumps(raw))
    cli(root, "cad", "build", "models/case.cad.json")
    cli(root, "scan")
    assets = q(root, "MATCH (d:Asset {fqn: 'prints/mixed.3mf'})-[:DerivedFrom]->(s:Asset) RETURN s.fqn AS src ORDER BY src")
    assert assets == [{"src": "models/case.cad.json"}, {"src": "models/knob.blend"}]
    objs = q(root, "MATCH (d:Object)-[:DerivedFrom]->(s:Object) WHERE d.path = 'prints/mixed.3mf' "
                   "RETURN d.name AS obj, s.fqn AS src, label(s) AS l ORDER BY obj")
    assert objs == [{"obj": "Case", "src": "models/case.cad.json::Case", "l": "Object"},
                    {"obj": "Knob", "src": "models/knob.blend::Knob", "l": "Object"}]
    kinds = q(root, "MATCH (s:Object) WHERE s.fqn IN ['models/case.cad.json::Case', 'models/knob.blend::Knob'] "
                    "RETURN s.fqn AS f, s.obj_type AS t ORDER BY f")
    assert kinds == [{"f": "models/case.cad.json::Case", "t": "cad_part"}, {"f": "models/knob.blend::Knob", "t": "mesh"}]
