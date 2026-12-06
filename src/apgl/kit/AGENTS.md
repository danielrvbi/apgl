# apgl in this project

This project carries **apgl**, a project-local program/asset graph (installed with `uv`, never
globally). It graphs the configured **targets** — named folder sets in `apg/config.json` — into one
graph per target: agent definitions, structural text, code (through apg's frontends when
`frontend_dir` is set)<!-- apgl:3d -->, 3D assets (parametric CAD `.cad.json` via build123d, `.step`/`.brep`,
`.blend` via headless Blender, `.3mf` natively)<!-- /apgl:3d --> and the authored spec.

## Working rules for every agent
- **Graph first, then file read.** Use the `apg_*` tools for anything about the code, configs<!-- apgl:3d -->,
  models, prints<!-- /apgl:3d --> or the spec; read files only to confirm a graph result or for artifacts no
  target covers.
- **Never edit graph state directly.** `apg/layers/**` (spec node files) and `apg/.trans/**` (graphs,
  plans, feedback) change only through the apg tools.
<!-- apgl:3d -->
- **3D files change only through their tools:** `.cad.json` → `apg_cad_edit` / `apg_cad_build` /
  `apg_cad_export`; `.blend` → `apg_blend_run` / `apg_blend_new` / `apg_blend_export`; `.3mf` →
  `apg_3mf_edit`. Check printability and solid validity with `apg_mesh_check`; get real filament mass and
  print time from the slicer with `apg_slice` (never estimate them from volume); measure wall thickness,
  pocket depth and feature sizes with `apg_measure` (never eyeball them from a render). A ready-to-print
  Bambu project is made with `apg_3mf_edit` ops `set-printer` (stock presets) and `bambu-layout`, never
  by a project script.
- **Parts from images:** reference images live in `refs/`. `apg_render` draws a model's views to PNG,
  `apg_render_compare` scores its silhouette against a reference (IoU, missing/extra regions), and
  `apg_image_trace` turns a logo or silhouette into extrude features. Scale always comes from a
  dimension the human gives, never from the image.
- **CAD is parametric and native:** the `.cad.json` (parameters, parts, ordered features, exports) is the
  source of truth; B-Rep, STEP, meshes and its exported `.3mf` are derived — regenerate, never hand-edit.
<!-- /apgl:3d -->
- **Flow size:** a small change-set may run the **lite flow**: spec and plan written back to back, spec and
  plan reviews in parallel, one final implementation review. The navigator's prompt defines it.
- **Rescan after committing** (`apg_scan`) so the graph matches the tree.

## Targets
`uv run apgl targets` lists them; `uv run apgl scan --target <name>` (or `--all`) rebuilds a graph at
`apg/.trans/graphs/<name>/db.lbug`. A target's `include` globs are the only folders walked; `exclude`
globs and `.gitignore` prune them; `scanners` pins the frontends (`md`, `json`, …<!-- apgl:3d -->, `cad`, `3mf`,
`blend`<!-- /apgl:3d -->, or apg's `ts`/`py`/`go`/… via `frontend_dir`).
<!-- apgl:3d -->

## 3D identities
Asset FQN = repo path (`models/case.blend`, `models/case.cad.json`); parts are `<asset>::<key>` —
objects by name (`models/case.blend::Lid`, `models/case.cad.json::Lid`), `mesh:<object>`,
`material:<name>`, `build:<i>`, `plate:<n>`, `profile:<name>`, `<object>#<modifier>`, and for CAD
`param:<name>`, `<part>#<feature id>`, `solid:<part>`. Meshes are world space, in mm (Blender:
evaluated, modifiers applied; CAD/STEP: tessellated B-Rep). A `.3mf` exported from a `.blend` or
`.cad.json` links back per package and per object (`DerivedFrom`), so CAD and Blender objects can share
one print project with their identities intact.

## Parametric CAD
`.cad.json` = `params` (values or expressions, with `min`/`max`), `parts` (ordered `features`:
box/cylinder/sphere/cone/extrude with `at`/`rotate`/`mode`, hole, fillet, chamfer, shell, mirror,
union/subtract/intersect with another part, import of a `.step`/`.brep`, and `script` — opaque
build123d code with declared `inputs`), and `exports`. Edits validate the whole model and regenerate
incrementally (unchanged parts come from the B-Rep cache in `apg/.trans/cad/`).

## Blender
Headless only (`--factory-startup`, project-local HOME under `apg/.trans/blender-home`). Scenes made by
apgl are metric millimetres. Scripts address objects by name and are idempotent. The Blender
executable comes from `APGL_BLENDER`, `apg/config.json` `blender`, PATH, or the macOS app bundle.
<!-- /apgl:3d -->

## Commands
`uv run apgl init [--bundle 3d] | uninstall [--purge] | targets | scan | query | node | edge | session | plan | review | project`<!-- apgl:3d --> and the 3d bundle's `cad | blend | 3mf | mesh check`<!-- /apgl:3d -->.
