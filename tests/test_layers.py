import json
import sys

import pytest

from apgl.layers.node_file import load_all
from apgl.layers.validate import ModelError, validate_edge
from apgl.spec_lint import lint, wording_warning
from conftest import REPO, cli, git

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


@pytest.fixture
def mutable(project):
    p = project / "apg/config.json"
    d = json.loads(p.read_text())
    d["allow_main_mutations"] = True
    p.write_text(json.dumps(d, indent=2))
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "init apgl")
    make_3mf.simple_cube(project / "models/cube.3mf")
    cli(project, "scan")
    return project


SPEC = [
    ("node", "add", "requirements", "stakeholder", "maker", "--body", "The maker prints parts at home."),
    ("node", "add", "requirements", "requirement", "printable-cube", "--body", "A calibration cube prints on a 256 mm bed."),
    ("edge", "add", "requires", "requirements.stakeholder.maker", "requirements.requirement.printable-cube"),
    ("node", "add", "domain", "group", "calibration", "--prop", "attribute=core"),
    ("node", "add", "domain", "service", "calibrate", "--body", "Calibration prints a reference cube."),
    ("edge", "add", "contains", "domain.group.calibration", "domain.service.calibrate"),
    ("edge", "add", "driven-by", "domain.service.calibrate", "requirements.requirement.printable-cube"),
    ("node", "add", "solution", "system", "print-farm"),
    ("node", "add", "solution", "container", "models", "--prop", "kind=app"),
    ("node", "add", "solution", "component", "cube-part", "--body", "The cube part is a 20 mm calibration cube."),
    ("node", "add", "solution", "role", "printed-part", "--prop", "applies-to=both"),
    ("edge", "add", "contains", "solution.system.print-farm", "solution.container.models"),
    ("edge", "add", "contains", "solution.container.models", "solution.component.cube-part"),
    ("edge", "add", "is-role", "solution.container.models", "solution.role.printed-part"),
    ("edge", "add", "is-role", "solution.component.cube-part", "solution.role.printed-part"),
    ("edge", "add", "realises", "solution.component.cube-part", "domain.service.calibrate"),
    ("edge", "add", "implemented-by", "solution.component.cube-part", "models/cube.3mf::Cube"),
    ("node", "add", "implementation", "note", "cube-orientation", "--body", "Printed flat on its base face."),
    ("edge", "add", "details", "implementation.note.cube-orientation", "models/cube.3mf::Cube"),
]


def test_spec_lifecycle(mutable):
    rc, _, err = cli(mutable, "node", "add", "requirements", "stakeholder", "x", check=False)
    assert rc == 1 and "no live session" in err
    cli(mutable, "session", "start")
    for args in SPEC:
        cli(mutable, *args)
    errors, adv = lint(mutable)
    assert errors == [], errors
    # both halves written
    comp = json.loads((mutable / "apg/layers/solution/component/cube-part.json").read_text())
    svc = json.loads((mutable / "apg/layers/domain/service/calibrate.json").read_text())
    assert {"kind": "realises", "target": "domain.service.calibrate", "properties": {}} in comp["out"]
    assert {"kind": "realises", "source": "solution.component.cube-part", "properties": {}} in svc["in"]
    # graph re-projected without a rescan
    _, out, _ = cli(mutable, "query", "--json",
                    "MATCH (c:Component)-[:SpecImplementedBy]->(o:Object) MATCH (n:Note)-[:Details]->(o) RETURN c.fqn AS c, o.fqn AS o, n.body AS note")
    assert json.loads(out) == [{"c": "solution.component.cube-part", "o": "models/cube.3mf::Cube",
                                "note": "Printed flat on its base face."}]
    # refused mutations leave nothing behind
    rc, _, err = cli(mutable, "edge", "add", "requires", "solution.component.cube-part", "requirements.requirement.printable-cube", check=False)
    assert rc == 1 and "invalid `requires` edge" in err
    rc, _, err = cli(mutable, "node", "add", "domain", "entity", "thing", check=False)
    assert rc == 1 and "Entity requires `kind`" in err
    rc, _, err = cli(mutable, "node", "add", "requirements", "requirement", "Bad_Name", check=False)
    assert rc == 1 and "allowlist" in err
    rc, _, err = cli(mutable, "session", "end", check=False)
    assert rc == 1 and "unsaved files" in err
    _, out, _ = cli(mutable, "session", "save")
    assert out.startswith("saved")
    log = git(mutable, "log", "-1", "--format=%s%n%b", "--name-only")
    assert log.startswith("apg: graph mutation (apg/layers/")
    assert "apg/layers/solution/component/cube-part.json" in log
    cli(mutable, "session", "end")
    # rescan keeps the spec joined to the asset
    cli(mutable, "scan", "--force")
    _, out, _ = cli(mutable, "query", "MATCH (c:Component)-[:SpecImplementedBy]->(o) RETURN count(o)")
    assert out.splitlines()[1] == "1"


def test_abort_restores(mutable):
    cli(mutable, "session", "start")
    cli(mutable, "node", "add", "requirements", "stakeholder", "temp", "--body", "Temporary.")
    assert (mutable / "apg/layers/requirements/stakeholder/temp.json").exists()
    cli(mutable, "session", "abort")
    assert not (mutable / "apg/layers/requirements/stakeholder/temp.json").exists()
    _, out, _ = cli(mutable, "query", "MATCH (s:Stakeholder) RETURN count(s)")
    assert out.splitlines()[1] == "0"


def test_spec_drift_detected(mutable):
    cli(mutable, "session", "start")
    for args in SPEC[:17]:
        cli(mutable, *args)
    cli(mutable, "session", "save")
    cli(mutable, "session", "end")
    from apgl.threed import edit_3mf as E
    from apgl.threed.threemf_io import ThreeMF
    m = ThreeMF.load(mutable / "models/cube.3mf")
    E.op_rename(m, "Cube", "Block")
    m.save()
    rc, _, err = cli(mutable, "scan", check=False)
    assert rc == 1 and "spec drift" in err and "models/cube.3mf::Cube" in err


def test_lint_cardinalities_and_wording(mutable):
    cli(mutable, "session", "start")
    cli(mutable, "node", "add", "domain", "service", "orphan", "--body", "It will not be realised.")
    errors, adv = lint(mutable)
    assert any("must be contained by exactly one Group" in e for e in errors)
    assert any("is `driven-by` no Requirement" in e for e in errors)
    assert any("domain.service.orphan" in a for a in adv)
    assert wording_warning("The part is printed flat.") is None
    assert wording_warning("It must not warp.") is not None
    # the tool surfaces every violation, not only the count
    rc, out, err = cli(mutable, "tool", "apg_spec_lint", input=json.dumps({"input": {}, "agent": "spec-writer"}), check=False)
    assert rc == 0, err
    assert "violation(s)" in out and "error:" in out and "must be contained by exactly one Group" in out, out


@pytest.mark.unit
def test_edge_matrix():
    validate_edge("realises", "solution.component.a", "domain.service.b")
    validate_edge("implemented-by", "solution.component.a", "models/a.blend::Part")
    validate_edge("applies-to", "implementation.constraint.wall", "3mf")
    for bad in [("realises", "domain.service.b", "solution.component.a"),
                ("implemented-by", "solution.component.a", "domain.service.b"),
                ("details", "implementation.note.n", "implementation.note.m"),
                ("applies-to", "implementation.constraint.c", "fortran")]:
        with pytest.raises(ModelError):
            validate_edge(*bad)
