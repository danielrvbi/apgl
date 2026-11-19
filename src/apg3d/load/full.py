"""Full DB build: Graph -> CSV load files -> CREATE schema + COPY FROM -> atomic publish.

Port of apg's `src/load` (parquet there; CSV here — ladybug's CSV reader handles
the quoted JSON property strings, so no pyarrow dependency is needed).
"""

from __future__ import annotations

import csv
import os
import shutil
import tempfile
from pathlib import Path

import ladybug as lb

from ..graph import Graph
from ..schema import model

CSV_OPTS = "HEADER=true, ESCAPE='\"', QUOTE='\"', PARALLEL=false"


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


def build_db(g: Graph, db_path: Path) -> dict:
    """Writes `g` to a fresh DB at db_path (atomically replacing any previous one).
    Returns per-table row counts."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".load-", dir=db_path.parent))
    tmp_db = work / "db.lbug"
    counts: dict[str, int] = {}
    try:
        by_label: dict[str, list] = {l: [] for l in model.NODE_TABLES}
        for fqn, n in g.nodes.items():
            by_label[n["label"]].append((fqn, n))
        db = lb.Database(str(tmp_db))
        conn = lb.Connection(db)
        for stmt in model.ddl():
            conn.execute(stmt)
        for label, rows in by_label.items():
            if not rows:
                continue
            cols = model.node_columns(label)
            f = work / f"n_{label}.csv"
            with f.open("w", newline="") as fh:
                w = csv.writer(fh, lineterminator="\n")
                w.writerow(cols)
                for fqn, n in rows:
                    w.writerow([fqn] + [_cell(n.get(c)) for c in cols[1:]])
            conn.execute(f"COPY {label} FROM '{f}' ({CSV_OPTS})")
            counts[label] = len(rows)
        for rel, es in g.edges.items():
            if not es:
                continue
            cols = model.rel_columns(rel)
            pairs: dict[tuple[str, str], list] = {}
            for (a, b), c in es.items():
                pairs.setdefault((g.label(a), g.label(b)), []).append((a, b, c))
            multi = len(model.REL_TABLES[rel][0]) > 1
            for (la, lb_), rows in pairs.items():
                f = work / f"r_{rel}_{la}_{lb_}.csv"
                with f.open("w", newline="") as fh:
                    w = csv.writer(fh, lineterminator="\n")
                    w.writerow(["from", "to", *cols])
                    for a, b, c in rows:
                        w.writerow([a, b, *[_cell(c.get(x)) for x in cols]])
                pair_opt = f"from='{la}', to='{lb_}', " if multi else ""
                conn.execute(f"COPY {rel} FROM '{f}' ({pair_opt}{CSV_OPTS})")
            counts[rel] = len(es)
        del conn
        del db
        publish(tmp_db, db_path)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return counts


def publish(tmp_db: Path, db_path: Path) -> None:
    for side in (db_path.with_name(db_path.name + ".wal"),):
        side.unlink(missing_ok=True)
    os.replace(tmp_db, db_path)
    wal = tmp_db.with_name(tmp_db.name + ".wal")
    if wal.exists():
        os.replace(wal, db_path.with_name(db_path.name + ".wal"))
