"""`apgl review add|action|resolve|reject|list` — the Feedback lifecycle (port of apg `src/review_cmd.rs`).

    open --(writer claim, coordinator `action --fix|--wont-fix`)--> actioned
    actioned --(reviewer `resolve`)--> resolved          (terminal)
    actioned --(reviewer `reject`)-->  open (disposition rejected)
    open (disposition rejected) --(reviewer `resolve`)--> resolved   (reviewer withdraws the rejection)

Feedback is transient: plan targets route into the plan store, durable layer
targets into `apg/.trans/<layer>/<project>.jsonl`, code/3D targets into the
`implementation` mirror. Who may call which verb is the agents' permission
matter; the binary enforces the state machine.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from . import paths, session, specs
from .layers.catalog import is_authored, parse_fqn


class ReviewError(RuntimeError):
    pass


def _route(root: Path, target: str, project: str | None) -> tuple[Path, str]:
    m = re.match(r"^([a-z0-9][a-z0-9-]*)/plan", target)
    if m:
        p = m.group(1)
        if project and project != p:
            raise ReviewError(f"target `{target}` belongs to project `{p}`, not `{project}`")
        return specs.plan_path(root, p), p
    project = project or session.project_of(root)
    if not project:
        raise ReviewError("a durable-layer or code/asset target needs --project to route the feedback")
    layer = parse_fqn(target)[0] if is_authored(target) else "implementation"
    return specs.mirror_path(root, layer, project), project


def _target_exists(root: Path, target: str) -> bool:
    if re.match(r"^[a-z0-9-]+/plan", target):
        return any(r.get("fqn") == target for r in specs.transient_records(root))
    if is_authored(target):
        l, t, n = parse_fqn(target)
        return (root / paths.LAYERS / l / t / f"{n}.json").exists()
    from .plan_cmd import graph_lookup
    return target in graph_lookup(root, [target])


def _all_feedback(root: Path) -> list[tuple[Path, list[dict]]]:
    return [(f, specs.read_jsonl(f)) for f in specs.all_files(root)]


def _find(root: Path, fb: str) -> tuple[Path, list[dict], dict]:
    for f, recs in _all_feedback(root):
        for r in recs:
            if r["type"] == "feedback" and r["fqn"] == fb:
                return f, recs, r
    raise ReviewError(f"no feedback `{fb}`")


def _next_id(root: Path, project: str) -> str:
    n = 0
    for _, recs in _all_feedback(root):
        for r in recs:
            m = re.fullmatch(rf"{re.escape(project)}/feedback-(\d+)", r.get("fqn", ""))
            if m:
                n = max(n, int(m.group(1)))
    return f"{project}/feedback-{n + 1}"


def _resync(root):
    from .layers.sync import resync
    resync(root)


def add(root: Path, target: str, body: str, project: str | None = None) -> str:
    if not body.strip():
        raise ReviewError("feedback needs a --body")
    if not _target_exists(root, target):
        raise ReviewError(f"review target `{target}` does not exist in the graph (scan, or check the FQN)")
    with specs.store_lock(root):
        path, project = _route(root, target, project)
        dup = _open_duplicate(root, target, body)
        if dup:
            return f"Feedback `{dup}` already open on `{target}` with this body — not added again"
        fqn = _next_id(root, project)
        recs = specs.read_jsonl(path)
        recs += [{"type": "feedback", "fqn": fqn, "body": body, "status": "open", "disposition": ""},
                 {"type": "reviews", "from": fqn, "to": target}]
        specs.write_jsonl(path, recs)
    _resync(root)
    return f"Added feedback `{fqn}` on `{target}`"


def _norm(body: str) -> str:
    return " ".join(body.lower().split())


def _open_duplicate(root: Path, target: str, body: str) -> str | None:
    """An unresolved feedback on the same target with the same (whitespace/case-normalised) body."""
    want = _norm(body)
    for _, recs in _all_feedback(root):
        on = {e["from"] for e in recs if e["type"] == "reviews" and e["to"] == target}
        for r in recs:
            if r["type"] == "feedback" and r["fqn"] in on and r["status"] != "resolved" and _norm(r["body"]) == want:
                return r["fqn"]
    return None


def transition_many(root: Path, items: list[tuple[str, str, str | None]]) -> str:
    """Apply several (feedback, verb, disposition) transitions; one graph resync at the end.
    Every item is attempted; any failure is raised after the rest were applied, naming both."""
    if not items:
        raise ReviewError("no feedback given")
    ok, bad = [], []
    for fb, verb, disp in items:
        try:
            ok.append(transition(root, fb, verb, disp, resync=False))
        except ReviewError as e:
            bad.append(str(e))
    if ok:
        _resync(root)
    if bad:
        raise ReviewError("\n".join(ok + [f"FAILED: {b}" for b in bad]))
    return "\n".join(ok)


def transition(root: Path, fb: str, verb: str, disposition: str | None = None, resync: bool = True) -> str:
    with specs.store_lock(root):
        path, recs, r = _find(root, fb)
        st = r["status"]
        if verb == "action":
            if st != "open":
                raise ReviewError(f"`{fb}` is {st} — only open feedback is actioned")
            r["status"], r["disposition"] = "actioned", disposition
        elif verb == "resolve":
            # A reviewer who rejected a claim may withdraw the rejection (open + rejected -> resolved) without a
            # pointless re-action round trip through the implementer.
            if st != "actioned" and not (st == "open" and r.get("disposition") == "rejected"):
                raise ReviewError(f"`{fb}` is {st} — only actioned (or rejected) feedback is resolved")
            r["status"] = "resolved"
        elif verb == "reject":
            if st != "actioned":
                raise ReviewError(f"`{fb}` is {st} — only actioned feedback is rejected")
            r["status"], r["disposition"] = "open", "rejected"
        specs.write_jsonl(path, recs)
    if resync:
        _resync(root)
    return f"`{fb}`: {st} -> {r['status']}" + (f" ({r['disposition']})" if r.get("disposition") else "")


def list_feedback(root: Path, target: str | None = None) -> str:
    rows = ["feedback,status,disposition,target,body"]
    for _, recs in _all_feedback(root):
        to = {e["from"]: e["to"] for e in recs if e["type"] == "reviews"}
        for r in recs:
            if r["type"] == "feedback" and (target is None or to.get(r["fqn"]) == target):
                body = r["body"].replace('"', "'")
                rows.append(f'{r["fqn"]},{r["status"]},{r.get("disposition") or ""},{to.get(r["fqn"], "")},"{body}"')
    return "\n".join(rows)


def main(argv: list[str], root: Path) -> int:
    p = argparse.ArgumentParser(prog="apgl review")
    sub = p.add_subparsers(dest="act", required=True)
    x = sub.add_parser("add"); x.add_argument("target"); x.add_argument("--body", required=True); x.add_argument("--project")
    x = sub.add_parser("action"); x.add_argument("feedback")
    g = x.add_mutually_exclusive_group(required=True)
    g.add_argument("--fix", action="store_true"); g.add_argument("--wont-fix", action="store_true")
    x = sub.add_parser("resolve"); x.add_argument("feedback")
    x = sub.add_parser("reject"); x.add_argument("feedback")
    x = sub.add_parser("list"); x.add_argument("target", nargs="?")
    a = p.parse_args(argv)
    if a.act == "add":
        print(add(root, a.target, a.body, a.project))
    elif a.act == "action":
        print(transition(root, a.feedback, "action", "fixed" if a.fix else "wont-fix"))
    elif a.act in ("resolve", "reject"):
        print(transition(root, a.feedback, a.act))
    else:
        print(list_feedback(root, a.target))
    return 0
