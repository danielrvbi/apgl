import json
import sys

import pytest

from conftest import REPO, cli, git
from test_layers import SPEC

sys.path.insert(0, str(REPO / "testdata"))
import make_3mf  # noqa: E402

pytestmark = pytest.mark.e2e


def tool(root, _tool, **inp):
    rc, out, err = cli(root, "tool", _tool, input=json.dumps({"input": inp, "agent": "codebase-navigator"}), check=False)
    assert rc == 0, err
    return out.strip()


def cover_spec(wt, project):
    """A one-phase plan that satisfies the spec's requirement and touches its claim."""
    assert "Added plan" in tool(wt, "apg_plan_add", project=project, title="Cube", strategy="single phase")
    tool(wt, "apg_plan_add", project=project, kind="phase", number="1", title="Cube spec", deliverable="spec'd cube",
         satisfies=["printable-cube"])
    out = tool(wt, "apg_plan_add", project=project, kind="task", phaseNumber="1", taskNumber="1", title="tune cube",
               assignedTo="agent.codebase-navigator", implements="solution.component.cube-part",
               operations=[{"kind": "object", "verb": "modifies", "target": "models/cube.3mf::Cube"}])
    assert "Added task" in out, out


@pytest.fixture
def worktree(project):
    make_3mf.simple_cube(project / "models/cube.3mf")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "init")
    cli(project, "scan")
    cli(project, "project", "start", "lid")
    wt = project / "apg/.worktrees/lid"
    cli(wt, "session", "start")
    for args in SPEC:
        cli(wt, *args)
    cli(wt, "session", "save")
    cli(wt, "session", "end")
    return project, wt


def test_plan_execute_review_verify_merge(worktree):
    main, wt = worktree
    p = "lid"
    rc, _, err = cli(main, "plan", "add", p, check=False)
    assert rc == 1 and "inside its worktree" in err
    cover_spec(wt, p)
    out = tool(wt, "apg_plan_add", project=p, kind="planned", fqn="models/cube.3mf::Lid", plannedKind="object", name="Lid")
    assert "Added planned object" in out
    out = tool(wt, "apg_plan_add", project=p, kind="task", phaseNumber="1", taskNumber="2", title="add the lid",
               assignedTo="agent.codebase-navigator",
               operations=[{"kind": "object", "verb": "creates", "target": "models/cube.3mf::Lid"}])
    assert "Added task" in out
    bad = tool(wt, "apg_plan_add", project=p, kind="task", phaseNumber="1", taskNumber="3", title="x",
               assignedTo="agent.ghost-implementer")
    assert bad.startswith("Error:") and "not an agent" in bad
    bad = tool(wt, "apg_plan_add", project=p, kind="task", phaseNumber="1", taskNumber="3", title="x",
               assignedTo="agent.codebase-navigator", operations=[{"kind": "object", "verb": "modifies", "target": "models/cube.3mf::Nope"}])
    assert "no live scanned Object" in bad
    # planned node is visible in the graph right away
    _, out, _ = cli(wt, "query", "MATCH (o:Object) WHERE o.status = 'planned' RETURN o.fqn")
    assert "models/cube.3mf::Lid" in out
    assert "not realized" in tool(wt, "apg_plan_verify", project=p)

    # implementer: add the lid, commit; done is refused until the navigator rescans
    cli(wt, "3mf", "add-object", "models/cube.3mf", "--name", "Lid", "--from", str(wt / "models/cube.3mf"),
        "--from-object", "Cube", "--translate", "40,0,0")
    git(wt, "commit", "-q", "-am", "cube: add lid (phase-1 task-2)")
    assert "stale" in tool(wt, "apg_plan_done", project=p, task="1.2")
    tool(wt, "apg_scan")
    assert "done" in tool(wt, "apg_plan_done", project=p, task="1.2")
    assert "done" in tool(wt, "apg_plan_done", project=p, task="plan.phase-01.task-1")
    _, out, _ = cli(wt, "query", "--json", "MATCH (o:Object {fqn:'models/cube.3mf::Lid'}) RETURN o.status AS s")
    assert json.loads(out) == [{"s": None}]  # the scan replaced the planned node with the real one

    # review loop blocks the milestone
    fb = tool(wt, "apg_review_add", target=f"{p}/plan.phase-01.task-2", body="lid must sit on the bed")
    assert "lid/feedback-1" in fb
    assert "unresolved review feedback" in tool(wt, "apg_plan_complete", project=p, phaseNumber="1")
    assert "only actioned" in tool(wt, "apg_review_resolve", feedback="lid/feedback-1")
    tool(wt, "apg_review_action", feedback="lid/feedback-1", disposition="fix")
    tool(wt, "apg_review_reject", feedback="lid/feedback-1")
    tool(wt, "apg_review_action", feedback="lid/feedback-1", disposition="fix")
    assert "resolved" in tool(wt, "apg_review_resolve", feedback="lid/feedback-1")
    assert "Completed phase 1" in tool(wt, "apg_plan_complete", project=p, phaseNumber="1")
    obj_fb = tool(wt, "apg_review_add", target="models/cube.3mf::Lid", body="check overhangs")
    assert "lid/feedback-2" in obj_fb and (wt / "apg/.trans/implementation/lid.jsonl").exists()
    assert "unresolved review feedback" in tool(wt, "apg_plan_verify", project=p)
    tool(wt, "apg_review_action", feedback="lid/feedback-2", disposition="wont-fix")
    tool(wt, "apg_review_resolve", feedback="lid/feedback-2")

    assert "Verify gate passed" in tool(wt, "apg_plan_verify", project=p)
    md = tool(wt, "apg_plan_render", project=p)
    assert "- [x] **task-2** add the lid" in md and "object create `models/cube.3mf::Lid`" in md
    assert "1/2 done" not in tool(wt, "apg_plan", project=p) and "2/2 done" in tool(wt, "apg_plan", project=p)
    assert "unsatisfied requirements: none" in tool(wt, "apg_plan_phases", project=p)
    out = tool(main, "apg_project", action="merge", name=p)
    assert "Merged project `lid`" in out, out
    _, out, _ = cli(main, "query", "MATCH (o:Object) RETURN o.name ORDER BY o.name")
    assert out.splitlines()[1:] == ["Cube", "Lid"]


def test_coverage_gate(worktree):
    _, wt = worktree
    tool(wt, "apg_plan_add", project="lid", title="empty")
    out = tool(wt, "apg_plan_verify", project="lid")
    assert "coverage incomplete" in out and "models/cube.3mf::Cube" in out and "printable-cube" in out
