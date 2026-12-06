"""The opencode agent kit: one table of roles -> rendered `.opencode/agents/<name>.md`.

Every agent is deny-by-default (opencode 2.x ordered `{action, resource, effect}`
rules, last match wins), carries the read guard over the graph-state paths, and
is granted exactly the apgl tools its role needs. Bodies live in
`kit/agents/<name>.md`; the frontmatter is generated here so permissions and the
tool registry can never drift apart. Implementer templates (blend/threemf) are
rendered per project from its configured targets by `apg_agent_scaffold`.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

CODE_READ = ["apg_query", "apg_find_symbol", "apg_modules", "apg_module_files", "apg_module_structs", "apg_file_units",
             "apg_file_path", "apg_methods", "apg_struct", "apg_callers", "apg_callees", "apg_uses", "apg_unresolved",
             "apg_hunk", "apg_json"]
THREED_READ = ["apg_targets", "apg_assets", "apg_asset", "apg_objects", "apg_object", "apg_print_profile", "apg_cad_params"]
READ = CODE_READ + THREED_READ
PLAN_READ = ["apg_plan", "apg_plan_phases", "apg_plan_tasks"]
REVIEWER = ["apg_review", "apg_review_add", "apg_review_resolve", "apg_review_reject"]
GUARDED = ["apg/.trans/**", "apg/layers/**", "apg/.worktrees/*/apg/.trans/**", "apg/.worktrees/*/apg/layers/**"]
SH_BASE = ["ls *", "pwd", "cd *"]
SH_GIT_READ = ["git status *", "git diff *", "git log *", "git show *", "git branch --show-current"]
SUITE = ["codebase-navigator", "spec-writer", "spec-review", "plan-writer", "plan-review",
         "implementation-phase-reviewer", "print-reviewer", "vision-analyst", "visual-reviewer", "agent-builder",
         "migration-agent", "researcher"]
# suite agents (and subagent grants) that only exist with an optional bundle
AGENT_BUNDLE = {"print-reviewer": "3d", "vision-analyst": "3d", "visual-reviewer": "3d"}
BUILTIN_TOOLS = {"question", "todowrite", "webfetch", "websearch"}

ROLES: dict[str, dict] = {
    "codebase-navigator": dict(
        mode="primary",
        description="Navigate a project's code<!-- apgl:3d --> + 3D-asset<!-- /apgl:3d --> graph (apgl) and orchestrate the staged spec → plan → implement → "
                    "review → merge flow. Use for questions about code structure, docs and configs<!-- apgl:3d -->, models, assets, "
                    "print readiness<!-- /apgl:3d -->; to scan "
                    "targets; to start/merge a project; to turn an idea into a spec, a spec into a plan, and a plan into edits.",
        tools=READ + PLAN_READ + ["apg_project", "apg_session", "apg_node", "apg_edge", "apg_plan_render",
                                  "apg_plan_verify", "apg_review", "apg_review_action", "apg_spec_lint", "apg_mesh_check", "apg_slice",
                                  "apg_measure", "apg_render", "apg_render_compare",
                                  "question"],
        ask=["apg_scan"],
        subagents=["agent-builder", "spec-writer", "plan-writer", "spec-review", "plan-review", "implementer",
                   "*-implementer", "implementation-phase-reviewer", "print-reviewer", "vision-analyst",
                   "visual-reviewer", "release-agent",
                   "migration-agent", "researcher"],
        edit=["apg/.scratch/*.md", "apg/.worktrees/*/apg/.scratch/*.md"],
        shell=["ls *", "wc *", "file *", "stat *", "diff *", "which *", "git status *", "git diff *", "git log *",
               "git branch --show-current", "git worktree list *", "git rebase *"],
    ),
    "spec-writer": dict(description="Authors the graph-native spec (requirements/domain/solution nodes, spine edges, "
                                    "implemented-by claims on code<!-- apgl:3d --> and 3D assets<!-- /apgl:3d -->) through apg_node/apg_edge in a session.",
                        tools=READ + ["apg_node", "apg_edge", "apg_session", "apg_review", "apg_spec_lint"], shell=SH_BASE),
    "spec-review": dict(description="Reviews the durable spec against R1–R5, the spine and the scanned code/assets; "
                                    "attaches, resolves or rejects Feedback.",
                        tools=READ + PLAN_READ + REVIEWER + ["apg_spec_lint"], shell=SH_BASE),
    "plan-writer": dict(description="Turns the reviewed spec into a phased plan: phases, satisfies/gates, planned "
                                    "implementation nodes (code<!-- apgl:3d -->, assets, objects, parameters<!-- /apgl:3d -->) and tasks with one assigned agent and "
                                    "operation edges, through apg_plan_add.",
                        tools=READ + PLAN_READ + ["apg_plan_add", "apg_review", "apg_spec_lint"], shell=SH_BASE),
    "plan-review": dict(description="Reviews the plan skeleton, each phase and the whole plan for coverage, gating, "
                                    "assignment and operation-edge validity; attaches, resolves or rejects Feedback.",
                        tools=READ + PLAN_READ + REVIEWER + ["apg_plan_verify", "apg_spec_lint"], shell=SH_BASE),
    "implementation-phase-reviewer": dict(
        description="Reviews an implemented phase (code<!-- apgl:3d --> and 3D assets<!-- /apgl:3d -->) against its plan and spec like the senior who gets "
                    "paged; completes the phase milestone or attaches Feedback; runs the final divergence review.",
        tools=READ + PLAN_READ + REVIEWER + ["apg_spec_lint", "apg_plan_complete", "apg_mesh_check", "apg_slice", "apg_measure",
                                             "todowrite"],
        shell=SH_BASE + ["wc *", "diff *", "stat *"] + SH_GIT_READ),
    "print-reviewer": dict(
        description="Reviews 3D assets for printability (manifold/watertight, wall and overhang risk, bed fit, slicer "
                    "profile vs requirements) using apg_mesh_check and the asset graph; attaches Feedback.",
        tools=READ + PLAN_READ + REVIEWER + ["apg_mesh_check", "apg_slice", "apg_measure", "apg_render"], shell=SH_BASE + SH_GIT_READ),
    "vision-analyst": dict(
        description="Reads reference images (photo, sketch, drawing, logo) of a part to be printed and writes one analysis under "
                    "apg/.scratch/: object class, views, features with ids, proportions, dimensions scaled from the human's "
                    "anchor dimension with confidence, hidden-feature assumptions, route and a parameter table. Needs an "
                    "image-capable model.",
        tools=READ + ["apg_render", "apg_image_trace"], edit=["apg/.scratch/*.md", "apg/.worktrees/*/apg/.scratch/*.md"],
        shell=SH_BASE),
    "visual-reviewer": dict(
        description="The visual gate: renders a phase's models and compares them with the spec's reference images "
                    "(apg_render, apg_render_compare: IoU, aspect, missing/extra regions); attaches blocking Feedback naming "
                    "the parameter or feature to change. Needs an image-capable model.",
        tools=READ + PLAN_READ + REVIEWER + ["apg_render", "apg_render_compare"], shell=SH_BASE + SH_GIT_READ),
    "agent-builder": dict(
        description="Scaffolds the repo's code-writer agents into .opencode/agents<!-- apgl:3d --> (incl. the 3D cad/blend/threemf "
                    "implementers via apg_agent_scaffold)<!-- /apgl:3d -->, the opencode.json agent→model map and AGENTS.md hygiene; "
                    "commits on main.",
        tools=["apg_query", "apg_find_symbol", "apg_modules", "apg_module_files", "apg_module_structs", "apg_file_units",
               "apg_file_path", "apg_targets", "apg_assets", "apg_session", "apg_agent_scaffold", "question", "todowrite"],
        edit=[".opencode/agents/**", "opencode.json", "AGENTS.md"],
        shell=SH_BASE + ["git status *", "git log *", "git branch --show-current", "git remote -v", "git ls-files *",
                         "git add *", "git commit *"]),
    "migration-agent": dict(
        description="Rewrites apg/layers/** for a version migration following apg/migration-guide.md, then validates "
                    "with apg_spec_lint and apg_scan.",
        tools=READ + ["apg_spec_lint", "apg_scan"], edit=["apg/layers/**"], read_layers=True,
        shell=SH_BASE + ["git status *", "git diff *", "git add *", "git commit *"]),
    "researcher": dict(
        description="Answers one research question (a library or API fact<!-- apgl:3d -->; a slicer, printer, material, Blender or "
                    "build123d fact<!-- /apgl:3d -->) through "
                    "the read-only graph tools, files and the web; writes one markdown result under apg/.scratch/.",
        tools=READ + ["webfetch", "websearch"], edit=["apg/.scratch/*.md", "apg/.worktrees/*/apg/.scratch/*.md"],
        shell=[]),
}


def _rule(action: str, resource: str, effect: str) -> list[str]:
    return [f'  - action: {json.dumps(action)}', f'    resource: {json.dumps(resource)}', f'    effect: {effect}']


def permissions(role: dict) -> list[list[str]]:
    rules = [("*", "*", "deny")]
    if role.get("subagents"):
        rules.append(("subagent", "*", "deny"))
        rules += [("subagent", s, "allow") for s in role["subagents"]]
    for t in role.get("tools", []):
        rules.append((t, "*", "allow"))
    for t in role.get("ask", []):
        rules.append((t, "*", "ask"))
    for act in ("read", "glob", "grep"):
        rules.append((act, "*", "allow"))
        for g in GUARDED:
            if role.get("read_layers") and "layers" in g:
                continue
            rules.append((act, g, "deny"))
    rules += [("external_directory", "*", "deny"), ("external_directory", "/tmp/**", "allow")]
    rules.append(("edit", "*", "deny"))
    rules += [("edit", g, "allow") for g in role.get("edit", [])]
    for g in role.get("edit_deny", []):
        rules.append(("edit", g, "deny"))
    rules.append(("shell", "*", "deny"))
    rules += [("shell", c, "allow") for c in role.get("shell", [])]
    for t, globs in role.get("fs", {}).items():
        rules.append((t, "*", "deny"))
        rules += [(t, g, "allow") for g in globs]
    return rules


def frontmatter(name: str, role: dict) -> str:
    lines = ["---", f"description: {json.dumps(role['description'])}", f"mode: {role.get('mode', 'subagent')}"]
    if role.get("mode", "subagent") == "subagent":
        lines.append("hidden: true")
    lines.append("permissions:")
    for a, r, e in permissions(role):
        lines += _rule(a, r, e)
    lines.append("---")
    return "\n".join(lines) + "\n"


_BUNDLE_BLOCK = re.compile(r"<!-- apgl:([a-z0-9]+) -->\n?(.*?)<!-- /apgl:\1 -->\n?", re.S)


def bundle_text(text: str, bundles=None) -> str:
    """Keeps `<!-- apgl:<b> -->…<!-- /apgl:<b> -->` sections whose bundle is enabled
    (markers removed) and drops the others. `None` = every bundle."""
    return _BUNDLE_BLOCK.sub(lambda m: m.group(2) if bundles is None or m.group(1) in bundles else "", text)


def for_bundles(role: dict, bundles=None) -> dict:
    """The role with the tools and subagents of disabled bundles removed."""
    if bundles is None:
        return dict(role, description=bundle_text(role["description"], None))
    from .tools import load_all
    reg = load_all()

    def on(tool: str) -> bool:
        td = reg.get(tool)
        return tool in BUILTIN_TOOLS or td is None or td.bundle is None or td.bundle in bundles

    r = dict(role)
    r["description"] = bundle_text(role["description"], bundles)
    r["tools"] = [x for x in role.get("tools", []) if on(x)]
    r["ask"] = [x for x in role.get("ask", []) if on(x)]
    if role.get("subagents"):
        r["subagents"] = [s for s in role["subagents"] if AGENT_BUNDLE.get(s) in (None, *bundles)]
    return r


def body(name: str, bundles=None) -> str:
    return bundle_text((resources.files("apgl") / "kit" / "agents" / f"{name}.md").read_text(), bundles)


def render(name: str, bundles=None) -> str:
    return frontmatter(name, for_bundles(ROLES[name], bundles)) + "\n" + body(name, bundles)


def suite(bundles=None) -> dict[str, str]:
    names = [n for n in SUITE if bundles is None or AGENT_BUNDLE.get(n) in (None, *bundles)]
    return {f".opencode/agents/{n}.md": render(n, bundles) for n in names}


# ------------------------------------------------------------- 3D implementers

IMPL_COMMON = READ + PLAN_READ + ["apg_plan_done", "apg_plan_undone", "apg_review", "apg_mesh_check", "apg_slice",
                                   "apg_measure", "apg_render", "apg_render_compare"]
IMPL_SHELL = SH_BASE + ["git status *", "git diff *", "git log *", "git add *", "git commit *"]


def implementer_role(kind: str, roots: list[str]) -> dict:
    roots = [r.strip("/") for r in roots if r.strip("/")] or ["models"]
    if kind == "cad":
        exts = ["*.cad.json", "*.step", "*.stp", "*.brep", "*.3mf"]
        tools = IMPL_COMMON + ["apg_cad_edit", "apg_cad_build", "apg_cad_export", "apg_cad_params", "apg_image_trace"]
        deny_exts = ["*.blend"]
        desc = (f"Implements plan tasks on parametric CAD (.cad.json) under {', '.join(roots)} through build123d "
                "(apg_cad_edit/build/export: parameters, features, exports to STEP/3MF); commits once per task; "
                "marks each task done after its commit.")
    elif kind == "blend":
        exts = ["*.blend", "*.3mf", "*.py"]
        tools = IMPL_COMMON + ["apg_blend_run", "apg_blend_new", "apg_blend_export"]
        deny_exts = []
        desc = (f"Implements plan tasks on .blend models under {', '.join(roots)} through headless Blender "
                "(apg_blend_run/new/export); commits once per task; marks each task done after its commit.")
    else:
        exts = ["*.3mf", "*.stl"]
        tools = IMPL_COMMON + ["apg_3mf_edit"]
        deny_exts = ["*.blend"]
        desc = (f"Implements plan tasks on .3mf print projects under {', '.join(roots)} (objects, transforms, materials, "
                "plates, slicer profiles) through apg_3mf_edit; commits once per task; marks each task done after its commit.")
    edit = [f"apg/.worktrees/*/{r}/{e}" for r in roots for e in exts]
    edit_deny = [f"{r}/**" for r in roots] + [f"apg/.worktrees/*/{r}/{e}" for r in roots for e in deny_exts]
    fs = {t: [f"apg/.worktrees/*/{r}/{e}" for r in roots for e in exts] for t in ("apg_rm", "apg_mv", "apg_cp")}
    return dict(description=desc, tools=tools, edit=edit, edit_deny=edit_deny, fs=fs, shell=IMPL_SHELL)


def render_implementer(kind: str, roots: list[str], name: str | None = None) -> tuple[str, str]:
    name = name or f"{kind if kind in ('blend', 'cad') else 'threemf'}-implementer"
    role = implementer_role(kind, roots)
    b = (resources.files("apgl") / "kit" / "templates" / f"{kind}-implementer.md").read_text()
    b = b.replace("{{ROOTS}}", ", ".join(f"`{r}/`" for r in roots)).replace("{{NAME}}", name)
    return f".opencode/agents/{name}.md", frontmatter(name, role) + "\n" + b
