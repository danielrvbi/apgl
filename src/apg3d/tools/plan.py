"""opencode tools: the transient plan and the review lifecycle."""

from __future__ import annotations

from .. import plan_cmd as P
from .. import review_cmd as R
from . import Call, ToolError, arr, s, tool

PROJECT = s("Plan project (required)", True)
OPS_SCHEMA = {
    "type": "array",
    "description": "Task operation edges: [{kind: module|file|struct|function|asset|object, verb: creates|modifies|deletes|moves|renames, "
                   "target: FQN (planned/absent for creates; live for the others; e.g. models/case.3mf::Case), dest: destination FQN for moves/renames}]",
    "items": {"type": "object", "properties": {"kind": {"type": "string"}, "verb": {"type": "string"},
                                               "target": {"type": "string"}, "dest": {"type": "string"}},
              "required": ["kind", "verb", "target"]},
}


def _wrap(fn):
    try:
        return fn()
    except (P.PlanError, R.ReviewError) as e:
        raise ToolError(str(e)) from None


def _csv(v):
    if v is None:
        return None
    return v if isinstance(v, list) else [x for x in str(v).split(",") if x]


@tool("apg_plan_add",
      "Plan mutations — strict add/update/rm (no implicit upsert). `kind`: plan (title, strategy) | phase (number, title, deliverable, "
      "prereq = phase numbers, satisfies = requirement names) | task (phaseNumber, taskNumber, title, assignedTo = exactly one "
      "agent.<file-stem> from .opencode/agents, implements = optional solution.component FQN, operations) | planned (fqn, plannedKind "
      "module|file|struct|function|asset|object, name, parent). update edits in place (omitted edge sets untouched; a supplied set replaces); "
      "rm refuses while dependents exist unless force. Runs inside the project's worktree.",
      {"action": s("add | update | rm (default add)", enum=["add", "update", "rm"]), "project": PROJECT,
       "kind": s("plan | phase | task | planned (default plan)", enum=["plan", "phase", "task", "planned"]),
       "title": s("title"), "strategy": s("plan strategy"), "number": s("phase number"), "deliverable": s("phase deliverable"),
       "prereq": arr("prerequisite phase numbers"), "satisfies": arr("requirement names"), "phaseNumber": s("task's phase"),
       "taskNumber": s("task number"), "assignedTo": s("agent.<file-stem>"), "implements": s("solution.component.<name>"),
       "operations": OPS_SCHEMA, "fqn": s("planned node FQN"), "plannedKind": s("planned node kind"),
       "name": s("planned node simple name"), "parent": s("planned node parent FQN"), "force": s('"true" to cascade rm')})
def apg_plan_add(c: Call):
    act, kind, pr = c.get("action", "add"), c.get("kind", "plan"), c.need("project")

    def fn(pl):
        if act == "rm":
            ident = {"plan": "", "phase": c.get("number"), "task": f"{c.get('phaseNumber')}.{c.get('taskNumber')}",
                     "planned": c.get("fqn")}[kind]
            return P.rm(pl, kind, ident, c.get("force") in ("true", True))
        if kind == "plan":
            return P.add_plan(pl, c.get("title", ""), c.get("strategy", "")) if act == "add" else \
                P.update_plan(pl, c.input.get("title"), c.input.get("strategy"))
        if kind == "phase":
            n = int(c.need("number"))
            args = (c.input.get("title"), c.input.get("deliverable"), _csv(c.input.get("prereq")), _csv(c.input.get("satisfies")))
            return P.add_phase(pl, n, args[0] or "", args[1] or "", args[2], args[3]) if act == "add" else P.update_phase(pl, n, *args)
        if kind == "task":
            n, k = int(c.need("phaseNumber")), int(c.need("taskNumber"))
            if act == "add":
                return P.add_task(pl, n, k, c.get("title", ""), c.need("assignedTo"), c.get("implements"), c.input.get("operations") or [])
            return P.update_task(pl, n, k, c.input.get("title"), c.input.get("assignedTo"), c.input.get("implements"),
                                 c.input.get("operations"))
        if act == "add":
            return P.add_planned(pl, c.need("fqn"), c.need("plannedKind"), c.get("name", ""), c.get("parent", ""))
        return P.update_planned(pl, c.need("fqn"), c.input.get("plannedKind"), c.input.get("name"), c.input.get("parent"))

    return _wrap(lambda: P.mutate(c.root, pr, fn))


@tool("apg_plan_done", "Mark a plan task done — the implementer's assertion. Refused until the navigator has rescanned the branch "
      "after the task's commit (the graph must be fresh).", {"project": PROJECT, "task": s("task FQN / plan.phase-NN.task-K / N.K", True)})
def apg_plan_done(c: Call):
    return _wrap(lambda: P.done(c.root, c.need("project"), c.need("task")))


@tool("apg_plan_undone", "Flip a done task back to pending (checklist correction).", {"project": PROJECT, "task": s("task", True)})
def apg_plan_undone(c: Call):
    return _wrap(lambda: P.done(c.root, c.need("project"), c.need("task"), undo=True))


@tool("apg_plan_note", "BANNED for agents (a plan note blocks spec work): implementers put `NOTE:` lines in their report instead and the "
      "navigator records implementation-layer Notes. Kept for parity.", {"project": PROJECT, "task": s("task", True), "body": s("body", True)})
def apg_plan_note(c: Call):
    return _wrap(lambda: P.mutate(c.root, c.need("project"), lambda pl: P.note(pl, c.need("task"), c.need("body"))))


@tool("apg_plan_complete", "Complete a phase (milestone): every task done and every phase/task feedback resolved.",
      {"project": PROJECT, "phaseNumber": s("phase number", True)})
def apg_plan_complete(c: Call):
    return _wrap(lambda: P.mutate(c.root, c.need("project"), lambda pl: P.complete(pl, int(c.need("phaseNumber")))))


@tool("apg_plan_verify", "Pre-merge coherence gate: planned nodes realized, all feedback resolved, change-set coverage "
      "(changed implemented-by claims touched by a task; added/changed requirements satisfied by a phase). Read-only.",
      {"project": PROJECT})
def apg_plan_verify(c: Call):
    return _wrap(lambda: P.verify(c.root, c.need("project")))


@tool("apg_plan_render", "Render the plan as markdown (projection only — never edit it back).", {"project": PROJECT})
def apg_plan_render(c: Call):
    return _wrap(lambda: P.render(c.root, c.need("project")))


@tool("apg_plan", "Plan overview: strategy, phases (deliverable, satisfied requirements) and per-phase task progress.",
      {"project": s("restrict to one project")})
def apg_plan(c: Call):
    return P.overview(c.root, c.get("project"))


@tool("apg_plan_tasks", "Task checklist: phase, title, status, assigned agent (drift if missing), implements, operation edges.",
      {"project": PROJECT})
def apg_plan_tasks(c: Call):
    return P.tasks_view(c.root, c.need("project"))


@tool("apg_plan_phases", "Phase health: unsatisfied requirements, multiply-satisfied requirements, gates cycles, empty phases, tasks under review.",
      {"project": PROJECT})
def apg_plan_phases(c: Call):
    return P.phases_view(c.root, c.need("project"))


@tool("apg_review_add", "Reviewer: attach open Feedback to a node (layer node, plan/phase/task, or code/3D FQN such as models/case.3mf::Case).",
      {"target": s("FQN under review", True), "body": s("the issue", True), "project": s("project (needed for layer/code targets outside its worktree)")})
def apg_review_add(c: Call):
    return _wrap(lambda: R.add(c.root, c.need("target"), c.need("body"), c.get("project")))


@tool("apg_review_action", "Coordinator: action feedback on the writer's ACTIONED/WONT-FIX claim (open -> actioned).",
      {"feedback": s("feedback FQN", True), "disposition": s("fix | wont-fix", True, enum=["fix", "wont-fix"])})
def apg_review_action(c: Call):
    d = c.need("disposition")
    return _wrap(lambda: R.transition(c.root, c.need("feedback"), "action", "fixed" if d == "fix" else "wont-fix"))


@tool("apg_review_resolve", "Reviewer: resolve actioned feedback (terminal).", {"feedback": s("feedback FQN", True)})
def apg_review_resolve(c: Call):
    return _wrap(lambda: R.transition(c.root, c.need("feedback"), "resolve"))


@tool("apg_review_reject", "Reviewer: reject actioned feedback (back to open, disposition rejected).", {"feedback": s("feedback FQN", True)})
def apg_review_reject(c: Call):
    return _wrap(lambda: R.transition(c.root, c.need("feedback"), "reject"))


@tool("apg_review", "List feedback (status, disposition, target), optionally for one target.", {"target": s("only this target")})
def apg_review(c: Call):
    return R.list_feedback(c.root, c.get("target"))
