"""The graph model — single source for the DDL, the loader and edge routing.

Port of apg's `src/load/tables.rs` DDL (code + authored + transient tables) plus
the apgl 3D-asset tables. Every table set here is enumerated once; the DDL,
the CSV load files and the edge router all derive from it so they cannot drift.
"""

from __future__ import annotations

# ------------------------------------------------------------------ node tables
# label -> [(column, type)]  (fqn STRING PRIMARY KEY is implicit and first)

AUTHORED_COLS = [("name", "STRING"), ("body", "STRING"), ("properties", "STRING"), ("updated", "INT64")]
LOC_COLS = [("path", "STRING"), ("start", "INT64"), ("end", "INT64"), ("start_line", "INT64"),
            ("end_line", "INT64"), ("code_type", "STRING"), ("status", "STRING")]
ASSET_PART_COLS = [("path", "STRING"), ("name", "STRING"), ("code_type", "STRING"), ("properties", "STRING"),
                   ("status", "STRING")]

NODE_TABLES: dict[str, list[tuple[str, str]]] = {
    # --- scanned code (tier 4)
    "Module": [("status", "STRING")],
    "Language": [],
    "Scan": [("git_sha", "STRING"), ("git_clean", "STRING"), ("content_key", "STRING"), ("scanned_at", "STRING"),
             ("target", "STRING")],
    "Struct": LOC_COLS + [("properties", "STRING")],  # e.g. JSON node type/value/pointer
    "Function": LOC_COLS + [("params", "STRING")],
    "File": [("start_line", "INT64"), ("end_line", "INT64"), ("code_type", "STRING"), ("status", "STRING")],
    "UnresolvedTarget": [("category", "STRING")],
    "Agent": [("path", "STRING"), ("start_line", "INT64"), ("end_line", "INT64"), ("code_type", "STRING")],
    # --- scanned 3D assets (tier 4, apgl)
    "Asset": [("path", "STRING"), ("format", "STRING"), ("code_type", "STRING"), ("units", "STRING"),
              ("generator", "STRING"), ("size_bytes", "INT64"), ("properties", "STRING"), ("status", "STRING")],
    "Scene": ASSET_PART_COLS,
    "Collection": ASSET_PART_COLS,
    "Object": ASSET_PART_COLS + [("obj_type", "STRING"), ("dims_x", "DOUBLE"), ("dims_y", "DOUBLE"),
                                 ("dims_z", "DOUBLE")],
    "Mesh": ASSET_PART_COLS + [("vertices", "INT64"), ("triangles", "INT64"), ("dims_x", "DOUBLE"),
                               ("dims_y", "DOUBLE"), ("dims_z", "DOUBLE"), ("volume", "DOUBLE"),
                               ("manifold", "BOOLEAN"), ("watertight", "BOOLEAN")],
    "Modifier": ASSET_PART_COLS + [("mod_type", "STRING"), ("position", "INT64")],
    "Material": ASSET_PART_COLS + [("color", "STRING")],
    "BuildItem": ASSET_PART_COLS + [("printable", "BOOLEAN"), ("transform", "STRING")],
    "Plate": ASSET_PART_COLS + [("number", "INT64")],
    "PrintProfile": ASSET_PART_COLS + [("layer_height", "DOUBLE"), ("infill", "STRING"), ("printer", "STRING"),
                                       ("filament", "STRING")],
    # --- parametric CAD (.cad.json via build123d; 3d bundle). CAD parts are `Object`s (obj_type cad_part).
    "Parameter": ASSET_PART_COLS + [("value", "DOUBLE"), ("expr", "STRING"), ("min", "DOUBLE"), ("max", "DOUBLE")],
    "Feature": ASSET_PART_COLS + [("op", "STRING"), ("position", "INT64"), ("mode", "STRING")],
    "Solid": ASSET_PART_COLS + [("solids", "INT64"), ("faces", "INT64"), ("edges", "INT64"), ("volume", "DOUBLE"),
                                ("area", "DOUBLE"), ("valid", "BOOLEAN"), ("closed", "BOOLEAN")],
    # --- authored durable (apg/layers/**)
    "Requirement": [("id", "STRING"), ("title", "STRING"), ("body", "STRING"), ("feature", "STRING"),
                    ("properties", "STRING"), ("updated", "INT64")],
    "Note": [("body", "STRING"), ("kind", "STRING"), ("properties", "STRING"), ("updated", "INT64")],
    "Stakeholder": AUTHORED_COLS,
    "Entity": AUTHORED_COLS,
    "System": AUTHORED_COLS,
    "Container": [("name", "STRING"), ("kind", "STRING"), ("body", "STRING"), ("properties", "STRING"),
                  ("updated", "INT64")],
    "Component": AUTHORED_COLS,
    "User": AUTHORED_COLS,
    "DomainGroup": [("name", "STRING"), ("attribute", "STRING"), ("root", "STRING"), ("body", "STRING"),
                    ("properties", "STRING"), ("updated", "INT64")],
    "Value": AUTHORED_COLS,
    "Service": AUTHORED_COLS,
    "Person": AUTHORED_COLS,
    "Actor": AUTHORED_COLS,
    "Role": AUTHORED_COLS,
    "Constraint": AUTHORED_COLS,
    # --- transient (apg/.trans/**)
    "Feedback": [("body", "STRING"), ("status", "STRING"), ("disposition", "STRING")],
    "Plan": [("title", "STRING"), ("strategy", "STRING")],
    "PlanPhase": [("number", "INT64"), ("title", "STRING"), ("deliverable", "STRING"), ("status", "STRING")],
    "Task": [("title", "STRING"), ("status", "STRING")],
    "PendingRemoval": [],
}

CODE_LABELS = ["Module", "File", "Struct", "Function"]
ASSET_LABELS = ["Asset", "Scene", "Collection", "Object", "Mesh", "Modifier", "Material", "BuildItem", "Plate",
                "PrintProfile", "Parameter", "Feature", "Solid"]
# Implementation-tier labels a Component may claim / a Note may detail / a task may touch.
IMPL_LABELS = CODE_LABELS + ["Asset", "Object", "Mesh", "Parameter"]
AUTHORED_LABELS = ["Requirement", "Stakeholder", "Entity", "System", "Container", "Component", "User",
                   "DomainGroup", "Value", "Service", "Person", "Actor", "Role", "Constraint"]
PLAN_LABELS = ["Plan", "PlanPhase", "Task"]

# ------------------------------------------------------------------- rel tables
# rel -> (pairs, has_properties, extra columns)

REL_TABLES: dict[str, tuple[list[tuple[str, str]], bool, list[tuple[str, str]]]] = {}


def _rel(name, pairs, props=True, extra=None):
    REL_TABLES[name] = (pairs, props, extra or [])


_rel("Contains", [
    ("Language", "Module"), ("Language", "File"), ("Module", "Module"), ("Module", "File"),
    ("File", "Struct"), ("File", "Function"), ("Struct", "Struct"), ("Struct", "Function"),
    ("Plan", "PlanPhase"), ("PlanPhase", "Task"), ("Requirement", "Requirement"),
    ("DomainGroup", "DomainGroup"), ("DomainGroup", "Entity"), ("DomainGroup", "Service"),
    ("Entity", "Value"), ("System", "Container"), ("Container", "Component"),
    # 3D containment
    ("Language", "Asset"), ("Asset", "Scene"), ("Asset", "Object"), ("Asset", "Mesh"), ("Asset", "Material"),
    ("Asset", "BuildItem"), ("Asset", "Plate"), ("Asset", "PrintProfile"), ("Asset", "Collection"),
    ("Scene", "Collection"), ("Scene", "Object"), ("Collection", "Collection"), ("Collection", "Object"),
    ("Object", "Object"), ("Asset", "Parameter"), ("Asset", "Feature"), ("Asset", "Solid"),
])
_rel("Calls", [("Function", "Function"), ("Service", "Service"), ("Actor", "Service")])
_rel("Uses", [("Function", "Struct"), ("Struct", "Struct"), ("Struct", "File"), ("Person", "Component")])
_rel("UnresolvedCall", [("Function", "UnresolvedTarget")], props=False, extra=[("target_type", "STRING")])
_rel("UnresolvedUse", [("Function", "UnresolvedTarget"), ("Struct", "UnresolvedTarget")], props=False)
_DETAIL_TARGETS = IMPL_LABELS + PLAN_LABELS + [l for l in AUTHORED_LABELS if l not in ("Actor", "Role")]
_rel("Details", [("Note", t) for t in _DETAIL_TARGETS])
_rel("Reviews", [("Feedback", t) for t in _DETAIL_TARGETS + ["Note"]], props=False)
_rel("Gates", [("PlanPhase", "PlanPhase")], props=False)
_rel("Satisfies", [("PlanPhase", "Requirement")], props=False)
_rel("DrivenBy", [("Service", "Requirement")])
_rel("Represents", [("Actor", "User"), ("Person", "Actor")])
_rel("SpecImplementedBy", [("Component", t) for t in IMPL_LABELS])
_rel("Publishes", [("Service", "Entity")])
_rel("Subscribes", [("Service", "Entity"), ("Actor", "Entity")])
_rel("Requires", [("Stakeholder", "Requirement"), ("User", "Requirement")])
_rel("Reads", [("Service", "Entity")])
_rel("Writes", [("Service", "Entity")])
_rel("IsRole", [("Container", "Role"), ("Component", "Role")])
_rel("Realises", [("Component", "Service")])
_rel("AppliesTo", [("Constraint", "Language")])
# 3D asset relationships
_rel("HasMesh", [("Object", "Mesh")])
_rel("HasModifier", [("Object", "Modifier")])
_rel("UsesMaterial", [("Object", "Material"), ("Mesh", "Material")])
_rel("Builds", [("BuildItem", "Object")])
_rel("OnPlate", [("BuildItem", "Plate"), ("Object", "Plate")])
_rel("ConfiguredBy", [("Asset", "PrintProfile"), ("Plate", "PrintProfile")])
_rel("DerivedFrom", [("Asset", "Asset"), ("Object", "Object")])
# parametric CAD: the feature tree and its declared dependencies
_rel("HasFeature", [("Object", "Feature")])
_rel("UsesParameter", [("Feature", "Parameter"), ("Parameter", "Parameter")])
_rel("DependsOn", [("Feature", "Object"), ("Feature", "Asset")])
_rel("HasSolid", [("Object", "Solid")])

# Transient task edges (apg SCHEMA.md phase 4) + the 3D operation edges.
TASK_OP_KINDS = {
    "Module": ["Create", "Modify", "Delete", "Move", "Rename"],
    "File": ["Create", "Modify", "Delete", "Move", "Rename"],
    "Struct": ["Create", "Modify", "Delete", "Move", "Rename"],
    "Function": ["Create", "Modify", "Delete", "Move", "Rename"],
    "Asset": ["Create", "Modify", "Delete", "Move", "Rename"],
    "Object": ["Create", "Modify", "Delete", "Rename"],
    "Parameter": ["Create", "Modify", "Delete", "Rename"],
}
TASK_EDGE_TABLES: list[str] = ["AssignedTo", "Implements", "Target"]
_rel("AssignedTo", [("Task", "Agent")], props=False)
_rel("Implements", [("Task", "Component")], props=False)
_rel("Target", [("Task", t) for t in TASK_OP_KINDS], props=False)
for _label, _ops in TASK_OP_KINDS.items():
    for _op in _ops:
        TASK_EDGE_TABLES.append(f"{_label}{_op}")
        _rel(f"{_label}{_op}", [("Task", _label)], props=False)

# --------------------------------------------------------------- wire spelling
# Record `type` spelling -> rel table (apg's serde renames, plus the 3D kinds).

WIRE_TO_REL: dict[str, str] = {
    "contains": "Contains", "calls": "Calls", "uses": "Uses",
    "unresolved_call": "UnresolvedCall", "unresolved_use": "UnresolvedUse",
    "details": "Details", "reviews": "Reviews", "gates": "Gates", "satisfies": "Satisfies",
    "driven-by": "DrivenBy", "represents": "Represents", "implemented-by": "SpecImplementedBy",
    "publishes": "Publishes", "subscribes": "Subscribes", "requires": "Requires", "reads": "Reads",
    "writes": "Writes", "is-role": "IsRole", "realises": "Realises", "applies-to": "AppliesTo",
    "assigned-to": "AssignedTo", "implements": "Implements", "target": "Target",
    "has_mesh": "HasMesh", "has_modifier": "HasModifier", "uses_material": "UsesMaterial",
    "builds": "Builds", "on_plate": "OnPlate", "configured_by": "ConfiguredBy", "derived_from": "DerivedFrom",
    "has_feature": "HasFeature", "uses_parameter": "UsesParameter", "depends_on": "DependsOn", "has_solid": "HasSolid",
}
for _label, _ops in TASK_OP_KINDS.items():
    for _op in _ops:
        WIRE_TO_REL[f"{_label.lower()}_{_op.lower()}"] = f"{_label}{_op}"
REL_TO_WIRE = {v: k for k, v in WIRE_TO_REL.items()}

# Record `type` spelling -> node label for the record kinds that carry an FQN.
WIRE_NODE_LABEL = {
    "requirement": "Requirement", "stakeholder": "Stakeholder", "entity": "Entity", "system": "System",
    "container": "Container", "component": "Component", "user": "User", "group": "DomainGroup",
    "value": "Value", "service": "Service", "person": "Person", "actor": "Actor", "role": "Role",
    "constraint": "Constraint", "note": "Note", "feedback": "Feedback", "plan": "Plan",
    "plan_phase": "PlanPhase", "task": "Task",
}

PAIR_TABLE: dict[tuple[str, str, str], bool] = {}
for _r, (_pairs, _p, _x) in REL_TABLES.items():
    for _a, _b in _pairs:
        PAIR_TABLE[(_r, _a, _b)] = True


def valid_pair(rel: str, a_label: str, b_label: str) -> bool:
    return (rel, a_label, b_label) in PAIR_TABLE


def ddl() -> list[str]:
    out = []
    for label, cols in NODE_TABLES.items():
        spec = ", ".join(["fqn STRING PRIMARY KEY"] + [f"`{c}` {t}" for c, t in cols])
        out.append(f"CREATE NODE TABLE {label}({spec})")
    for rel, (pairs, props, extra) in REL_TABLES.items():
        clauses = [f"FROM {a} TO {b}" for a, b in pairs]
        cols = ([("properties", "STRING")] if props else []) + extra
        clauses += [f"`{c}` {t}" for c, t in cols]
        out.append(f"CREATE REL TABLE {rel}({', '.join(clauses)})")
    return out


def rel_columns(rel: str) -> list[str]:
    _, props, extra = REL_TABLES[rel]
    return (["properties"] if props else []) + [c for c, _ in extra]


def node_columns(label: str) -> list[str]:
    return ["fqn"] + [c for c, _ in NODE_TABLES[label]]
