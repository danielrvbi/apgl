"""The transient phased plan (port of apg `src/plan_cmd/`).

FQNs: plan `<p>/plan`, phase `<p>/plan.phase-NN`, task `<p>/plan.phase-NN.task-K`,
note `<p>/plan.note-N`. Edges: Contains plan->phase->task, Gates phase->prereq,
Satisfies phase->requirement, assigned-to task->agent, implements task->component,
`<kind>_<verb>` task->target (kinds module|file|struct|function|asset|object|parameter;
verbs create|modify|delete|move|rename; a move/rename destination is the `target`
edge). Planned nodes (`planned_node`) declare implementation that does not exist
yet; a scan that finds the real node replaces them.

Mutations run inside the project's own worktree. `done` additionally requires a
fresh branch graph (rescan after the implementer's commit). `complete` is a
milestone (all tasks done, phase/task feedback resolved). `verify` is the
pre-merge coherence gate.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from .. import paths, session, specs
from ..config import ApgConfig
from ..layers.catalog import is_authored

KINDS = ["module", "file", "struct", "function", "asset", "object", "parameter"]
VERBS = {"creates": "create", "modifies": "modify", "deletes": "delete", "moves": "move", "renames": "rename"}
OP_LABEL = {"module": "Module", "file": "File", "struct": "Struct", "function": "Function", "asset": "Asset",
            "object": "Object", "parameter": "Parameter"}


class PlanError(RuntimeError):
    pass


# ----------------------------------------------------------------- identities

def plan_fqn(p): return f"{p}/plan"
def phase_fqn(p, n): return f"{p}/plan.phase-{int(n):02d}"
def task_fqn(p, n, k): return f"{p}/plan.phase-{int(n):02d}.task-{int(k)}"


def norm_task(project: str, t: str) -> str:
    if t.startswith(f"{project}/"):
        return t
    if t.startswith("plan.phase-"):
        return f"{project}/{t}"
    m = re.fullmatch(r"(\d+)\.(\d+)", t)
    if m:
        return task_fqn(project, m.group(1), m.group(2))
    raise PlanError(f"task `{t}` is not a task FQN (<project>/plan.phase-NN.task-K, plan.phase-NN.task-K or N.K)")


# ---------------------------------------------------------------------- store

class Plan:
    def __init__(self, root: Path, project: str):
        self.root, self.project = root, project
        self.path = specs.plan_path(root, project)
        self.recs = specs.read_jsonl(self.path)

    def nodes(self, t: str) -> list[dict]:
        return [r for r in self.recs if r["type"] == t]

    def node(self, t: str, fqn: str) -> dict | None:
        return next((r for r in self.recs if r["type"] == t and r.get("fqn") == fqn), None)

    def edges(self, t: str | None = None, frm: str | None = None, to: str | None = None) -> list[dict]:
        return [r for r in self.recs if "from" in r and (t is None or r["type"] == t)
                and (frm is None or r["from"] == frm) and (to is None or r["to"] == to)]

    def drop(self, pred) -> None:
        self.recs = [r for r in self.recs if not pred(r)]

    def save(self) -> None:
        specs.write_jsonl(self.path, self.recs)

    def phases(self) -> list[dict]:
        return sorted(self.nodes("plan_phase"), key=lambda r: r["number"])

    def tasks_of(self, phase: str) -> list[dict]:
        ids = [e["to"] for e in self.edges("contains", frm=phase)]
        return sorted([t for t in self.nodes("task") if t["fqn"] in ids],
                      key=lambda t: int(t["fqn"].rsplit("-", 1)[1]))

    def task_ops(self, t: str) -> list[dict]:
        out = []
        for e in self.edges(frm=t):
            m = re.fullmatch(rf"({'|'.join(KINDS)})_({'|'.join(VERBS.values())})", e["type"])
            if m:
                dest = next((x["to"] for x in self.edges("target", frm=t)), None) if m.group(2) in ("move", "rename") else None
                out.append({"kind": m.group(1), "verb": m.group(2), "target": e["to"], "dest": dest})
        return out


# --------------------------------------------------------------------- guards

def require_context(root: Path, project: str) -> None:
    wt = session.project_of(root)
    if wt == project:
        return
    if ApgConfig.load(root).raw.get("allow_main_mutations"):
        return
    raise PlanError(f"refused: plan mutations for `{project}` run inside its worktree (apg/.worktrees/{project}); "
                    f"this is {'worktree `' + wt + '`' if wt else 'the main checkout'}. Fix: `apgl project start {project}`.")


def graph_fresh(root: Path) -> list[str]:
    from ..project_cmd import fresh
    cfg = ApgConfig.load(root)
    return [t.name for t in cfg.targets if paths.db_path(root, t.name).exists() and not fresh(root, t.name)]


def graph_lookup(root: Path, fqns: list[str]) -> dict[str, tuple[str, str | None]]:
    """fqn -> (label, status) across every built target graph."""
    import ladybug as lb
    out: dict[str, tuple[str, str | None]] = {}
    if not fqns:
        return out
    for t in ApgConfig.load(root).targets:
        p = paths.db_path(root, t.name)
        if not p.exists():
            continue
        from ..lbdb import database
        db = database(p, read_only=True)
        c = lb.Connection(db)
        r = c.execute("MATCH (n) WHERE n.fqn IN $f RETURN n.fqn, label(n), n.status", {"f": sorted(set(fqns))})
        while r.has_next():
            f, l, st = r.get_next()
            if f not in out or out[f][1] == "planned":
                out[f] = (l, st)
        del c, db
    return out


def agent_exists(root: Path, agent: str) -> bool:
    if not agent.startswith("agent."):
        return False
    stem = agent[len("agent."):]
    from ..project_cmd import NAME_RE  # noqa: F401
    main = Path(root.as_posix().split("/apg/.worktrees/")[0])
    return any((r / ".opencode/agents" / f"{stem}.md").exists() for r in {root, main})


def _resync(root: Path) -> None:
    from ..layers.sync import resync
    resync(root)


def mutate(root: Path, project: str, fn) -> str:
    require_context(root, project)
    with specs.store_lock(root):
        pl = Plan(root, project)
        msg = fn(pl)
        pl.save()
    _resync(root)
    return msg


# ------------------------------------------------------------------ authoring

def add_plan(pl: Plan, title: str = "", strategy: str = "") -> str:
    if pl.node("plan", plan_fqn(pl.project)):
        raise PlanError(f"plan `{pl.project}` exists — use `apgl plan update {pl.project}`")
    pl.recs.insert(0, {"type": "plan", "fqn": plan_fqn(pl.project), "title": title or pl.project, "strategy": strategy})
    return f"Added plan `{pl.project}`"


def update_plan(pl: Plan, title: str | None = None, strategy: str | None = None) -> str:
    n = pl.node("plan", plan_fqn(pl.project))
    if n is None:
        raise PlanError(f"no plan `{pl.project}` — `apgl plan add {pl.project}` first")
    if title is not None:
        n["title"] = title
    if strategy is not None:
        n["strategy"] = strategy
    return f"Updated plan `{pl.project}`"


def _need_plan(pl: Plan) -> str:
    f = plan_fqn(pl.project)
    if pl.node("plan", f) is None:
        raise PlanError(f"no plan `{pl.project}` — add the plan record first")
    return f


def _check_reqs(pl: Plan, reqs: list[str]) -> list[str]:
    from ..layers.node_file import load_all
    names = {n.name for n in load_all(pl.root) if n.type == "requirement"}
    out = []
    for r in reqs:
        name = r.split(".")[-1] if r.startswith("requirements.requirement.") else r
        if name not in names:
            raise PlanError(f"satisfies: no requirement `requirements.requirement.{name}` in the layers store")
        out.append(f"requirements.requirement.{name}")
    return out


def _set_phase_edges(pl: Plan, f: str, prereq: list | None, satisfies: list | None) -> None:
    if prereq is not None:
        pl.drop(lambda r: r["type"] == "gates" and r["from"] == f)
        for n in prereq:
            pf = phase_fqn(pl.project, n)
            if pl.node("plan_phase", pf) is None:
                raise PlanError(f"prereq phase {n} does not exist")
            if pf == f:
                raise PlanError("a phase cannot gate on itself")
            pl.recs.append({"type": "gates", "from": f, "to": pf})
        _gates_acyclic(pl)
    if satisfies is not None:
        pl.drop(lambda r: r["type"] == "satisfies" and r["from"] == f)
        for req in _check_reqs(pl, satisfies):
            pl.recs.append({"type": "satisfies", "from": f, "to": req})


def _gates_acyclic(pl: Plan) -> None:
    g: dict[str, list[str]] = {}
    for e in pl.edges("gates"):
        g.setdefault(e["from"], []).append(e["to"])
    seen, stack = set(), set()

    def dfs(n):
        if n in stack:
            raise PlanError(f"Gates cycle through {n}")
        if n in seen:
            return
        stack.add(n)
        for m in g.get(n, []):
            dfs(m)
        stack.discard(n)
        seen.add(n)

    for n in list(g):
        dfs(n)


def add_phase(pl: Plan, number: int, title: str, deliverable: str = "", prereq=None, satisfies=None) -> str:
    pf = _need_plan(pl)
    f = phase_fqn(pl.project, number)
    if pl.node("plan_phase", f):
        raise PlanError(f"phase {number} exists — use update")
    pl.recs.append({"type": "plan_phase", "fqn": f, "number": int(number), "title": title, "deliverable": deliverable,
                    "status": "pending"})
    pl.recs.append({"type": "contains", "from": pf, "to": f})
    _set_phase_edges(pl, f, prereq or [], satisfies or [])
    return f"Added phase `{f}`"


def update_phase(pl: Plan, number: int, title=None, deliverable=None, prereq=None, satisfies=None) -> str:
    f = phase_fqn(pl.project, number)
    n = pl.node("plan_phase", f)
    if n is None:
        raise PlanError(f"no phase {number}")
    if title is not None:
        n["title"] = title
    if deliverable is not None:
        n["deliverable"] = deliverable
    _set_phase_edges(pl, f, prereq, satisfies)
    return f"Updated phase `{f}`"


def _set_task_edges(pl: Plan, f: str, assigned_to, implements, operations) -> None:
    if assigned_to is not None:
        if not agent_exists(pl.root, assigned_to):
            raise PlanError(f"assignedTo `{assigned_to}` is not an agent in .opencode/agents/ (expected agent.<file-stem>) — "
                            "the agent-builder creates implementers first")
        pl.drop(lambda r: r["type"] == "assigned-to" and r["from"] == f)
        pl.recs.append({"type": "assigned-to", "from": f, "to": assigned_to})
    if implements is not None:
        pl.drop(lambda r: r["type"] == "implements" and r["from"] == f)
        if implements:
            from ..layers.node_file import load_all
            if not implements.startswith("solution.component.") or implements not in {n.fqn for n in load_all(pl.root)}:
                raise PlanError(f"implements `{implements}` is not a Component in the solution layer")
            pl.recs.append({"type": "implements", "from": f, "to": implements})
    if operations is not None:
        pl.drop(lambda r: r.get("from") == f and (re.fullmatch(r"\w+_(create|modify|delete|move|rename)", r["type"])
                                                   or r["type"] == "target"))
        seen = set()
        live = graph_lookup(pl.root, [o["target"] for o in operations])
        for o in operations:
            kind, verb, target = o["kind"], o["verb"], o["target"]
            v = VERBS.get(verb, verb)
            if kind not in KINDS or v not in VERBS.values():
                raise PlanError(f"operation kind must be {KINDS} and verb {list(VERBS)}, got {kind}/{verb}")
            if (kind, v, target) in seen:
                raise PlanError(f"duplicate operation: {kind} {verb} `{target}`")
            seen.add((kind, v, target))
            lab = live.get(target)
            is_live = lab is not None and lab[1] != "planned" and lab[0] == OP_LABEL[kind]
            planned_here = any(p["fqn"] == target for p in pl.nodes("planned_node"))
            if v == "create" and is_live:
                raise PlanError(f"creates `{target}`: it already exists as live {lab[0]} — use modifies")
            if v == "create" and not planned_here and lab is None:
                pass  # still-absent is fine
            if v in ("modify", "delete", "move", "rename") and not is_live:
                planned_kind = next((p["kind"] for p in pl.nodes("planned_node") if p["fqn"] == target), None)
                if not (v in ("modify", "delete") and planned_kind == kind):
                    raise PlanError(f"{verb} `{target}`: no live scanned {OP_LABEL[kind]} at that FQN and no planned {kind} "
                                    "node of this plan (declare it planned, scan first, or use creates)")
            pl.recs.append({"type": f"{kind}_{v}", "from": f, "to": target})
            if v in ("move", "rename"):
                if not o.get("dest"):
                    raise PlanError(f"{verb} needs a destination (`dest`)")
                pl.recs.append({"type": "target", "from": f, "to": o["dest"]})
            elif o.get("dest"):
                raise PlanError("`dest` is only valid beside a renames/moves operation")


def add_task(pl: Plan, phase: int, k: int, title: str, assigned_to: str, implements: str | None = None,
             operations: list | None = None) -> str:
    pf = phase_fqn(pl.project, phase)
    if pl.node("plan_phase", pf) is None:
        raise PlanError(f"no phase {phase}")
    f = task_fqn(pl.project, phase, k)
    if pl.node("task", f):
        raise PlanError(f"task `{f}` exists — use update")
    if not assigned_to:
        raise PlanError("a task needs exactly one assignedTo agent")
    pl.recs.append({"type": "task", "fqn": f, "title": title, "status": "pending"})
    pl.recs.append({"type": "contains", "from": pf, "to": f})
    _set_task_edges(pl, f, assigned_to, implements, operations or [])
    return f"Added task `{f}`"


def update_task(pl: Plan, phase: int, k: int, title=None, assigned_to=None, implements=None, operations=None) -> str:
    f = task_fqn(pl.project, phase, k)
    n = pl.node("task", f)
    if n is None:
        raise PlanError(f"no task `{f}`")
    if title is not None:
        n["title"] = title
    _set_task_edges(pl, f, assigned_to, implements, operations)
    return f"Updated task `{f}`"


def add_planned(pl: Plan, fqn: str, kind: str, name: str = "", parent: str = "") -> str:
    _need_plan(pl)
    if kind not in KINDS:
        raise PlanError(f"plannedKind must be one of {KINDS}")
    if any(p["fqn"] == fqn for p in pl.nodes("planned_node")):
        raise PlanError(f"planned node `{fqn}` exists — use update")
    live = graph_lookup(pl.root, [fqn]).get(fqn)
    if live and live[1] != "planned":
        raise PlanError(f"`{fqn}` already exists as live {live[0]} — a planned node declares code that does not exist yet")
    pl.recs.append({"type": "planned_node", "fqn": fqn, "kind": kind, "name": name, "parent": parent})
    return f"Added planned {kind} `{fqn}`"


def update_planned(pl: Plan, fqn: str, kind=None, name=None, parent=None) -> str:
    n = next((p for p in pl.nodes("planned_node") if p["fqn"] == fqn), None)
    if n is None:
        raise PlanError(f"no planned node `{fqn}`")
    for k, v in (("kind", kind), ("name", name), ("parent", parent)):
        if v is not None:
            n[k] = v
    return f"Updated planned `{fqn}`"


def rm(pl: Plan, what: str, ident: str, force: bool = False) -> str:
    if what == "plan":
        if pl.phases() and not force:
            raise PlanError("plan has phases — rm them first or pass force")
        pl.recs = []
        return f"Removed plan `{pl.project}`"
    if what == "phase":
        f = phase_fqn(pl.project, ident)
        tasks = [t["fqn"] for t in pl.tasks_of(f)]
        if tasks and not force:
            raise PlanError(f"phase has tasks ({', '.join(tasks)}) — rm them first or pass force")
        doomed = {f, *tasks}
        pl.drop(lambda r: r.get("fqn") in doomed or r.get("from") in doomed or r.get("to") in doomed)
        return f"Removed phase `{f}`" + (f" and {len(tasks)} tasks" if tasks else "")
    if what == "task":
        f = norm_task(pl.project, ident)
        n = pl.node("task", f)
        if n is None:
            raise PlanError(f"no task `{f}`")
        if n["status"] == "done" and not force:
            raise PlanError(f"task `{f}` is done — pass force to remove it")
        pl.drop(lambda r: r.get("fqn") == f or r.get("from") == f or r.get("to") == f)
        return f"Removed task `{f}`"
    if what == "planned":
        users = [e["from"] for e in pl.recs if e.get("to") == ident and e["type"].endswith("_create")]
        if users and not force:
            raise PlanError(f"planned `{ident}` is targeted by creates on {', '.join(users)} — pass force")
        pl.drop(lambda r: (r["type"] == "planned_node" and r["fqn"] == ident) or (r.get("to") == ident and r["type"].endswith("_create")))
        return f"Removed planned `{ident}`"
    raise PlanError("rm what: plan | phase | task | planned")


# --------------------------------------------------------------------- status

def done(root: Path, project: str, task: str | list[str], undo: bool = False) -> str:
    """Mark one or more tasks done (or pending with `undo`). A stale branch graph is rescanned here
    (incremental) instead of refusing; it still refuses when the tree is dirty (commit first)."""
    require_context(root, project)
    tasks = [norm_task(project, x) for x in ([task] if isinstance(task, str) else task)]
    if not tasks:
        raise PlanError("no task given")
    scanned: list[str] = []
    if not undo:
        from ..git.repo import is_clean, open_repo
        if not is_clean(open_repo(root)):
            raise PlanError("refused: the worktree has uncommitted changes — commit the task's change first, then mark done")
        stale = graph_fresh(root)
        if stale:
            from ..scan import cmd_scan
            list(cmd_scan(root, targets=stale))
            scanned = stale
            still = graph_fresh(root)
            if still:
                raise PlanError(f"refused: the branch graph is still stale for {', '.join(still)} after a rescan")
    with specs.store_lock(root):
        pl = Plan(root, project)
        missing = [t for t in tasks if pl.node("task", t) is None]
        if missing:
            raise PlanError(f"task(s) not found in plan `{project}`: {', '.join(missing)}")
        for t in tasks:
            pl.node("task", t)["status"] = "pending" if undo else "done"
        pl.save()
    _resync(root)
    pre = f"(rescanned {', '.join(scanned)}) " if scanned else ""
    return pre + "\n".join(f"Task {'undone' if undo else 'done (assertion)'}: {t}" for t in tasks)


def note(pl: Plan, task: str, body: str) -> str:
    t = norm_task(pl.project, task)
    if pl.node("task", t) is None:
        raise PlanError(f"task `{t}` not found in plan `{pl.project}`")
    n = 1 + max([int(r["fqn"].rsplit("-", 1)[1]) for r in pl.nodes("note")] or [0])
    f = f"{pl.project}/plan.note-{n}"
    pl.recs.append({"type": "note", "fqn": f, "body": body, "kind": "note"})
    pl.recs.append({"type": "details", "from": f, "to": t})
    return f"Added task note `{f}` on `{t}`"


def complete(pl: Plan, phase: int) -> str:
    f = phase_fqn(pl.project, phase)
    ph = pl.node("plan_phase", f)
    if ph is None:
        raise PlanError(f"no phase {phase}")
    tasks = pl.tasks_of(f)
    nd = [t["fqn"] for t in tasks if t["status"] != "done"]
    if nd:
        raise PlanError(f"phase {phase} is not complete: tasks not done: {', '.join(nd)}")
    targets = {f, *(t["fqn"] for t in tasks)}
    fb = feedback_records(pl.root, pl.project)
    open_fb = [e["from"] for e in fb if e["type"] == "reviews" and e["to"] in targets
               and any(r["type"] == "feedback" and r["fqn"] == e["from"] and r["status"] != "resolved" for r in fb)]
    if open_fb:
        raise PlanError(f"phase {phase} has unresolved review feedback: {', '.join(open_fb)}")
    ph["status"] = "done"
    return f"Completed phase {phase} of plan {pl.project} (milestone — plan survives until verify/merge)"


def feedback_records(root: Path, project: str) -> list[dict]:
    out = []
    for f in specs.project_files(root, project):
        out.extend(specs.read_jsonl(f))
    return out


# ----------------------------------------------------------------- read views

def overview(root: Path, project: str | None = None) -> str:
    projects = [project] if project else sorted(p.stem for p in (root / paths.PLANS).glob("*.jsonl"))
    out = []
    for p in projects:
        pl = Plan(root, p)
        plan = pl.node("plan", plan_fqn(p))
        if plan is None:
            out.append(f"# {p}: no plan")
            continue
        out.append(f"# {plan['title']} ({p})\nstrategy: {plan.get('strategy') or '-'}")
        for ph in pl.phases():
            ts = pl.tasks_of(ph["fqn"])
            sat = [e["to"] for e in pl.edges("satisfies", frm=ph["fqn"])]
            out.append(f"phase {ph['number']} [{ph['status']}] {ph['title']} — {ph.get('deliverable') or ''} "
                       f"({sum(t['status'] == 'done' for t in ts)}/{len(ts)} done; satisfies {', '.join(sat) or '-'})")
    return "\n".join(out) or "no plans"


def tasks_view(root: Path, project: str) -> str:
    pl = Plan(root, project)
    rows = ["task,phase,title,status,assigned_to,implements,operations"]
    for ph in pl.phases():
        for t in pl.tasks_of(ph["fqn"]):
            ag = next((e["to"] for e in pl.edges("assigned-to", frm=t["fqn"])), "")
            if ag and not agent_exists(root, ag):
                ag += " (drift)"
            im = next((e["to"] for e in pl.edges("implements", frm=t["fqn"])), "")
            ops = "; ".join(f"{o['kind']} {o['verb']} {o['target']}" + (f" -> {o['dest']}" if o["dest"] else "")
                            for o in pl.task_ops(t["fqn"]))
            rows.append(",".join(json.dumps(x) if "," in str(x) else str(x)
                                 for x in (t["fqn"], ph["number"], t["title"], t["status"], ag, im, ops)))
    return "\n".join(rows)


def phases_view(root: Path, project: str) -> str:
    pl = Plan(root, project)
    out = []
    sats: dict[str, list[int]] = {}
    for e in pl.edges("satisfies"):
        sats.setdefault(e["to"], []).append(pl.node("plan_phase", e["from"])["number"])
    from ..layers.node_file import load_all
    reqs = [n.fqn for n in load_all(root) if n.type == "requirement"]
    uns = [r for r in reqs if r not in sats]
    multi = {r: n for r, n in sats.items() if len(n) > 1}
    empty = [ph["number"] for ph in pl.phases() if not pl.tasks_of(ph["fqn"])]
    try:
        _gates_acyclic(pl)
        cyc = "none"
    except PlanError as e:
        cyc = str(e)
    fb = feedback_records(root, project)
    under = []
    for ph in pl.phases():
        for t in pl.tasks_of(ph["fqn"]):
            if t["status"] == "done" and any(e["type"] == "reviews" and e["to"] in (t["fqn"], ph["fqn"]) and
                                             any(r["type"] == "feedback" and r["fqn"] == e["from"] and r["status"] != "resolved" for r in fb)
                                             for e in fb):
                under.append(t["fqn"])
    out.append(f"unsatisfied requirements: {', '.join(uns) or 'none'}")
    out.append(f"requirements satisfied by >1 phase: {', '.join(f'{r} {n}' for r, n in multi.items()) or 'none'}")
    out.append(f"gates cycles: {cyc}")
    out.append(f"phases with no tasks: {', '.join(map(str, empty)) or 'none'}")
    out.append(f"tasks under review: {', '.join(under) or 'none'}")
    return "\n".join(out)


def render(root: Path, project: str) -> str:
    pl = Plan(root, project)
    plan = pl.node("plan", plan_fqn(project))
    if plan is None:
        raise PlanError(f"no plan `{project}`")
    md = [f"# {plan['title']}", "", f"**Strategy:** {plan.get('strategy') or '-'}", ""]
    for ph in pl.phases():
        gates = [pl.node("plan_phase", e["to"])["number"] for e in pl.edges("gates", frm=ph["fqn"])]
        md += [f"## Phase {ph['number']}: {ph['title']} [{ph['status']}]", "", f"Deliverable: {ph.get('deliverable') or '-'}"]
        if gates:
            md.append(f"Prereqs: phases {', '.join(map(str, sorted(gates)))}")
        sat = [e["to"] for e in pl.edges("satisfies", frm=ph["fqn"])]
        if sat:
            md.append(f"Satisfies: {', '.join(sat)}")
        md.append("")
        for t in pl.tasks_of(ph["fqn"]):
            ag = next((e["to"] for e in pl.edges("assigned-to", frm=t["fqn"])), "-")
            box = "x" if t["status"] == "done" else " "
            md.append(f"- [{box}] **{t['fqn'].split('.')[-1]}** {t['title']} — {ag}")
            for o in pl.task_ops(t["fqn"]):
                md.append(f"  - {o['kind']} {o['verb']} `{o['target']}`" + (f" → `{o['dest']}`" if o["dest"] else ""))
        md.append("")
    planned = pl.nodes("planned_node")
    if planned:
        md += ["## Planned nodes", ""] + [f"- {p['kind']} `{p['fqn']}`" for p in planned] + [""]
    return "\n".join(md)


# --------------------------------------------------------------------- verify

def _layer_delta(root: Path) -> tuple[set[str], set[tuple[str, str]]]:
    """(added/changed requirement FQNs, added/changed/removed implemented-by claims) vs the merge base."""
    import pygit2
    from ..git.repo import open_repo
    from ..layers.node_file import NodeFile, load_all
    repo = open_repo(root)
    main = Path(root.as_posix().split("/apg/.worktrees/")[0])
    mrepo = open_repo(main)
    try:
        default = mrepo.head.shorthand
        base_id = repo.merge_base(repo.head.target, mrepo.branches.local[default].target)
        base_tree = repo[base_id].tree
    except Exception:
        return set(), set()
    old: dict[str, NodeFile] = {}

    def walk(tree, prefix):
        for e in tree:
            p = f"{prefix}/{e.name}"
            if e.type_str == "tree":
                walk(repo[e.id], p)
            elif p.endswith(".json"):
                try:
                    n = NodeFile.from_dict(json.loads(repo[e.id].data))
                    old[n.fqn] = n
                except Exception:
                    pass
    try:
        walk(base_tree / paths.LAYERS, paths.LAYERS)
    except KeyError:
        pass
    new = {n.fqn: n for n in load_all(root)}
    reqs = {f for f, n in new.items() if n.type == "requirement" and (f not in old or old[f].to_json() != n.to_json())}
    claims = lambda d: {(f, e["target"]) for f, n in d.items() for e in n.out if e["kind"] == "implemented-by"}
    return reqs, claims(new) ^ claims(old)


def verify(root: Path, project: str) -> str:
    stale = graph_fresh(root)
    if stale:
        raise PlanError(f"cannot verify `{project}`: the branch graph is stale for {', '.join(stale)} — run `apgl scan --all` in the worktree first")
    pl = Plan(root, project)
    problems = []
    planned = pl.nodes("planned_node")
    live = graph_lookup(root, [p["fqn"] for p in planned])
    for p in planned:
        hit = live.get(p["fqn"])
        if hit is None or hit[1] == "planned" or hit[0] != OP_LABEL.get(p["kind"]):
            problems.append(f"planned {p['kind']} node `{p['fqn']}` is not realized — a scan must find it before verify")
    fb = feedback_records(root, project)
    unresolved = [r["fqn"] for r in fb if r["type"] == "feedback" and r["status"] != "resolved"]
    if unresolved:
        problems.append(f"unresolved review feedback: {', '.join(unresolved)}")
    reqs, claims = _layer_delta(root)
    touched = {o["target"] for ph in pl.phases() for t in pl.tasks_of(ph["fqn"]) for o in pl.task_ops(t["fqn"])}
    touched |= {o["dest"] for ph in pl.phases() for t in pl.tasks_of(ph["fqn"]) for o in pl.task_ops(t["fqn"]) if o["dest"]}
    gaps = [f"solution node `{s}` implemented-by `{t}` is touched by no plan task" for s, t in sorted(claims) if t not in touched]
    sat = {e["to"] for e in pl.edges("satisfies")}
    gaps += [f"requirement `{r}` (added or changed by this change-set) is Satisfies'd by no plan phase" for r in sorted(reqs) if r not in sat]
    if gaps:
        problems.append("coverage incomplete: " + "; ".join(gaps))
    if problems:
        raise PlanError("verify coherence gate blocked: " + "; ".join(problems))
    return (f"Verify gate passed for {project}: every planned node is realized, all feedback resolved, coverage holds.\n"
            f"Merge: `apgl project merge {project}` from the main checkout (push/tag remain human-approved acts).")


# ------------------------------------------------------------------------ CLI

def _list(s: str | None) -> list | None:
    if s is None:
        return None
    return [x for x in s.split(",") if x]


def _ops(items: list[str] | None) -> list | None:
    if items is None:
        return None
    out = []
    for it in items:
        parts = it.split(":", 2)  # 3D targets contain `::`, so only the first two colons split
        if len(parts) < 3:
            raise PlanError("--op is kind:verb:target[ -> dest] e.g. object:modifies:models/a.3mf::Case")
        target, dest = (parts[2].split(" -> ", 1) + [None])[:2]
        out.append({"kind": parts[0], "verb": parts[1], "target": target, "dest": dest})
    return out


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apgl plan")
    sub = p.add_subparsers(dest="act", required=True)
    for act in ("add", "update", "rm"):
        x = sub.add_parser(act)
        x.add_argument("project")
        x.add_argument("what", nargs="?", default="plan", choices=["plan", "phase", "task", "planned"])
        x.add_argument("ids", nargs="*")
        x.add_argument("--title"); x.add_argument("--strategy"); x.add_argument("--deliverable")
        x.add_argument("--prereq"); x.add_argument("--satisfies"); x.add_argument("--assigned-to")
        x.add_argument("--implements"); x.add_argument("--op", action="append")
        x.add_argument("--kind"); x.add_argument("--name"); x.add_argument("--parent"); x.add_argument("--force", action="store_true")
    for act in ("done", "undone"):
        x = sub.add_parser(act); x.add_argument("project"); x.add_argument("task")
    x = sub.add_parser("note"); x.add_argument("project"); x.add_argument("task"); x.add_argument("--body", required=True)
    x = sub.add_parser("complete"); x.add_argument("project"); x.add_argument("phase", type=int)
    x = sub.add_parser("render"); x.add_argument("project"); x.add_argument("--out")
    x = sub.add_parser("verify"); x.add_argument("project")
    x = sub.add_parser("show"); x.add_argument("project", nargs="?")
    x = sub.add_parser("tasks"); x.add_argument("project")
    x = sub.add_parser("phases"); x.add_argument("project")
    a = p.parse_args(argv)

    if a.act in ("add", "update", "rm"):
        def fn(pl: Plan):
            w, ids = a.what, a.ids
            if a.act == "rm":
                return rm(pl, w, ids[0] if ids else "", a.force)
            if w == "plan":
                return (add_plan(pl, a.title or "", a.strategy or "") if a.act == "add"
                        else update_plan(pl, a.title, a.strategy))
            if w == "phase":
                n = int(ids[0])
                return (add_phase(pl, n, a.title or "", a.deliverable or "", _list(a.prereq), _list(a.satisfies))
                        if a.act == "add" else update_phase(pl, n, a.title, a.deliverable, _list(a.prereq), _list(a.satisfies)))
            if w == "task":
                n, k = int(ids[0]), int(ids[1])
                return (add_task(pl, n, k, a.title or "", a.assigned_to, a.implements, _ops(a.op) or [])
                        if a.act == "add" else update_task(pl, n, k, a.title, a.assigned_to, a.implements, _ops(a.op)))
            return (add_planned(pl, ids[0], a.kind, a.name or "", a.parent or "") if a.act == "add"
                    else update_planned(pl, ids[0], a.kind, a.name, a.parent))
        print(mutate(root, a.project, fn))
    elif a.act in ("done", "undone"):
        print(done(root, a.project, a.task, undo=a.act == "undone"))
    elif a.act == "note":
        print(mutate(root, a.project, lambda pl: note(pl, a.task, a.body)))
    elif a.act == "complete":
        print(mutate(root, a.project, lambda pl: complete(pl, a.phase)))
    elif a.act == "render":
        md = render(root, a.project)
        if a.out == "-":
            print(md)
        else:
            out = root / paths.PLANS / f"{a.project}.md"
            out.write_text(md)
            print(f"wrote {paths.rel(root, out)}")
    elif a.act == "verify":
        print(verify(root, a.project))
    elif a.act == "show":
        print(overview(root, a.project))
    elif a.act == "tasks":
        print(tasks_view(root, a.project))
    elif a.act == "phases":
        print(phases_view(root, a.project))
    return 0
