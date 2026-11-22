"""Graph read tools (ports of apg's curated query tools) + the 3D asset tools.

Every query is parameterised (`$name`), so inputs can never inject Cypher.
Stored identities are repo-relative; path columns are rebased to absolute paths
under the caller's project root, as apg does at the tool boundary.
"""

from __future__ import annotations

import re
from pathlib import Path

from .. import paths
from ..query import query, to_csv
from . import Call, ToolError, arr, s, tool

TARGET = s("Graph target to query (see apg_targets). Defaults to the config's default_target.")
CODE_TYPE = s('Code type filter: "src", "test", "generated", "external", "model", "print", "docs", "config". Default "all".')
LIMIT = s("Max results (default 500, max 1000)")
WRITE_RE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|DROP|ALTER|COPY|REMOVE|INSTALL|LOAD|ATTACH|CALL)\b", re.I)


def limit(c: Call, default=500, cap=1000) -> int:
    try:
        return max(1, min(cap, int(c.get("limit", default))))
    except (TypeError, ValueError):
        return default


def stored_path(c: Call, p: str) -> str:
    return paths.rel(c.root, p)


def run(c: Call, cypher: str, params: dict | None = None, abs_cols: tuple[int, ...] = (), note: str | None = None) -> str:
    cols, rows = query(c.root, cypher, c.get("target"), params)
    if abs_cols:
        for r in rows:
            for i in abs_cols:
                if r[i]:
                    r[i] = str((c.root / r[i]).resolve()) if not str(r[i]).startswith("/") else r[i]
    out = to_csv(cols, rows)
    if not rows and note:
        out += f"\n{note}"
    return out


def ct_where(alias: str, c: Call, first: bool = True) -> tuple[str, dict]:
    ct = c.get("codeType", "all")
    if ct == "all":
        return "", {}
    return f"{' WHERE' if first else ' AND'} {alias}.code_type = $ct", {"ct": ct}


GRAPH_DOC = (
    "Graph schema (one graph per target). Code: Language-[Contains]->Module-[Contains]->File-[Contains]->Struct/Function; "
    "Function-[Calls]->Function; Function/Struct-[Uses]->Struct; *-[UnresolvedCall|UnresolvedUse]->UnresolvedTarget. "
    "3D: Language('3mf'|'blend')-[Contains]->Asset(fqn=repo path, format, units, code_type model|print); "
    "Asset-[Contains]->Scene/Collection/Object/Mesh/Material/BuildItem/Plate/PrintProfile; "
    "Scene/Collection-[Contains]->Collection/Object; Object-[Contains]->Object (parenting/components); "
    "Object-[HasMesh]->Mesh(vertices, triangles, dims_x/y/z mm, volume mm3, manifold, watertight); "
    "Object-[HasModifier]->Modifier(mod_type, position); Object|Mesh-[UsesMaterial]->Material(color); "
    "BuildItem(printable, transform)-[Builds]->Object; BuildItem-[OnPlate]->Plate(number); "
    "Asset|Plate-[ConfiguredBy]->PrintProfile(layer_height, infill, printer, filament); Asset|Object-[DerivedFrom]->Asset|Object "
    "(a .3mf/.step exported from a .blend or .cad.json, per package and per object). "
    "Parametric CAD (format cad, a .cad.json): Asset-[Contains]->Parameter(value, expr, min, max)/Feature/Solid; "
    "Object(obj_type cad_part)-[HasFeature]->Feature(op, position, mode); Feature|Parameter-[UsesParameter]->Parameter; "
    "Feature-[DependsOn]->Object (boolean/script input part) | Asset (imported STEP/BREP); "
    "Object-[HasSolid]->Solid(solids, faces, edges, volume, area, valid, closed); CAD/STEP objects also HasMesh (tessellated). "
    "STEP/BREP files are Assets (format step|brep) with one Object+Solid+Mesh per solid. "
    "Part FQNs are `<asset path>::<key>` (objects: name; others: mesh:<obj>, material:<name>, build:<i>, plate:<n>, profile:<name>, "
    "<obj>#<modifier>, param:<name>, <part>#<feature id>, solid:<part>). "
    "Spec: Component-[SpecImplementedBy]->code/Asset/Object/Mesh; Note-[Details]->*; Feedback-[Reviews]->*; "
    "Plan-[Contains]->PlanPhase-[Contains]->Task; Task-[AssignedTo]->Agent. JSON details live in `properties` strings."
)


@tool("apg_query", "Execute a read-only Cypher query on a target's graph (CSV with header). " + GRAPH_DOC,
      {"cypher": s("Cypher query, e.g. MATCH (o:Object)-[:HasMesh]->(m:Mesh) WHERE NOT m.manifold RETURN o.fqn", True),
       "target": TARGET})
def apg_query(c: Call):
    cy = c.need("cypher")
    if WRITE_RE.search(cy):
        raise ToolError("apg_query is read-only; mutate through apg_node/apg_edge/apg_plan_*/apg_3mf_edit/apg_blend_run/apg_cad_edit")
    return run(c, cy)


@tool("apg_targets", "List the configured graph targets (name, include/exclude globs, scanners) and whether each graph is built.")
def apg_targets(c: Call):
    from ..config import ApgConfig
    cfg = ApgConfig.load(c.root)
    lines = ["target,default,include,exclude,scanners,built"]
    for t in cfg.targets:
        built = paths.db_path(c.root, t.name).exists()
        lines.append(f"{t.name},{t.name == cfg.default_target},{';'.join(t.include)},{';'.join(t.exclude)},"
                     f"{';'.join(t.scanners) or 'auto'},{built}")
    return "\n".join(lines)


@tool("apg_scan", "Rescan a target (or all targets) into its graph. Run after every committed edit so the graph matches the tree.",
      {"target": TARGET, "all": s('"true" to scan every target'), "force": s('"true" to rebuild from scratch')},
      timeout_ms=1_800_000)
def apg_scan(c: Call):
    from ..scan import cmd_scan
    return "\n".join(cmd_scan(c.root, targets=[c.get("target")], all_targets=c.get("all") == "true",
                              force=c.get("force") == "true"))


# ------------------------------------------------------------------ code tools

@tool("apg_find_symbol", "Find nodes whose FQN contains a substring (any kind: Module, File, Struct, Function, Asset, Object, Mesh, ...).",
      {"name": s("Substring to match against node FQNs", True), "kind": s("Restrict to a node label"),
       "codeType": CODE_TYPE, "target": TARGET, "limit": s("Max results (default 50, max 500)")})
def apg_find_symbol(c: Call):
    kind = c.get("kind")
    if kind and not re.fullmatch(r"[A-Za-z]+", kind):
        raise ToolError("kind must be a node label")
    m = f"(n:{kind})" if kind else "(n)"
    w, p = ct_where("n", c, first=False)
    cy = f"MATCH {m} WHERE n.fqn CONTAINS $name{w} RETURN label(n) AS kind, n.fqn, n.path, n.start_line, n.end_line ORDER BY n.fqn LIMIT {limit(c, 50, 500)}"
    if not kind:
        cy = (f"MATCH (n) WHERE n.fqn CONTAINS $name AND label(n) <> 'Scan'"
              f" RETURN label(n) AS kind, n.fqn ORDER BY n.fqn LIMIT {limit(c, 50, 500)}")
    return run(c, cy, {"name": c.need("name"), **p}, note="no results")


@tool("apg_modules", "List modules (optionally whose FQN contains a string).",
      {"prefix": s("Only modules whose FQN contains this"), "target": TARGET, "limit": LIMIT})
def apg_modules(c: Call):
    return run(c, f"MATCH (m:Module) WHERE m.fqn CONTAINS $p RETURN m.fqn ORDER BY m.fqn LIMIT {limit(c, 200)}",
               {"p": c.get("prefix", "")})


@tool("apg_module_files", "List the files of a module.", {"fqn": s("Module FQN (language-rooted)", True),
                                                          "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT})
def apg_module_files(c: Call):
    w, p = ct_where("f", c)
    return run(c, f"MATCH (m:Module {{fqn: $fqn}})-[:Contains]->(f:File){w} RETURN f.fqn, f.start_line, f.end_line, f.code_type ORDER BY f.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn"), **p}, abs_cols=(0,))


@tool("apg_module_structs", "List the structs/classes declared in a module's files.",
      {"fqn": s("Module FQN", True), "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT})
def apg_module_structs(c: Call):
    w, p = ct_where("s", c)
    return run(c, f"MATCH (m:Module {{fqn: $fqn}})-[:Contains]->(:File)-[:Contains]->(s:Struct){w} RETURN s.fqn, s.path, s.start_line, s.end_line, s.code_type ORDER BY s.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn"), **p}, abs_cols=(1,))


@tool("apg_file_units", "List the structs/functions declared in a file, in line order.",
      {"path": s("File path (absolute or repo-relative)", True), "target": TARGET, "limit": LIMIT})
def apg_file_units(c: Call):
    return run(c, f"MATCH (f:File {{fqn: $p}})-[:Contains]->(n) RETURN label(n) AS kind, n.fqn, n.start_line, n.end_line ORDER BY n.start_line LIMIT {limit(c)}",
               {"p": stored_path(c, c.need("path"))}, note="no results (is the file inside the target?)")


@tool("apg_file_path", "Look up a file node and its module.", {"path": s("File path", True), "target": TARGET})
def apg_file_path(c: Call):
    p = stored_path(c, c.need("path"))
    out = run(c, "MATCH (m:Module)-[:Contains]->(f:File {fqn: $p}) RETURN m.fqn AS module, f.fqn, f.start_line, f.end_line, f.code_type", {"p": p})
    if len(out.splitlines()) > 1:
        return out
    return run(c, "MATCH (f:File {fqn: $p}) RETURN '' AS module, f.fqn, f.start_line, f.end_line, f.code_type", {"p": p},
               note="no File node at that path")


@tool("apg_methods", "List a struct's methods.", {"fqn": s("Struct FQN", True), "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT})
def apg_methods(c: Call):
    w, p = ct_where("f", c)
    return run(c, f"MATCH (s:Struct {{fqn: $fqn}})-[:Contains]->(f:Function){w} RETURN f.fqn, f.path, f.start_line, f.end_line, f.code_type ORDER BY f.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn"), **p}, abs_cols=(1,))


@tool("apg_struct", "Show a struct and its nested structs.", {"fqn": s("Struct FQN", True), "target": TARGET})
def apg_struct(c: Call):
    a = run(c, "MATCH (s:Struct {fqn: $fqn}) RETURN s.fqn, s.path, s.start_line, s.end_line, s.code_type", {"fqn": c.need("fqn")}, abs_cols=(1,))
    b = run(c, "MATCH (s:Struct {fqn: $fqn})-[:Contains]->(n:Struct) RETURN n.fqn, n.start_line, n.end_line ORDER BY n.start_line", {"fqn": c.need("fqn")})
    return f"{a}\n\nnested:\n{b}"


@tool("apg_callers", "Functions that call the given function (incoming Calls).",
      {"fqn": s("Target function FQN (overloads carry param suffixes)", True), "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT})
def apg_callers(c: Call):
    w, p = ct_where("c", c)
    return run(c, f"MATCH (c:Function)-[:Calls]->(t:Function {{fqn: $fqn}}){w} RETURN c.fqn, c.path, c.start_line, c.end_line, c.code_type ORDER BY c.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn"), **p}, abs_cols=(1,), note="no results (FQN is exact; use apg_find_symbol)")


@tool("apg_callees", "Functions the given function calls (outgoing Calls).",
      {"fqn": s("Source function FQN", True), "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT})
def apg_callees(c: Call):
    w, p = ct_where("c", c)
    return run(c, f"MATCH (f:Function {{fqn: $fqn}})-[:Calls]->(c:Function){w} RETURN c.fqn, c.path, c.start_line, c.end_line, c.code_type ORDER BY c.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn"), **p}, abs_cols=(1,), note="no results")


@tool("apg_uses", 'Type usage: direction "out" (default) = types X uses; "in" = units that use X.',
      {"fqn": s("Symbol FQN", True), "direction": s('"out" or "in"', enum=["out", "in"]), "target": TARGET, "limit": LIMIT})
def apg_uses(c: Call):
    if c.get("direction", "out") == "in":
        return run(c, f"MATCH (n)-[:Uses]->(s:Struct {{fqn: $fqn}}) RETURN label(n) AS kind, n.fqn AS user, n.path, n.start_line, n.end_line ORDER BY n.fqn LIMIT {limit(c)}",
                   {"fqn": c.need("fqn")}, abs_cols=(2,))
    return run(c, f"MATCH (n {{fqn: $fqn}})-[:Uses]->(s:Struct) RETURN s.fqn AS used_type, s.path, s.start_line, s.end_line, s.code_type ORDER BY s.fqn LIMIT {limit(c)}",
               {"fqn": c.need("fqn")}, abs_cols=(1,))


@tool("apg_unresolved", "Unresolved calls/uses of a unit (fqn) or of every unit in a file (path).",
      {"fqn": s("Function or Struct FQN"), "path": s("File path"), "target": TARGET, "limit": LIMIT})
def apg_unresolved(c: Call):
    if c.get("fqn"):
        return run(c, f"MATCH (n {{fqn: $fqn}})-[r:UnresolvedCall|UnresolvedUse]->(u:UnresolvedTarget) RETURN n.fqn AS source, label(r) AS edge, u.fqn, u.category ORDER BY u.fqn LIMIT {limit(c, 200)}",
                   {"fqn": c.get("fqn")})
    return run(c, f"MATCH (f:File {{fqn: $p}})-[:Contains]->(n)-[r:UnresolvedCall|UnresolvedUse]->(u:UnresolvedTarget) RETURN n.fqn AS source, label(r) AS edge, u.fqn, u.category ORDER BY n.fqn, u.fqn LIMIT {limit(c, 200)}",
               {"p": stored_path(c, c.need("path"))})


@tool("apg_hunk", "Structs/functions overlapping a line range of a file (map a diff hunk to graph units).",
      {"path": s("File path", True), "startLine": s("First line", True), "endLine": s("Last line", True),
       "kind": s('"Struct" or "Function"'), "target": TARGET})
def apg_hunk(c: Call):
    kinds = [c.get("kind")] if c.get("kind") else ["Struct", "Function"]
    parts = []
    for k in kinds:
        if k not in ("Struct", "Function"):
            raise ToolError("kind must be Struct or Function")
        parts.append(f"MATCH (n:{k}) WHERE n.path = $p AND n.start_line <= $e AND n.end_line >= $s RETURN '{k}' AS kind, n.fqn, n.start_line, n.end_line")
    cy = " UNION ALL ".join(parts)
    return run(c, cy, {"p": stored_path(c, c.need("path")), "s": int(c.need("startLine")), "e": int(c.need("endLine"))})


# -------------------------------------------------------------------- 3D tools

@tool("apg_assets", "List the 3D assets (.blend/.3mf/.cad.json/.step/.brep) in a target with object/mesh counts and print readiness.",
      {"format": s('"3mf", "blend", "cad", "step" or "brep"'), "codeType": CODE_TYPE, "target": TARGET, "limit": LIMIT}, bundle="3d")
def apg_assets(c: Call):
    conds, p = [], {}
    if c.get("format"):
        conds.append("a.format = $fmt")
        p["fmt"] = c.get("format")
    if c.get("codeType", "all") != "all":
        conds.append("a.code_type = $ct")
        p["ct"] = c.get("codeType")
    w = f" WHERE {' AND '.join(conds)}" if conds else ""
    return run(c, f"MATCH (a:Asset){w} OPTIONAL MATCH (a)-[:Contains]->(o:Object) OPTIONAL MATCH (o)-[:HasMesh]->(m:Mesh) "
                  f"RETURN a.fqn, a.format, a.code_type, a.units, count(DISTINCT o) AS objects, "
                  f"count(DISTINCT m) AS meshes, sum(CASE WHEN m.manifold THEN 0 ELSE 1 END) AS non_manifold_meshes "
                  f"ORDER BY a.fqn LIMIT {limit(c)}", p, abs_cols=(0,), note="no assets (run apg_scan for this target)")


@tool("apg_asset", "Everything in one asset: its parts (scenes, collections, objects, meshes, modifiers, materials, build items, plates, profiles) with key stats.",
      {"path": s("Asset path (absolute or repo-relative)", True), "target": TARGET}, bundle="3d")
def apg_asset(c: Call):
    p = stored_path(c, c.need("path"))
    head = run(c, "MATCH (a:Asset {fqn: $p}) RETURN a.fqn, a.format, a.units, a.generator, a.size_bytes, a.properties", {"p": p},
               note="no such asset in this target")
    parts = run(c, "MATCH (n) WHERE n.path = $p AND label(n) <> 'Asset' RETURN label(n) AS kind, n.fqn, n.name "
                   "ORDER BY kind, n.fqn", {"p": p})
    meshes = run(c, "MATCH (o:Object)-[:HasMesh]->(m:Mesh) WHERE m.path = $p RETURN o.name AS object, m.vertices, m.triangles, "
                    "m.dims_x, m.dims_y, m.dims_z, m.volume, m.manifold, m.watertight ORDER BY object", {"p": p})
    mods = run(c, "MATCH (o:Object)-[:HasModifier]->(x:Modifier) WHERE x.path = $p RETURN o.name AS object, x.position, x.name, x.mod_type, x.properties ORDER BY object, x.position", {"p": p})
    build = run(c, "MATCH (b:BuildItem)-[:Builds]->(o:Object) WHERE b.path = $p OPTIONAL MATCH (b)-[:OnPlate]->(pl:Plate) "
                   "RETURN b.fqn, o.name AS object, b.printable, b.transform, pl.number AS plate ORDER BY b.fqn", {"p": p})
    prof = run(c, "MATCH (a:Asset {fqn: $p})-[:ConfiguredBy]->(pp:PrintProfile) RETURN pp.fqn, pp.layer_height, pp.infill, pp.printer, pp.filament", {"p": p})
    return (f"{head}\n\nparts:\n{parts}\n\nmeshes:\n{meshes}\n\nmodifiers:\n{mods}\n\nbuild:\n{build}\n\nprofiles:\n{prof}")


@tool("apg_objects", "List objects across a target (or one asset) with dimensions (mm) and mesh printability.",
      {"asset": s("Restrict to one asset path"), "nonManifoldOnly": s('"true" to list only objects whose mesh is not manifold'),
       "target": TARGET, "limit": LIMIT}, bundle="3d")
def apg_objects(c: Call):
    p = {}
    w = ""
    if c.get("asset"):
        w = " WHERE o.path = $a"
        p["a"] = stored_path(c, c.get("asset"))
    if c.get("nonManifoldOnly") == "true":
        mesh = f"MATCH (o:Object)-[:HasMesh]->(m:Mesh){w}{' AND' if w else ' WHERE'} m.manifold = false"
    else:
        mesh = f"MATCH (o:Object){w} OPTIONAL MATCH (o)-[:HasMesh]->(m:Mesh)"
    return run(c, f"{mesh} RETURN o.fqn, o.obj_type, o.dims_x, o.dims_y, o.dims_z, "
                  f"m.triangles, m.volume, m.manifold, m.watertight ORDER BY o.fqn LIMIT {limit(c)}", p)


@tool("apg_object", "One object: properties, mesh stats, modifiers, materials, parent/children, build items, implementing Components and Notes.",
      {"fqn": s("Object FQN `<asset path>::<name>`", True), "target": TARGET}, bundle="3d")
def apg_object(c: Call):
    f = {"f": c.need("fqn")}
    a = run(c, "MATCH (o:Object {fqn: $f}) RETURN o.fqn, o.name, o.obj_type, o.dims_x, o.dims_y, o.dims_z, o.status, o.properties", f,
            note="no such object (use apg_objects / apg_find_symbol)")
    m = run(c, "MATCH (o:Object {fqn: $f})-[:HasMesh]->(m:Mesh) RETURN m.fqn, m.vertices, m.triangles, m.volume, m.manifold, m.watertight, m.properties", f)
    mods = run(c, "MATCH (o:Object {fqn: $f})-[:HasModifier]->(x:Modifier) RETURN x.position, x.name, x.mod_type, x.properties ORDER BY x.position", f)
    mats = run(c, "MATCH (o:Object {fqn: $f})-[:UsesMaterial]->(x:Material) RETURN x.fqn, x.color", f)
    tree = run(c, "MATCH (p)-[:Contains]->(o:Object {fqn: $f}) RETURN 'parent' AS rel, label(p) AS kind, p.fqn UNION ALL "
                  "MATCH (o:Object {fqn: $f})-[:Contains]->(ch:Object) RETURN 'child' AS rel, label(ch) AS kind, ch.fqn", f)
    builds = run(c, "MATCH (b:BuildItem)-[:Builds]->(o:Object {fqn: $f}) RETURN b.fqn, b.printable, b.transform", f)
    spec = run(c, "MATCH (x)-[r:SpecImplementedBy|Details]->(o:Object {fqn: $f}) RETURN label(r) AS edge, x.fqn, x.body", f)
    return (f"{a}\n\nmesh:\n{m}\n\nmodifiers:\n{mods}\n\nmaterials:\n{mats}\n\ntree:\n{tree}\n\nbuild:\n{builds}\n\nspec:\n{spec}")


@tool("apg_print_profile", "Slicer settings of a .3mf (typed columns + full settings JSON).",
      {"path": s("Asset path", True), "key": s("Only return this settings key from the JSON"), "target": TARGET}, bundle="3d")
def apg_print_profile(c: Call):
    import json
    cols, rows = query(c.root, "MATCH (a:Asset {fqn: $p})-[:ConfiguredBy]->(pp:PrintProfile) RETURN pp.fqn, pp.layer_height, pp.infill, pp.printer, pp.filament, pp.properties",
                       c.get("target"), {"p": stored_path(c, c.need("path"))})
    if not rows:
        return "no print profile (not a slicer project 3MF, or not in this target)"
    k = c.get("key")
    out = []
    for r in rows:
        settings = json.loads(r[5] or "{}")
        if k:
            out.append(f"{r[0]}: {k} = {settings.get(k)!r}")
        else:
            out.append(json.dumps({"fqn": r[0], "layer_height": r[1], "infill": r[2], "printer": r[3], "filament": r[4],
                                   "settings": settings}, indent=2))
    return "\n".join(out)


@tool("apg_cad_params", "A parametric CAD asset (.cad.json) from the graph: parameters (resolved value, expr, bounds) with "
      "the features and parts that use them, each part's feature tree (op, mode, dependencies) with B-Rep/mesh stats, "
      "and the assets/objects derived from it (3MF, STEP). Use before set-param to see what a change touches "
      "(apg_cad_edit impact gives the transitive set from the file itself).",
      {"path": s(".cad.json asset path", True), "target": TARGET}, bundle="3d")
def apg_cad_params(c: Call):
    f = {"p": stored_path(c, c.need("path"))}
    head = run(c, "MATCH (a:Asset {fqn: $p}) RETURN a.fqn, a.format, a.status, a.properties", f,
               note="no such asset in this target (run apg_scan)")
    params = run(c, "MATCH (x:Parameter) WHERE x.path = $p OPTIONAL MATCH (u)-[:UsesParameter]->(x) "
                    "RETURN x.name, x.value, x.expr, x.min, x.max, collect(u.fqn) AS used_by ORDER BY x.name", f)
    feats = run(c, "MATCH (o:Object)-[:HasFeature]->(ft:Feature) WHERE o.path = $p OPTIONAL MATCH (ft)-[:DependsOn]->(d) "
                   "RETURN o.name AS part, ft.position, ft.name, ft.op, ft.mode, collect(d.fqn) AS depends_on "
                   "ORDER BY part, ft.position", f)
    parts = run(c, "MATCH (o:Object) WHERE o.path = $p AND o.obj_type = 'cad_part' OPTIONAL MATCH (o)-[:HasSolid]->(sd:Solid) "
                   "OPTIONAL MATCH (o)-[:HasMesh]->(m:Mesh) RETURN o.name, o.status, o.dims_x, o.dims_y, o.dims_z, sd.solids, "
                   "sd.valid, sd.closed, sd.volume, m.manifold, m.watertight ORDER BY o.name", f)
    derived = run(c, "MATCH (d:Asset)-[r:DerivedFrom]->(a:Asset {fqn: $p}) RETURN 'asset' AS level, d.fqn, d.format, r.properties "
                     "UNION ALL MATCH (d:Object)-[r:DerivedFrom]->(o:Object) WHERE o.path = $p "
                     "RETURN 'object' AS level, d.fqn, o.name AS format, r.properties", f)
    return f"{head}\n\nparameters:\n{params}\n\nfeatures:\n{feats}\n\nparts:\n{parts}\n\nderived:\n{derived}"


# ------------------------------------------------------------------ JSON tool

@tool("apg_json", "A JSON/JSONC file's graphed tree in line order: each node's FQN, lines, JSON pointer, type and value "
      "(scalars) or items (scalar/nested lists); `truncated` marks where depth/item/budget limits stopped the graph "
      "(read those lines directly). Depth and list handling come from apg/config.json `structural.json`.",
      {"path": s("JSON file path (absolute or repo-relative)", True),
       "prefix": s("only nodes whose JSON pointer starts with this, e.g. /printer"), "target": TARGET})
def apg_json(c: Call):
    import json
    _, rows = query(c.root, "MATCH (s:Struct) WHERE s.path = $p AND s.fqn STARTS WITH 'json.' "
                            "RETURN s.fqn, s.start_line, s.end_line, s.properties ORDER BY s.start_line, s.fqn",
                    c.get("target"), {"p": stored_path(c, c.need("path"))})
    if not rows:
        return "no JSON nodes for that file in this target (is it included, and does the target scan `json`?)"
    out = ["fqn,lines,pointer,type,value"]
    for fqn, start, end, props in rows:
        p = json.loads(props or "{}")
        if c.get("prefix") and not p.get("pointer", "").startswith(c.get("prefix")):
            continue
        if "items" in p:
            v = json.dumps(p["items"]) + (" …" if p.get("items_truncated") else "")
        elif "value" in p:
            v = json.dumps(p["value"])
        elif p.get("type") == "object":
            v = f"{p.get('children', 0)} children"
        else:
            v = f"{p.get('length', 0)} items"
        if p.get("truncated"):
            v += f" (truncated{', graphed ' + str(p['graphed']) if 'graphed' in p else ''})"
        out.append(f"{fqn},{start}-{end},{p.get('pointer', '')},{p.get('type', '')},{v}")
    return "\n".join(out)
