"""Two-pass ingestion of unified-schema records into a Graph (port of apg `src/ingest`).

Pass A streams node records and renders canonical FQNs:
  module    `<language>.<identity>`            (identity rendered repo-relative)
  struct    `<rooted parent>.<name>`
  function  `<rooted parent>.<name>`, overloads `…name(T1,T2)`, Go init `…init#<file>`
  file      its repo-relative path
  agent     `agent.<file-stem>`
  asset     its repo-relative path              (apgl)
  part      `<asset fqn>::<key>`                (apgl; collisions get `~2`, `~3`…)
Scanners never compute FQNs; they emit opaque ids that edges reference.
Pass B renders functions (struct beats function), then modules (struct/function
beat module), Language nodes and File→unit containment. Pass C resolves edges.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable

from ..config import ApgConfig, classify_code_type, is_build_output_path, STRUCTURAL_LANGUAGES
from ..graph import Graph
from ..schema import model

SCAN_HEAD = "scan/HEAD"

PART_LABELS = {
    "scene": "Scene", "collection": "Collection", "object": "Object", "mesh": "Mesh", "modifier": "Modifier",
    "material": "Material", "build_item": "BuildItem", "plate": "Plate", "print_profile": "PrintProfile",
    "parameter": "Parameter", "feature": "Feature", "solid": "Solid",
}
PART_TYPED = {
    "Object": ["obj_type", "dims_x", "dims_y", "dims_z"],
    "Mesh": ["vertices", "triangles", "dims_x", "dims_y", "dims_z", "volume", "manifold", "watertight"],
    "Modifier": ["mod_type", "position"],
    "Material": ["color"],
    "BuildItem": ["printable", "transform"],
    "Plate": ["number"],
    "PrintProfile": ["layer_height", "infill", "printer", "filament"],
    "Parameter": ["value", "expr", "min", "max"],
    "Feature": ["op", "position", "mode"],
    "Solid": ["solids", "faces", "edges", "volume", "area", "valid", "closed"],
}
PLANNED_KINDS = {"module": "Module", "file": "File", "struct": "Struct", "function": "Function",
                 "asset": "Asset", "object": "Object", "parameter": "Parameter"}


@dataclass
class IngestOptions:
    language: str = ""
    base: Path | None = None  # identity base (git toplevel / scan root); None = verbatim paths
    config: ApgConfig | None = None
    blacklist: list[str] = field(default_factory=list)  # FQN prefixes
    is_ignored: object = None  # callable(relpath) -> bool (gitignore probe)
    target_admits: object = None  # callable(relpath) -> bool (the scanned target's scope)


@dataclass
class IngestReport:
    skipped: int = 0
    shadowed_modules: int = 0
    shadowed_functions: int = 0
    dangling_edges: int = 0
    deduped_parts: int = 0


def repo_relative_identity(base: Path | None, path: str) -> str:
    if base is None or str(base) == "":
        return path
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute():
        try:
            p = p.relative_to(PurePosixPath(str(base)))
        except ValueError:
            return p.name
    out: list[str] = []
    for part in p.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not out:
                return PurePosixPath(path).name
            out.pop()
            continue
        if part == "/":
            continue
        out.append(part)
    return "/".join(out)


def root_module_fqn(lang: str, identity: str, base: Path | None) -> str:
    return f"{lang}.{repo_relative_identity(base, identity)}"


def _has_module_prefix(ids: set[str], name: str) -> bool:
    if name in ids:
        return True
    for i in range(len(name) - 1, 0, -1):
        if name[i] in "./" and name[:i] in ids:
            return True
    return False


def file_basename(f: str) -> str:
    return PurePosixPath(f).name or f


def render_function_fqns(decls: list[dict]) -> list[tuple[str, str]]:
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, d in enumerate(decls):
        groups[(d["parent"], d["name"])].append(i)
    out = []
    for (parent, name), idxs in groups.items():
        if name == "init" and any(decls[i]["language"] == "go" for i in idxs):
            for i in idxs:
                out.append((decls[i]["id"], f"{parent}.init#{file_basename(decls[i]['file'] or decls[i]['path'])}"))
        elif len(idxs) == 1:
            out.append((decls[idxs[0]]["id"], f"{parent}.{name}"))
        elif all(decls[i]["language"] == "py" for i in idxs):
            buckets: dict[str, list[int]] = defaultdict(list)
            for i in idxs:
                buckets[",".join(decls[i]["params"])].append(i)
            for params, members in buckets.items():
                if len(members) > 1:
                    for i in members:
                        d = decls[i]
                        out.append((d["id"], f"{parent}.{name}({params})#{file_basename(d['file'] or d['path'])}:{d['start_line']}"))
                else:
                    out.append((decls[members[0]]["id"], f"{parent}.{name}({params})"))
        else:
            for i in idxs:
                d = decls[i]
                out.append((d["id"], f"{parent}.{name}({','.join(d['params'])})"))
    return out


def _props(p) -> str:
    if not p:
        return "{}"
    if isinstance(p, str):
        return p
    return json.dumps(p, sort_keys=True, default=str)


def ingest(records: Iterable[dict], opts: IngestOptions, prune: bool = True) -> tuple[Graph, IngestReport]:
    """`prune=False` keeps edges whose endpoint is outside this record set (the
    layer re-projection resolves those against an existing graph)."""
    g = Graph()
    rep = IngestReport()
    base = opts.base
    cfg = opts.config
    lang = opts.language
    id_to_fqn: dict[str, str] = {}
    seen: dict[str, tuple[str, str]] = {}  # fqn -> (id, label) for struct/function claims
    funcs: list[dict] = []
    files: dict[str, str] = {}  # identity -> parent module fqn
    modules: list[str] = []
    module_ids: dict[str, set[str]] = defaultdict(set)
    module_lang: dict[str, str] = {}
    languages: list[str] = []
    declared: set[str] = set()
    asset_of_id: dict[str, str] = {}
    part_keys: set[str] = set()
    spool: list[tuple[str, dict, str]] = []  # (wire type, record, lang)
    planned: list[tuple[str, str, str | None]] = []  # admitted after real code (scan replaces planned)

    def blacklisted(fqn: str, path: str | None, lang: str) -> bool:
        if any(fqn.startswith(p) for p in opts.blacklist):
            return True
        if path is None:
            return False
        if is_build_output_path(path) or path == "apg" or path.startswith("apg/"):
            return True
        if lang in STRUCTURAL_LANGUAGES and cfg and cfg.structural:
            inc, exc = cfg.structural.get("include") or [], cfg.structural.get("exclude") or []
            from ..config import matches_glob
            if inc and not any(matches_glob(x, path) for x in inc):
                return True
            if any(matches_glob(x, path) for x in exc):
                return True
        if opts.target_admits and not opts.target_admits(path):
            return True
        if opts.is_ignored and opts.is_ignored(path):
            return True
        return False

    def rooted_scope(lang: str, parent: str) -> str:
        if not parent:
            return lang if lang == "csharp" else ""
        if lang == "cobol" and "" in module_ids[lang] and not _has_module_prefix(module_ids[lang], parent):
            return f"{root_module_fqn(lang, '', base)}.{parent}"
        return root_module_fqn(lang, parent, base)

    def root_endpoint(lang: str, e: str) -> str:
        if e in declared or e in asset_of_id:
            return e
        ids = module_ids.get(lang)
        if ids and _has_module_prefix(ids, e):
            return root_module_fqn(lang, e, base)
        return e

    def claim(rid: str, fqn: str, label: str):
        prev = seen.get(fqn)
        if prev is not None and prev[1] == label:
            raise ValueError(f"FQN collision: `{fqn}` claimed by both `{prev[0]}` and `{rid}`")
        seen.setdefault(fqn, (rid, label))

    for r in records:
        t = r.get("type")
        if t == "module":
            rooted = root_module_fqn(lang, r["fqn"], base)
            if blacklisted(rooted, None, lang):
                rep.skipped += 1
                continue
            module_ids[lang].add(r["fqn"])
            module_lang[rooted] = lang
            if lang not in languages:
                languages.append(lang)
            if rooted not in modules:
                modules.append(rooted)
        elif t == "struct":
            declared.add(r["id"])
            fqn = f"{rooted_scope(lang, r.get('parent', ''))}.{r['name']}"
            claim(r["id"], fqn, "Struct")
            id_to_fqn[r["id"]] = fqn
            ident = repo_relative_identity(base, r["path"])
            if blacklisted(fqn, ident, lang):
                rep.skipped += 1
                continue
            g.add_node(fqn, "Struct", path=ident, start=r.get("start", 0), end=r.get("end", 0),
                       start_line=r.get("start_line", 0), end_line=r.get("end_line", 0),
                       code_type=classify_code_type(ident, fqn, lang, cfg), status=None,
                       properties=_props(r.get("properties")))
        elif t == "function":
            declared.add(r["id"])
            funcs.append({
                "id": r["id"], "parent": rooted_scope(lang, r.get("parent", "")), "name": r["name"],
                "params": list(r.get("params") or []), "file": r.get("file") or "",
                "path": repo_relative_identity(base, r["path"]), "start": r.get("start", 0),
                "end": r.get("end", 0), "start_line": r.get("start_line", 0), "end_line": r.get("end_line", 0),
                "language": lang,
            })
        elif t == "file":
            parent = r.get("parent", "")
            if not parent and lang in STRUCTURAL_LANGUAGES:
                parent = root_module_fqn(lang, "", base)
            elif not parent and lang == "csharp":
                parent = lang
            else:
                parent = rooted_scope(lang, parent)
            ident = repo_relative_identity(base, r["path"])
            if blacklisted(parent, ident, lang):
                rep.skipped += 1
                continue
            if parent == lang and lang not in languages:
                languages.append(lang)
            if ident not in files:
                files[ident] = parent
                g.add_node(ident, "File", start_line=r.get("start_line", 0), end_line=r.get("end_line", 0),
                           code_type=classify_code_type(ident, ident, lang, cfg), status=None)
        elif t == "agent":
            ident = repo_relative_identity(base, r["path"])
            g.add_node(f"agent.{r['name']}", "Agent", path=ident, start_line=r.get("start_line", 0),
                       end_line=r.get("end_line", 0), code_type=classify_code_type(ident, r["name"], "agent", cfg))
        elif t == "unresolved":
            if r["fqn"] not in g.nodes:
                g.add_node(r["fqn"], "UnresolvedTarget", category=r.get("category"))
        elif t == "lang_switch":
            lang = r["language"]
        elif t == "scan_meta":
            gc = r.get("git_clean")
            g.add_node(SCAN_HEAD, "Scan", git_sha=r.get("git_sha"),
                       git_clean=None if gc is None else ("true" if gc else "false"),
                       content_key=r.get("content_key"), scanned_at=r.get("scanned_at"), target=r.get("target"))
        # ---------------------------------------------------------- 3D (apgl)
        elif t == "asset":
            ident = repo_relative_identity(base, r["path"])
            if blacklisted(ident, ident, lang):
                rep.skipped += 1
                continue
            asset_of_id[r["id"]] = ident
            id_to_fqn[r["id"]] = ident
            if lang and lang not in languages:
                languages.append(lang)
            g.add_node(ident, "Asset", path=ident, format=r.get("format") or lang, units=r.get("units"),
                       generator=r.get("generator"), size_bytes=r.get("size_bytes"),
                       code_type=classify_code_type(ident, ident, lang or r.get("format", ""), cfg),
                       properties=_props(r.get("properties")), status=r.get("status"))
            if lang:
                g.add_edge("Contains", lang, ident, properties="{}")
        elif t == "part":
            asset = asset_of_id.get(r.get("asset", ""))
            if asset is None:
                rep.skipped += 1
                continue
            label = PART_LABELS.get(r.get("kind", ""))
            if label is None:
                raise ValueError(f"part kind must be one of {sorted(PART_LABELS)}, got {r.get('kind')!r}")
            key = r.get("key") or r.get("name") or r["id"]
            fqn = f"{asset}::{key}"
            n = 2
            while fqn in part_keys:
                fqn = f"{asset}::{key}~{n}"
                n += 1
            if n > 2:
                rep.deduped_parts += 1
            part_keys.add(fqn)
            id_to_fqn[r["id"]] = fqn
            declared.add(r["id"])
            cols = {c: r.get(c) for c in PART_TYPED.get(label, [])}
            if isinstance(cols.get("transform"), (list, tuple)):
                cols["transform"] = " ".join(str(x) for x in cols["transform"])
            g.add_node(fqn, label, path=asset, name=r.get("name") or key,
                       code_type=g.nodes[asset]["code_type"], properties=_props(r.get("properties")),
                       status=r.get("status"), **cols)
        # ------------------------------------------------- authored / transient
        elif t == "planned_node":
            label = PLANNED_KINDS.get(r.get("kind", ""))
            if label is None:
                raise ValueError(f"planned_node kind must be one of {sorted(PLANNED_KINDS)}")
            planned.append((r["fqn"], label, r.get("name")))
            if r.get("parent"):
                spool.append(("contains", {"from": r["parent"], "to": r["fqn"]}, lang))
        elif t in model.WIRE_NODE_LABEL:
            label = model.WIRE_NODE_LABEL[t]
            cols = {c: r.get(c) for c in model.node_columns(label)[1:] if c in r}
            if "properties" in dict(model.NODE_TABLES[label]):
                cols["properties"] = _props(r.get("properties"))
            g.add_node(r["fqn"], label, **cols)
        elif t in model.WIRE_TO_REL:
            spool.append((t, r, lang))
        else:
            raise ValueError(f"unknown record type {t!r}")

    # Pass B: functions (struct beats function), then modules.
    for rid, fqn in render_function_fqns(funcs):
        prev = seen.get(fqn)
        if prev is None:
            seen[fqn] = (rid, "Function")
            id_to_fqn[rid] = fqn
        elif prev[1] == "Struct":
            rep.shadowed_functions += 1
        else:
            raise ValueError(f"FQN collision: `{fqn}` claimed by both `{prev[0]}` and `{rid}`")
    for f in funcs:
        fqn = id_to_fqn.get(f["id"])
        if fqn is None:
            continue
        if blacklisted(fqn, f["path"], f["language"]):
            rep.skipped += 1
            continue
        g.add_node(fqn, "Function", path=f["path"], start=f["start"], end=f["end"], start_line=f["start_line"],
                   end_line=f["end_line"], code_type=classify_code_type(f["path"], fqn, f["language"], cfg),
                   status=None, params=",".join(f["params"]))
    shadowed: set[str] = set()
    for m in modules:
        if m in seen:
            shadowed.add(m)
            rep.shadowed_modules += 1
            continue
        seen[m] = (m, "Module")
        g.add_node(m, "Module", status=None)
    for l in languages:
        g.add_node(l, "Language")
    for m, l in module_lang.items():
        if g.label(m) == "Module":
            g.add_edge("Contains", l, m, properties="{}")
    for ident, parent in files.items():
        if parent and g.label(parent) in ("Module", "Language"):
            g.add_edge("Contains", parent, ident, properties="{}")
    for fqn, n in list(g.nodes.items()):
        if n["label"] in ("Struct", "Function") and g.label(n.get("path", "")) == "File":
            g.add_edge("Contains", n["path"], fqn, properties="{}")

    # Planned implementation nodes: a real node at the same FQN replaces them.
    for fqn, label, name in planned:
        if fqn in g.nodes:
            continue
        extra = {"name": name} if label in ("Object",) else {}
        g.add_node(fqn, label, status="planned", **extra)

    # Pass C: edges.
    def resolve(x: str) -> str:
        return id_to_fqn.get(x, x)

    for t, r, elang in spool:
        rel = model.WIRE_TO_REL[t]
        a, b = r["from"], r["to"]
        if rel == "Contains":
            ids = module_ids.get(elang, set())
            a = root_module_fqn(elang, a, base) if a in ids else a
            b = root_module_fqn(elang, b, base) if b in ids else b
            if a in shadowed:
                continue
        elif rel in ("Calls", "Uses", "UnresolvedCall", "UnresolvedUse"):
            a = root_endpoint(elang, a)
            if rel in ("Calls", "Uses"):
                copy = (r.get("properties") or {}).get("kind") == "copy"
                b = repo_relative_identity(base, b) if copy else root_endpoint(elang, b)
        a, b = resolve(a), resolve(b)
        if rel in ("UnresolvedCall", "UnresolvedUse"):
            if b not in g.nodes:
                g.add_node(b, "UnresolvedTarget", category=None)
        if any(a.startswith(p) or b.startswith(p) for p in opts.blacklist):
            rep.skipped += 1
            continue
        if rel == "AppliesTo" and b not in g.nodes:
            g.add_node(b, "Language")
        cols = {}
        if model.REL_TABLES[rel][1]:
            cols["properties"] = _props(r.get("properties"))
        for c, _ in model.REL_TABLES[rel][2]:
            cols[c] = r.get(c)
        g.add_edge(rel, a, b, **cols)

    rep.dangling_edges = g.prune_edges() if prune else 0
    return g, rep
