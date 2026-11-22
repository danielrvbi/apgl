"""`apgl query` — read-only Cypher against one target's graph (port of apg `src/query.rs`).

Output is CSV (header + rows) like apg, or JSON (`--json`: list of row objects).
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import ladybug as lb

from . import paths
from .lbdb import database
from .config import ApgConfig

NO_DB = "no graph for target `{t}` yet ({p} missing). Fix: run `apgl scan --target {t}`."


def resolve_target(root: Path, target: str | None) -> str:
    return ApgConfig.load(root).target(target).name


def open_db(root: Path, target: str, read_only: bool = True):
    p = paths.db_path(root, target)
    if not p.exists():
        raise FileNotFoundError(NO_DB.format(t=target, p=paths.rel(root, p)))
    db = database(p, read_only=read_only)
    return db, lb.Connection(db)


def run(conn, cypher: str, params: dict | None = None) -> tuple[list[str], list[list]]:
    res = conn.execute(cypher, params or {})
    if isinstance(res, list):  # multi-statement: last result
        res = res[-1]
    cols = res.get_column_names()
    rows = []
    while res.has_next():
        rows.append(res.get_next())
    return cols, rows


def to_csv(cols: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow(["" if v is None else (str(v).lower() if isinstance(v, bool) else v) for v in r])
    return buf.getvalue().rstrip("\n")


def query(root: Path, cypher: str, target: str | None = None, params: dict | None = None):
    t = resolve_target(root, target)
    from . import session
    live = session.client(root)
    if live is not None:
        return live.query(cypher, params, target=t)
    db, conn = open_db(root, t)
    try:
        return run(conn, cypher, params)
    finally:
        del conn, db


def cmd_query(root: Path, cypher: str, target: str | None = None, as_json: bool = False) -> str:
    cols, rows = query(root, cypher, target)
    if as_json:
        return json.dumps([dict(zip(cols, r)) for r in rows], indent=2, default=str)
    return to_csv(cols, rows)
