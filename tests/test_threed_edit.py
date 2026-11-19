import json
import struct
import sys
import zipfile

import numpy as np
import pytest

from apg3d.config import ApgConfig
from apg3d.threed import edit_3mf as E
from apg3d.threed.checks import check
from apg3d.threed.threemf_io import ThreeMF, mesh_stats, read_stl
from conftest import REPO, cli

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

needs_blender = pytest.mark.skipif(ApgConfig.from_dict({}).blender_exe() is None, reason="no Blender")


def write_stl(path, v, t):
    with open(path, "wb") as fh:
        fh.write(b"\0" * 80 + struct.pack("<I", len(t)))
        for a, b, c in t:
            fh.write(struct.pack("<3f", 0, 0, 0))
            for i in (a, b, c):
                fh.write(struct.pack("<3f", *v[i]))
            fh.write(b"\0\0")


@pytest.mark.unit
def test_mesh_stats_cube_and_plane():
    v, t = make_3mf.cube(10)
    st = mesh_stats(v, t)
    assert st.manifold and st.watertight and st.volume == 1000.0 and st.dims == [10, 10, 10]
    st = mesh_stats(make_3mf.PLANE_V, make_3mf.PLANE_T)
    assert not st.manifold and st.boundary_edges == 4
    flipped = t.copy()
    flipped[0] = flipped[0][::-1]
    st = mesh_stats(v, flipped)
    assert st.manifold and not st.watertight


@pytest.mark.int
def test_3mf_edit_ops_roundtrip(tmp_path):
    p = tmp_path / "bracket.3mf"
    make_3mf.bambu_project(p)
    m = ThreeMF.load(p)
    E.op_transform(m, "Bracket", translate=[10, -5, 3])
    E.op_set_material(m, "Bracket", "PETG Blue", "#0000FF", extruder="2")
    E.op_set_profile(m, {"layer_height": "0.2", "filament_type": "PETG"})
    E.op_set_metadata(m, {"Designer": "agent"})
    E.op_rename(m, "Sheet", "Shim")
    m.save()
    m2 = ThreeMF.load(p)
    it = m2.items[0]
    assert list(it.transform[:3, 3]) == [138, 123, 3]
    br = E.find_object(m2, "Bracket")
    assert m2.material_of(br).name == "PETG Blue" and m2.material_of(br).color == "#0000FFFF"
    assert m2.object_settings["2"]["extruder"] == "2"
    assert m2.profiles["project"]["layer_height"] == "0.2" and m2.profiles["project"]["filament_type"] == ["PETG"]
    assert m2.metadata["Designer"] == "agent"
    assert E.find_object(m2, "Shim").id == "4"
    with zipfile.ZipFile(p) as z:
        assert z.read("Metadata/plate_1.png") == b"\x89PNG fake"  # untouched entry preserved
        assert "3D/Objects/object_1.model" in z.namelist()
    E.op_transform(m2, "Bracket", drop=True, center=[128, 128])
    m2.save()
    rep = check(p)
    br_rep = next(o for o in rep["objects"] if o["name"] == "Bracket")
    assert br_rep["on_bed"] and br_rep["fits"] and br_rep["issues"] == []
    assert rep["build_volume_mm"] == (256, 256, 256)
    shim = next(o for o in rep["objects"] if o["name"] == "Shim")
    assert any("not manifold" in i for i in shim["issues"]) and any("non-printable" in i for i in shim["issues"])
    assert not rep["ok"]
    E.op_remove_object(m2, "Shim")
    m2.save()
    assert [m2.display_name(o) for _, o in ThreeMF.load(p).item_objects()] == ["Bracket"]


@pytest.mark.int
def test_add_object_from_stl_and_merge(tmp_path):
    v, t = make_3mf.cube(15)
    stl = tmp_path / "c.stl"
    write_stl(stl, v, t)
    rv, rt = read_stl(stl)
    assert len(rv) == 8 and len(rt) == 12
    out = tmp_path / "plate.3mf"
    from apg3d.threed.threemf_io import new_model
    m = new_model(out)
    msg = E.op_add_object(m, "Block", stl=str(stl), translate=[50, 50, 0])
    assert "manifold=True" in msg
    m.save()
    a = tmp_path / "a.3mf"
    make_3mf.simple_cube(a)
    merged = tmp_path / "merged.3mf"
    E.op_merge(str(merged), [str(out), str(a)])
    mm = ThreeMF.load(merged)
    names = sorted(mm.display_name(o) for _, o in mm.item_objects())
    assert names == ["Block", "Cube"]
    rep = check(merged, bed=(200, 200, 200))
    assert rep["ok"], rep


@pytest.mark.e2e
def test_cli_and_tool(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    _, out, _ = cli(project, "3mf", "transform", "models/cube.3mf", "--object", "Cube", "--rotate-z", "90", "--drop")
    assert "item 0" in out
    rc, out, _ = cli(project, "mesh", "check", "models/cube.3mf")
    assert rc == 0 and "OK" in out
    rc, out, _ = cli(project, "tool", "apg_3mf_edit", input=json.dumps(
        {"input": {"file": "models/cube.3mf", "op": "set-profile", "args": ["layer_height=0.12"]}}))
    assert "layer_height=0.12" in out
    rc, out, _ = cli(project, "tool", "apg_3mf_edit", input=json.dumps(
        {"input": {"file": "models/cube.3mf", "op": "inspect"}}))
    assert json.loads(out)["objects"][0]["name"] == "Cube"
    rc, out, _ = cli(project, "tool", "apg_3mf_edit", input=json.dumps(
        {"input": {"file": "models/cube.3mf", "op": "transform", "args": ["--object", "Nope"]}}), check=False)
    assert rc == 1 or "no object 'Nope'" in out


@needs_blender
@pytest.mark.blender
@pytest.mark.e2e
def test_blend_generate_edit_export_loop(project):
    code = ("import bpy\n"
            "bpy.ops.mesh.primitive_cube_add(size=30, location=(0, 0, 15))\n"
            "bpy.context.active_object.name = 'Case'\n")
    rc, out, _ = cli(project, "tool", "apg_blend_new", input=json.dumps({"input": {"file": "models/case.blend", "code": code}}))
    assert "created: Case" in out and "[30.0, 30.0, 30.0]" in out, out
    rc, out, _ = cli(project, "tool", "apg_blend_run", input=json.dumps({"input": {"file": "models/case.blend",
        "code": "ob=bpy.data.objects['Case']\nm=ob.modifiers.new('Fillet','BEVEL')\nm.width=2\nm.segments=3\nprint('beveled')"}}))
    assert "changed: Case" in out and "beveled" in out and "Fillet:bevel" in out, out
    rc, out, _ = cli(project, "tool", "apg_blend_run", input=json.dumps({"input": {"file": "models/case.blend",
        "code": "raise RuntimeError('boom')"}}))
    assert "ERROR" in out and "boom" in out
    rc, out, _ = cli(project, "tool", "apg_blend_export", input=json.dumps({"input": {"file": "models/case.blend",
        "out": "models/case.3mf"}}))
    assert "wrote 1 objects" in out
    rep = check(project / "models/case.3mf")
    case = rep["objects"][0]
    assert case["manifold"] and case["on_bed"] and 26000 < case["volume_mm3"] < 27000  # bevel shaved a 30mm cube
    rc, out, _ = cli(project, "mesh", "check", "models/case.blend", "--bed", "100,100,100")
    assert rc == 0 and "Case" in out
    cli(project, "scan")
    _, out, _ = cli(project, "query", "--json", "MATCH (a:Asset)-[:DerivedFrom]->(b:Asset) RETURN a.fqn AS a, b.fqn AS b")
    assert json.loads(out) == [{"a": "models/case.3mf", "b": "models/case.blend"}]
