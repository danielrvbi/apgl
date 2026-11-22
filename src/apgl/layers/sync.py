"""Keep every built target graph in step with the authored layers and the transient
plan/feedback store after a mutation, without a full rescan.

Deletes the authored/transient rows (and planned implementation nodes) and
re-projects them from the files, re-linking edges to the scanned nodes that are
present in each target's graph.
"""

from __future__ import annotations

import json
from pathlib import Path

import ladybug as lb

from .. import paths
from ..config import ApgConfig
from ..ingest import IngestOptions, ingest
from ..schema import model

PROJECTED = model.AUTHORED_LABELS + ["Note", "Feedback"] + model.PLAN_LABELS


def records(root: Path) -> list[dict]:
    from ..scan import authored_records, transient_records
    return authored_records(root) + transient_records(root)


def resync(root: Path) -> list[str]:
    g, _ = ingest(records(root), IngestOptions(), prune=False)
    done = []
    cfg = ApgConfig.load(root)
    for t in cfg.targets:
        p = paths.db_path(root, t.name)
        if not p.exists():
            continue
        from ..lbdb import database
        db = database(p)
        c = lb.Connection(db)
        for label in PROJECTED:
            c.execute(f"MATCH (n:{label}) DETACH DELETE n")
        for label in model.IMPL_LABELS:
            c.execute(f"MATCH (n:{label}) WHERE n.status = 'planned' DETACH DELETE n")
        present: dict[str, str] = {}
        ext = sorted({x for es in g.edges.values() for e in es for x in e if x not in g.nodes})
        if ext:
            r = c.execute("MATCH (n) WHERE n.fqn IN $f RETURN n.fqn, label(n)", {"f": ext})
            while r.has_next():
                f, l = r.get_next()
                present[f] = l
        for f, n in g.nodes.items():
            label = n["label"]
            if label in model.IMPL_LABELS or label == "Language":
                exists = c.execute(f"MATCH (x:{label} {{fqn: $f}}) RETURN count(x)", {"f": f}).get_next()[0]
                if exists:
                    present[f] = label
                    continue
            cols = [x for x in model.node_columns(label) if x == "fqn" or n.get(x) is not None]
            params = {x: (f if x == "fqn" else n.get(x)) for x in cols}
            c.execute(f"CREATE (:{label} {{{', '.join(f'`{x}`: ${x}' for x in cols)}}})", params)
            present[f] = label
        for rel, es in g.edges.items():
            rcols = model.rel_columns(rel)
            for (a, b), cols in es.items():
                la, lb_ = present.get(a), present.get(b)
                if la is None or lb_ is None or not model.valid_pair(rel, la, lb_):
                    continue
                props = {x: cols.get(x) for x in rcols if cols.get(x) is not None}
                ps = ", ".join(f"`{x}`: ${x}" for x in props)
                c.execute(f"MATCH (a:{la} {{fqn: $a}}), (b:{lb_} {{fqn: $b}}) CREATE (a)-[:{rel} {{{ps}}}]->(b)",
                          {"a": a, "b": b, **props})
        del c, db
        done.append(t.name)
    return done
