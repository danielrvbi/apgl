import json
import sys

import pytest

from conftest import REPO, cli

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


def tool(root, _tool, **inp):
    rc, out, err = cli(root, "tool", _tool, input=json.dumps({"input": inp, "agent": "codebase-navigator"}), check=False)
    assert rc == 0, err
    return out.strip()


@pytest.fixture
def scanned(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    make_3mf.bambu_project(project / "models/bracket.3mf")
    cli(project, "scan")
    return project


def test_registry_rendered_into_kit(project):
    spec = json.loads((project / ".opencode/lib/apg3d-tools.json").read_text())
    names = {t["name"] for t in spec["tools"]}
    assert {"apg_query", "apg_assets", "apg_object", "apg_callers", "apg_scan"} <= names
    q = next(t for t in spec["tools"] if t["name"] == "apg_query")
    assert q["input"]["required"] == ["cypher"] and "directory" in q["input"]["properties"]


def test_read_tools(scanned):
    out = tool(scanned, "apg_assets")
    assert "models/bracket.3mf" in out and str(scanned) in out  # rebased to absolute
    out = tool(scanned, "apg_objects", nonManifoldOnly="true")
    assert "Sheet" not in out.splitlines()[0] and len(out.splitlines()) >= 2  # header + the object3 plane mesh
    out = tool(scanned, "apg_object", fqn="models/cube.3mf::Cube")
    assert "mesh:" in out and "True" in out or "true" in out
    out = tool(scanned, "apg_asset", path=str(scanned / "models/bracket.3mf"))
    assert "Plate" in out and "PrintProfile" in out and "Bracket" in out
    out = tool(scanned, "apg_print_profile", path="models/bracket.3mf", key="wall_loops")
    assert "wall_loops = '3'" in out
    out = tool(scanned, "apg_find_symbol", name="Bracket")
    assert "Object" in out
    out = tool(scanned, "apg_query", cypher="MATCH (m:Mesh) RETURN count(m) AS n")
    assert out.splitlines() == ["n", "3"]
    out = tool(scanned, "apg_query", cypher="MATCH (m:Mesh) DETACH DELETE m")
    assert out.startswith("Error: apg_query is read-only")
    out = tool(scanned, "apg_targets")
    assert out.splitlines()[1].startswith("models,True")


def test_injection_is_inert(scanned):
    out = tool(scanned, "apg_object", fqn="x'}) MATCH (n) DETACH DELETE n //")
    assert "no such object" in out
    assert "3" in tool(scanned, "apg_query", cypher="MATCH (m:Mesh) RETURN count(m)")
