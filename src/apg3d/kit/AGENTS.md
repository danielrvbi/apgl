# apg3d in this project

This project carries **apg3d**, a project-local program/asset graph (installed with `uv`, never
globally). It graphs the configured **targets** — named folder sets in `apg/config.json` — into one
graph per target: 3D assets (`.blend` via headless Blender, `.3mf` natively), agent definitions,
structural text, code (through apg's frontends when `frontend_dir` is set), and the authored spec.

## Working rules for every agent
- **Graph first, then file read.** Use the `apg_*` tools for anything about models, prints, code or
  the spec; read files only to confirm a graph result or for artifacts no target covers.
- **Never edit graph state directly.** `apg/layers/**` (spec node files) and `apg/.trans/**` (graphs,
  plans, feedback) change only through the apg tools.
- **3D files change only through their tools:** `.blend` → `apg_blend_run` / `apg_blend_new` /
  `apg_blend_export`; `.3mf` → `apg_3mf_edit`. Check printability with `apg_mesh_check`.
- **Rescan after committing** (`apg_scan`) so the graph matches the tree.

## Targets
`uv run apg3d targets` lists them; `uv run apg3d scan --target <name>` (or `--all`) rebuilds a graph at
`apg/.trans/graphs/<name>/db.lbug`. A target's `include` globs are the only folders walked; `exclude`
globs and `.gitignore` prune them; `scanners` pins the frontends (`3mf`, `blend`, `md`, `json`, …,
or apg's `ts`/`py`/`go`/… via `frontend_dir`).

## 3D identities
Asset FQN = repo path (`models/case.blend`); parts are `<asset>::<key>` — objects by name
(`models/case.blend::Lid`), `mesh:<object>`, `material:<name>`, `build:<i>`, `plate:<n>`,
`profile:<name>`, `<object>#<modifier>`. Meshes are evaluated (modifiers applied), world space, in mm.

## Blender
Headless only (`--factory-startup`, project-local HOME under `apg/.trans/blender-home`). Scenes made by
apg3d are metric millimetres. Scripts address objects by name and are idempotent. The Blender
executable comes from `APG3D_BLENDER`, `apg/config.json` `blender`, PATH, or the macOS app bundle.

## Commands
`uv run apg3d init | uninstall [--purge] | targets | scan | query | node | edge | session | plan | review | project | blend | 3mf | mesh check`.
