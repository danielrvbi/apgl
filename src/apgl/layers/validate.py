"""Write/scan-time validation of the authored model (port of apg `src/layers/validate.rs`).

Node rules, the edge-kind matrix (the spine enforcement), edge pairing, the
assembled-set rules (acyclic `contains`, event targets) and the whole-model
cardinalities (lint / merge strength).
"""

from __future__ import annotations

from collections import defaultdict

from .catalog import LADDER, LAYERS, FqnError, is_authored, parse_fqn, tier_index, valid_name
from .node_file import NodeFile

ENTITY_KINDS = ["entity", "event"]
ROLE_APPLIES_TO = ["container", "component", "both"]
# Bare scan Language identities an implementation constraint may `applies-to`.
LANGUAGE_ROOTS = ["go", "rust", "ts", "js", "py", "java", "cpp", "csharp", "cobol", "md", "sh", "yaml", "json",
                  "toml", "xml", "dockerfile", "makefile", "ini", "sln", "misc", "agent", "3mf", "blend", "cad"]

EDGE_KINDS = ["requires", "contains", "driven-by", "reads", "writes", "calls", "publishes", "subscribes",
              "realises", "is-role", "uses", "represents", "implemented-by", "details", "applies-to"]

MATRIX = [
    ("requires", "requirements", ["stakeholder", "user"], "requirements", ["requirement"]),
    ("contains", "requirements", ["requirement"], "requirements", ["requirement"]),
    ("contains", "domain", ["group"], "domain", ["group", "entity", "service"]),
    ("contains", "domain", ["entity"], "domain", ["value"]),
    ("contains", "solution", ["system"], "solution", ["container"]),
    ("contains", "solution", ["container"], "solution", ["component"]),
    ("driven-by", "domain", ["service"], "requirements", ["requirement"]),
    ("reads", "domain", ["service"], "domain", ["entity"]),
    ("writes", "domain", ["service"], "domain", ["entity"]),
    ("calls", "domain", ["actor"], "domain", ["service"]),
    ("calls", "domain", ["service"], "domain", ["service"]),
    ("publishes", "domain", ["service"], "domain", ["entity"]),
    ("subscribes", "domain", ["actor"], "domain", ["entity"]),
    ("subscribes", "domain", ["service"], "domain", ["entity"]),
    ("realises", "solution", ["component"], "domain", ["service"]),
    ("is-role", "solution", ["container"], "solution", ["role"]),
    ("is-role", "solution", ["component"], "solution", ["role"]),
    ("uses", "solution", ["person"], "solution", ["component"]),
    ("represents", "domain", ["actor"], "requirements", ["user"]),
    ("represents", "solution", ["person"], "domain", ["actor"]),
]


class ModelError(ValueError):
    pass


def validate_node(layer: str, node_type: str, name: str, properties: dict, existing: set) -> None:
    if not valid_name(name):
        raise ModelError(f"node name `{name}` is invalid — the name allowlist is [a-z0-9][a-z0-9-]* (refused, never sanitized)")
    if layer not in LAYERS:
        raise ModelError(f"unknown layer `{layer}` — layers: {', '.join(LAYERS)}")
    if node_type == "note" and layer != "implementation":
        raise ModelError(f"a `note` attaches only to implementation-layer code — `{layer}.note.{name}` is a violation of "
                         "`global.constraint.note-implementation-only` (notes are confined to the implementation layer)")
    if node_type not in LAYERS[layer]:
        raise ModelError(f"type `{node_type}` does not exist in layer `{layer}` — allowed types: {', '.join(LAYERS[layer])}")
    if node_type == "entity":
        k = properties.get("kind")
        if k is None:
            raise ModelError(f"Entity requires `kind` ({'|'.join(ENTITY_KINDS)})")
        if k not in ENTITY_KINDS:
            raise ModelError(f"Entity `kind` `{k}` is invalid — expected {'|'.join(ENTITY_KINDS)}")
    if node_type == "role":
        a = properties.get("applies-to")
        if a is None:
            raise ModelError(f"Role requires `applies-to` ({'|'.join(ROLE_APPLIES_TO)})")
        if a not in ROLE_APPLIES_TO:
            raise ModelError(f"Role `applies-to` `{a}` is invalid — expected {'|'.join(ROLE_APPLIES_TO)}")
    if node_type == "group":
        attr = properties.get("attribute")
        if attr is not None and attr not in ("core", "supporting", "generic"):
            raise ModelError(f"Group `attribute` `{attr}` is invalid — expected core|supporting|generic")
        root = properties.get("root")
        if root is not None and not valid_name(root):
            raise ModelError(f"Group `root` `{root}` is invalid — the name allowlist is [a-z0-9][a-z0-9-]*")
    if node_type == "container":
        k = properties.get("kind")
        if k is not None and k not in ("app", "service", "db", "queue"):
            raise ModelError(f"Container `kind` `{k}` is invalid — expected app|service|db|queue")
    if (layer, node_type, name) in existing:
        raise ModelError(f"duplicate node `{layer}.{node_type}.{name}` — names are unique per (layer, type)")


def _shapes(kind: str) -> str:
    return "; ".join(f"{sl}.{'|'.join(sts)} -> {tl}.{'|'.join(tts)}" for k, sl, sts, tl, tts in MATRIX if k == kind)


def validate_edge(kind: str, source: str, target: str) -> None:
    try:
        sl, st, _ = parse_fqn(source)
    except FqnError as e:
        raise ModelError(str(e)) from None
    if kind == "implemented-by":
        if (sl, st) != ("solution", "component"):
            raise ModelError(f"`implemented-by` source `{source}` must be a Solution Component, not {sl}.{st}")
        if is_authored(target):
            raise ModelError(f"`implemented-by` target `{target}` must be a code or 3D-asset identity (a scanned node), not an authored node")
        return
    if kind == "details":
        if st != "note":
            raise ModelError(f"`details` source `{source}` must be a `note` (a note lives only in the implementation layer), not {sl}.{st}")
        if is_authored(target):
            raise ModelError(f"`details` target `{target}` from source `{source}` must be a code identity, not an authored node — "
                             "a `details` edge names exactly one code FQN")
        return
    if kind == "applies-to":
        if (sl, st) != ("implementation", "constraint"):
            raise ModelError(f"`applies-to` source `{source}` must be an Implementation Constraint, not {sl}.{st}")
        if target not in LANGUAGE_ROOTS:
            raise ModelError(f"`applies-to` target `{target}` must be a bare scan Language identity ({', '.join(LANGUAGE_ROOTS)})")
        return
    if kind not in EDGE_KINDS:
        raise ModelError(f"unknown edge kind `{kind}` — durable edge kinds are {', '.join(EDGE_KINDS)}")
    try:
        tl, tt, _ = parse_fqn(target)
    except FqnError as e:
        raise ModelError(str(e)) from None
    if not any(k == kind and s_l == sl and st in sts and t_l == tl and tt in tts for k, s_l, sts, t_l, tts in MATRIX):
        raise ModelError(f"invalid `{kind}` edge `{source}` -> `{target}` — allowed shapes: {_shapes(kind)}")


def check_edge_pairing(nodes: list[NodeFile]) -> None:
    by = {n.fqn: n for n in nodes}
    for f, n in by.items():
        for oe in n.out:
            if not is_authored(oe["target"]):
                continue
            t = by.get(oe["target"])
            if t is None:
                raise ModelError(f"node `{f}` out edge `{oe['kind']}` -> `{oe['target']}`: the target is an authored node "
                                 "but no node file supplies it (dangling authored reference)")
            if any(ie["kind"] == oe["kind"] and ie["source"] == f and ie["properties"] == oe["properties"] for ie in t.in_):
                continue
            if any(ie["kind"] == oe["kind"] and ie["source"] == f for ie in t.in_):
                raise ModelError(f"node `{f}` out edge `{oe['kind']}` -> `{oe['target']}`: the in edge on `{oe['target']}` has "
                                 "different properties — a match requires identical edge properties")
            raise ModelError(f"node `{f}` out edge `{oe['kind']}` -> `{oe['target']}` has no matching in edge on "
                             f"`{oe['target']}` — an edge must appear in BOTH endpoint files")
        for ie in n.in_:
            if not is_authored(ie["source"]):
                continue
            s = by.get(ie["source"])
            if s is None:
                raise ModelError(f"node `{f}` in edge `{ie['kind']}` <- `{ie['source']}`: the source is an authored node "
                                 "but no node file supplies it (dangling authored reference)")
            if not any(oe["kind"] == ie["kind"] and oe["target"] == f and oe["properties"] == ie["properties"] for oe in s.out):
                raise ModelError(f"node `{f}` in edge `{ie['kind']}` <- `{ie['source']}` has no matching out edge on "
                                 f"`{ie['source']}` — an edge must appear in BOTH endpoint files")


def validate_trees_acyclic(edges: list[tuple[str, str]], universe: set[str]) -> None:
    for a, b in edges:
        for e in (a, b):
            if e not in universe:
                raise ModelError(f"edge endpoint `{e}` is not a node of the change")
    out = defaultdict(list)
    for a, b in edges:
        out[a].append(b)
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(n):
        state[n] = 1
        stack.append(n)
        for m in out.get(n, []):
            s = state.get(m, 0)
            if s == 1:
                cyc = stack[stack.index(m):] + [m]
                raise ModelError(f"contains cycle: {' -> '.join(cyc)}")
            if s == 0:
                visit(m)
        stack.pop()
        state[n] = 2

    for n in list(out):
        if state.get(n, 0) == 0:
            visit(n)


def validate_assembled_rules(nodes: list[NodeFile]) -> None:
    by = {n.fqn: n for n in nodes}
    tree = [(n.fqn, e["target"]) for n in nodes for e in n.out if e["kind"] == "contains"]
    validate_trees_acyclic(tree, set(by))
    for n in nodes:
        for e in n.out:
            if e["kind"] in ("publishes", "subscribes"):
                t = by.get(e["target"])
                if t is not None and (t.type != "entity" or t.properties.get("kind") != "event"):
                    raise ModelError(f"`{e['kind']}` target `{e['target']}` must be an Entity with kind `event`")


def validate_model(nodes: list[NodeFile]) -> None:
    """The per-change checks a write (or scan) runs over the assembled post-mutation set."""
    seen = set()
    for n in nodes:
        validate_node(n.layer, n.type, n.name, n.properties, seen)
        seen.add((n.layer, n.type, n.name))
        for e in n.out:
            validate_edge(e["kind"], n.fqn, e["target"])
    check_edge_pairing(nodes)
    validate_assembled_rules(nodes)


def validate_cardinalities(nodes: list[NodeFile], scope: str | None = None, merge_strength: bool = False) -> list[str]:
    A = {n.fqn: n for n in nodes}
    errs: list[str] = []
    out_e: dict[tuple[str, str], set] = defaultdict(set)
    in_e: dict[tuple[str, str], set] = defaultdict(set)
    for f, n in A.items():
        for e in n.out:
            out_e[(e["kind"], f)].add(e["target"])
            in_e[(e["kind"], e["target"])].add(f)
    lim = tier_index(scope) if scope else len(LADDER)
    in_scope = lambda n: tier_index(n.layer) <= lim
    domain_in = scope is None or tier_index("domain") <= lim
    solution_in = scope is None or tier_index("solution") <= lim
    typ = lambda f, t: f in A and A[f].type == t
    owners = lambda f: {o for o in in_e[("contains", f)] if o in A}
    cnt = lambda f, k, t: sum(1 for x in out_e[(k, f)] if typ(x, t))
    cnt_in = lambda f, k, t: sum(1 for x in in_e[(k, f)] if typ(x, t))

    for f, n in A.items():
        if not in_scope(n):
            continue
        if n.type in ("service", "entity"):
            o = owners(f)
            if len(o) != 1:
                errs.append(f"`{f}` must be contained by exactly one Group — found {len(o)} `contains` owners")
            elif not typ(next(iter(o)), "group"):
                errs.append(f"`{f}` is contained by `{next(iter(o))}` — a Service/Entity is owned only by a Group")
        if n.type == "value":
            o = owners(f)
            if len(o) != 1:
                errs.append(f"Value `{f}` must be contained by exactly one Entity — found {len(o)} `contains` owners")
            elif not typ(next(iter(o)), "entity"):
                errs.append(f"Value `{f}` is contained by `{next(iter(o))}` — a Value is owned only by an Entity, never a Group")
        if n.type == "group":
            ch = out_e[("contains", f)]
            sub = any(typ(c, "group") for c in ch)
            svc = sum(1 for c in ch if typ(c, "service"))
            ent = sum(1 for c in ch if typ(c, "entity"))
            if sub and (svc or ent):
                errs.append(f"Group `{f}` mixes subgroups with direct Service/Entity contents — a Group contains subgroups or leaf contents, never both")
            elif not sub and svc == 0:
                errs.append(f"leaf Group `{f}` contains no Service — a Group with no subgroups must contain at least one Service")
        if n.type == "entity" and cnt(f, "contains", "value") == 0:
            errs.append(f"Entity `{f}` contains no Value — every Entity owns at least one Value")
        if n.type == "service" and cnt(f, "driven-by", "requirement") == 0:
            errs.append(f"Service `{f}` is `driven-by` no Requirement — every Service is `driven-by` at least one Requirement")
        if n.type == "requirement" and domain_in and cnt_in(f, "driven-by", "service") == 0:
            errs.append(f"Requirement `{f}` is `driven-by` no Service — every Requirement is `driven-by` at least one Service (requirement coverage)")
        if n.type == "component":
            if cnt(f, "realises", "service") == 0:
                errs.append(f"Component `{f}` realises no Service — every Component realises at least one Service")
            if merge_strength and not out_e[("implemented-by", f)]:
                errs.append(f"Component `{f}` has no `implemented-by` claim — merge-strength validation requires every Component to claim at least one code/asset node")
        if n.type in ("component", "container"):
            r = cnt(f, "is-role", "role")
            if r != 1:
                errs.append(f"`{f}` `is-role` {r} Role(s) — a Container/Component has exactly one Role")
        if n.type == "container" and cnt(f, "contains", "component") == 0:
            errs.append(f"Container `{f}` contains no Component — every Container contains at least one Component")
        if n.type == "system" and cnt(f, "contains", "container") == 0:
            errs.append(f"System `{f}` contains no Container — every System contains at least one Container")
        if n.type == "service" and solution_in and cnt_in(f, "realises", "component") == 0:
            errs.append(f"Service `{f}` is realised by no Component — every Service is realised by at least one Component")
        if n.type == "role":
            users = in_e[("is-role", f)]
            if not users:
                errs.append(f"Role `{f}` is used by no Container/Component — every Role is used by at least one")
            else:
                at = n.properties.get("applies-to")
                for u in sorted(users):
                    ut = A[u].type if u in A else ""
                    ok = (at == "container" and ut == "container") or (at == "component" and ut == "component") or \
                         (at == "both" and ut in ("container", "component"))
                    if not ok:
                        errs.append(f"Role `{f}` `applies-to` `{at or '<unset>'}` does not match its `is-role` user `{u}` (`{ut}`)")
        if n.type in ("stakeholder", "user") and cnt(f, "requires", "requirement") == 0:
            errs.append(f"`{f}` requires no Requirement — every Stakeholder/User requires at least one Requirement")
        if n.type == "actor":
            if cnt(f, "represents", "user") == 0:
                errs.append(f"Actor `{f}` represents no User — every Actor represents at least one User")
            if cnt(f, "calls", "service") == 0:
                errs.append(f"Actor `{f}` calls no Service — every Actor calls at least one Service")
        if n.type == "person":
            if cnt(f, "represents", "actor") == 0:
                errs.append(f"Person `{f}` represents no Actor — every Person represents at least one Actor")
            if cnt(f, "uses", "component") == 0:
                errs.append(f"Person `{f}` uses no Component — every Person uses at least one Component")
            for comp in [c for c in out_e[("uses", f)] if typ(c, "component")]:
                realised = {s for s in out_e[("realises", comp)] if typ(s, "service")}
                if not realised:
                    continue
                for actor in [a for a in out_e[("represents", f)] if typ(a, "actor")]:
                    reach, stack = set(), [s for s in out_e[("calls", actor)] if typ(s, "service")]
                    while stack:
                        s = stack.pop()
                        if s in reach:
                            continue
                        reach.add(s)
                        stack.extend(x for x in out_e[("calls", s)] if typ(x, "service"))
                    if not reach & realised:
                        errs.append(f"Person `{f}` uses Component `{comp}` but the Actor `{actor}` it represents calls no Service the Component realises")
        if n.type == "service":
            so = owners(f)
            if len(so) == 1:
                so1 = next(iter(so))
                for k in ("reads", "writes"):
                    for t in out_e[(k, f)]:
                        eo = owners(t)
                        if len(eo) == 1 and next(iter(eo)) != so1:
                            errs.append(f"Service `{f}` {k} Entity `{t}` across Group boundaries — reads/writes are confined to the Service's own Group")
        if n.type == "requirement":
            seen, stack, rooted = set(), [f], False
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                if any(typ(s, "stakeholder") or typ(s, "user") for s in in_e[("requires", cur)]):
                    rooted = True
                    break
                stack.extend(p for p in in_e[("contains", cur)] if typ(p, "requirement"))
            if not rooted:
                errs.append(f"Requirement `{f}` is not rooted in a Stakeholder or User — directly via `requires` or through Requirement decomposition")
    claimed: dict[str, set] = defaultdict(set)
    for f, n in A.items():
        if n.type == "component":
            for t in out_e[("implemented-by", f)]:
                claimed[t].add(f)
    for code, comps in sorted(claimed.items()):
        if len(comps) > 1:
            errs.append(f"code `{code}` is `implemented-by` {len(comps)} Components ({', '.join(sorted(comps))}) — exactly one Component per code node")
    try:
        validate_trees_acyclic([(n.fqn, e["target"]) for n in nodes if in_scope(n) for e in n.out if e["kind"] == "contains"], set(A))
    except ModelError as e:
        errs.append(str(e))
    return errs
