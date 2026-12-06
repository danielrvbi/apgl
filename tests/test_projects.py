import json
import sys

import pytest

from conftest import REPO, cli, git
from test_layers import SPEC

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


@pytest.fixture
def main_repo(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "init apgl + cube")
    cli(project, "scan")
    return project


def test_project_lifecycle(main_repo):
    m = main_repo
    rc, _, err = cli(m, "session", "start", check=False)
    assert rc == 1 and "main checkout" in err
    _, out, _ = cli(m, "project", "start", "cube-spec")
    wt = m / "apg/.worktrees/cube-spec"
    assert str(wt) in out and (wt / "apg/.trans/graphs/models/db.lbug").exists()
    assert git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip() == "cube-spec"
    rc, _, err = cli(m, "project", "start", "Bad Name", check=False)
    assert rc == 1

    # spec work in the worktree (one session, one commit)
    cli(wt, "session", "start")
    for args in SPEC:
        cli(wt, *args)
    _, out, _ = cli(wt, "query", "MATCH (c:Component)-[:SpecImplementedBy]->(o:Object) RETURN o.fqn")
    assert "models/cube.3mf::Cube" in out
    rc, _, err = cli(m, "project", "merge", "cube-spec", check=False)
    assert rc == 1 and "live session" in err
    cli(wt, "session", "save")
    cli(wt, "session", "end")
    # an implementer-style asset edit, committed in the worktree
    from test_plans import cover_spec
    cover_spec(wt, "cube-spec")
    cli(wt, "3mf", "set-profile", "models/cube.3mf", "layer_height=0.12")
    git(wt, "commit", "-q", "-am", "cube: 0.12 mm layers")
    cli(wt, "scan")
    cli(wt, "plan", "done", "cube-spec", "1.1")
    assert not (m / "apg/layers/solution").exists()  # main untouched until merge

    _, out, _ = cli(m, "project", "merge", "cube-spec")
    assert "Merged project `cube-spec`" in out and "target models" in out
    assert (m / "apg/layers/solution/component/cube-part.json").exists()
    assert not wt.exists() and "cube-spec" not in git(m, "branch")
    _, out, _ = cli(m, "query", "--json", "MATCH (a:Asset)-[:ConfiguredBy]->(p:PrintProfile) RETURN p.layer_height AS lh")
    assert json.loads(out) == [{"lh": 0.12}]
    _, out, _ = cli(m, "query", "MATCH (c:Component) RETURN count(c)")
    assert out.splitlines()[1] == "1"


def test_merge_strength_gate(main_repo):
    m = main_repo
    cli(m, "project", "start", "unclaimed")
    wt = m / "apg/.worktrees/unclaimed"
    cli(wt, "session", "start")
    for args in SPEC:
        if args[2] == "implemented-by":
            continue
        cli(wt, *args)
    cli(wt, "session", "save")
    cli(wt, "session", "end")
    rc, _, err = cli(m, "project", "merge", "unclaimed", check=False)
    assert rc == 1 and "has no `implemented-by` claim" in err
    rc, _, err = cli(m, "project", "delete", "unclaimed", check=False)
    assert rc == 1 and "unmerged" in err
    cli(m, "project", "delete", "unclaimed", "--force")
    assert not wt.exists()


def test_start_requires_fresh_clean_main(main_repo):
    m = main_repo
    (m / "notes.txt").write_text("dirty\n")
    rc, _, err = cli(m, "project", "start", "p1", check=False)
    assert rc == 1 and "dirty" in err
    git(m, "add", "notes.txt")
    git(m, "commit", "-q", "-m", "notes")
    rc, _, err = cli(m, "project", "start", "p1", check=False)
    assert rc == 1 and "stale" in err
    cli(m, "scan")
    cli(m, "project", "start", "p1")


def test_start_records_flow(main_repo):
    m = main_repo
    cli(m, "scan")
    rc, _, err = cli(m, "project", "start", "p-bad", "--flow", "turbo", check=False)
    assert rc == 1 and "flow `turbo` is invalid" in err
    rc, _, err = cli(m, "project", "start", "p-bad", "--flow", check=False)
    assert rc == 1 and "--flow needs a value" in err
    _, out, _ = cli(m, "project", "start", "p-lite", "--flow", "lite")
    assert "flow: lite" in out
    assert (m / "apg/.worktrees/p-lite/apg/.scratch/flow").read_text().strip() == "lite"
    cli(m, "project", "start", "p-full")
    _, out, _ = cli(m, "project", "list")
    rows = out.strip().splitlines()
    assert rows[0] == "project,worktree,branch_exists,flow"
    assert any(r.startswith("p-lite,") and r.endswith(",lite") for r in rows)
    assert any(r.startswith("p-full,") and r.endswith(",full") for r in rows)
