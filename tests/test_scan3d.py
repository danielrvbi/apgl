import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from apg3d.config import ApgConfig
from conftest import REPO, cli, git, set_targets

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


def blender():
    return ApgConfig.from_dict({}).blender_exe()


needs_blender = pytest.mark.skipif(blender() is None, reason="no Blender executable")


@pytest.fixture(scope="session")
def blend_fixture(tmp_path_factory):
    exe = blender()
    if exe is None:
        pytest.skip("no Blender")
    from apg3d.scanners.blend import blender_env
    d = tmp_path_factory.mktemp("blend")
    out = d / "bracket.blend"
    subprocess.run([exe, "-b", "--factory-startup", "--python", str(REPO / "testdata/make_blend.py"), "--", str(out)],
                   check=True, capture_output=True, env={**blender_env(None), "HOME": str(d)})
    return out


def q(root, cypher, target=None):
    args = ["query", "--json", cypher] + (["--target", target] if target else [])
    _, out, _ = cli(root, *args)
    return json.loads(out)


def test_targeted_3mf_scan(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    make_3mf.bambu_project(project / "models/sub/bracket.3mf")
    make_3mf.simple_cube(project / "models/archive/old.3mf")  # target exclude
    make_3mf.simple_cube(project / "elsewhere/stray.3mf")  # outside the target
    make_3mf.simple_cube(project / "models/ignored.3mf")
    (project / ".gitignore").write_text((project / ".gitignore").read_text() + "models/ignored.3mf\n")

    _, out, _ = cli(project, "scan")
    assert "target models" in out and "2 Asset" in out
    assets = q(project, "MATCH (a:Asset) RETURN a.fqn AS fqn, a.code_type AS ct ORDER BY fqn")
    assert assets == [{"fqn": "models/cube.3mf", "ct": "print"}, {"fqn": "models/sub/bracket.3mf", "ct": "print"}]

    rows = q(project, "MATCH (b:BuildItem)-[:Builds]->(o:Object) OPTIONAL MATCH (b)-[:OnPlate]->(p:Plate) "
                      "RETURN o.name AS name, b.printable AS printable, p.number AS plate, o.dims_z AS z ORDER BY name")
    assert rows == [{"name": "Bracket", "printable": True, "plate": 1, "z": 20.0},
                    {"name": "Cube", "printable": True, "plate": None, "z": 20.0},
                    {"name": "Sheet", "printable": False, "plate": 2, "z": 0.0}]
    bad = q(project, "MATCH (o:Object)-[:Contains*0..3]->(:Object)-[:HasMesh]->(m:Mesh) WHERE NOT m.manifold "
                     "RETURN DISTINCT o.name AS name")
    assert {r["name"] for r in bad} >= {"Sheet"}
    prof = q(project, "MATCH (:Asset {fqn:'models/sub/bracket.3mf'})-[:ConfiguredBy]->(p:PrintProfile) "
                      "RETURN p.layer_height AS lh, p.printer AS printer")
    assert prof == [{"lh": 0.16, "printer": "Bambu Lab X1 Carbon"}]

    _, out, _ = cli(project, "scan")
    assert "up to date" in out
    make_3mf.simple_cube(project / "models/cube2.3mf", size=5)
    _, out, _ = cli(project, "scan")
    assert "3 Asset" in out


def test_multiple_targets_have_separate_graphs(project):
    make_3mf.simple_cube(project / "models/a.3mf")
    make_3mf.simple_cube(project / "fixtures/jig.3mf")
    set_targets(project, [
        {"name": "models", "include": ["models/**"], "scanners": ["3mf"]},
        {"name": "jigs", "include": ["fixtures"], "scanners": ["3mf"]},
    ])
    _, out, _ = cli(project, "scan", "--all")
    assert "target models" in out and "target jigs" in out
    assert q(project, "MATCH (a:Asset) RETURN a.fqn AS f") == [{"f": "models/a.3mf"}]
    assert q(project, "MATCH (a:Asset) RETURN a.fqn AS f", target="jigs") == [{"f": "fixtures/jig.3mf"}]
    assert (project / "apg/.trans/graphs/jigs/db.lbug").exists()
    _, out, _ = cli(project, "targets")
    assert "* models" in out and "jigs" in out


def test_unknown_scanner_refused(project):
    set_targets(project, [{"name": "m", "include": ["models/**"], "scanners": ["cobol"]}])
    rc, _, err = cli(project, "scan", check=False)
    assert rc == 1 and "no frontend for cobol" in err


@needs_blender
@pytest.mark.blender
def test_blend_scan(project, blend_fixture):
    (project / "models").mkdir(exist_ok=True)
    shutil.copy(blend_fixture, project / "models" / "bracket.blend")
    _, out, _ = cli(project, "scan")
    assert "blend" in out
    rows = q(project, "MATCH (o:Object)-[:HasMesh]->(m:Mesh) RETURN o.name AS name, m.manifold AS manifold, "
                      "m.triangles AS tris, round(m.volume, 0) AS vol ORDER BY name")
    assert rows[0]["name"] == "Bracket" and rows[0]["manifold"] is True and rows[0]["tris"] > 12
    assert 7800 < rows[0]["vol"] < 8000  # bevel shaved the corners of a 20 mm cube
    assert rows[1] == {"name": "Sheet", "manifold": False, "tris": 2, "vol": 0.0}
    mods = q(project, "MATCH (o:Object {name:'Bracket'})-[:HasModifier]->(m:Modifier) RETURN m.mod_type AS t, m.position AS i")
    assert mods == [{"t": "bevel", "i": 0}]
    tree = q(project, "MATCH (:Collection {name:'Parts'})-[:Contains]->(o:Object)-[:Contains]->(c:Object) "
                      "RETURN o.name AS parent, c.name AS child")
    assert tree == [{"parent": "Bracket", "child": "Sheet"}]
    mat = q(project, "MATCH (o:Object)-[:UsesMaterial]->(m:Material) RETURN o.name AS o, m.color AS c")
    assert mat == [{"o": "Bracket", "c": "#FF0000FF"}]
