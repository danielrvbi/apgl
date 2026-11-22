# apgl — apg, local

> **Origin.** apgl is a re-working of the architecture of **[apg](https://github.com/antz29/apg)** by
> John Le Drew — the program graph, its schema, the spec/plan/review workflow and the opencode agent
> suite all come from apg. This project only re-arranges that design (project-local install, targeted
> graphs, a Python port) and adds optional 3D/CAD support on top. All credit for the original
> architecture belongs to apg and its author. See [Attribution](#attribution-and-license).

A **project-local** rebuild of [apg](https://github.com/antz29/apg) in Python: the program graph + opencode agent workflow,
installed per project, over **targeted graphs** of whatever the project holds — code (through apg's
own frontends), docs and configs, agent definitions — and, with the optional **`3d` bundle**,
first-class 3D assets: parametric CAD (`.cad.json`, evaluated with build123d/OpenCascade; STEP/BREP),
`.blend` (via headless Blender) and `.3mf` (native), so an opencode agent team can spec, plan,
generate, edit and print-check models next to everything else. (Formerly `apg3d`; `apgl init` migrates apg3d installs.)

What changes compared to apg:

| | apg | apgl |
|---|---|---|
| Install | Homebrew/`install.sh` binary on PATH | `uv add --dev apgl` in the project — nothing on PATH |
| opencode suite | `apg init` writes `~/.config/opencode/{plugins,lib,agents}` and runs `bun install` there | `apgl init` writes only `<project>/.opencode/…`, `apg/`, an `AGENTS.md` block and `.gitignore` lines (manifest-tracked; `apgl uninstall` reverses it) |
| Graph scope | the whole repo, one `apg/.trans/db.lbug` | named **targets** (include/exclude folder globs) → one graph each, `apg/.trans/graphs/<target>/db.lbug` |
| Scanners | compiled per-language frontends | built-in `agent`, structural (`md`, `json`, `yaml`, …), with the `3d` bundle `cad`, `3mf`, `blend` — and apg's own compiled frontends re-used unchanged via `frontend_dir` |
| Tools | 38 hand-written TS plugins | one TS shim + a Python tool registry (40 core tools, 59 with the `3d` bundle), Cypher parameterised (`$param`) |
| Agents | 9 suite agents | the same 9 (adapted) + `print-reviewer`, `vision-analyst`, `visual-reviewer` (3d), and `cad-`/`blend-`/`threemf-implementer` templates rendered per project |

## Install into a project

```bash
cd my-print-project            # a git repo
uv init --bare                 # if it has no pyproject.toml yet
uv add --dev "apgl @ git+https://github.com/danielrvbi/apgl"   # or: uv add --dev --editable ../apgl
uv run apgl init              # project-local: apg/, .opencode/, AGENTS.md block, .gitignore (core)
git add -A && git commit -m "apgl"
uv run apgl scan              # builds the default target's graph
opencode                       # the codebase-navigator + apg_* tools are now available here only
```

### The `3d` bundle (CAD + Blender + 3MF)

Core installs carry no 3D surface. For model/print projects:

```bash
uv add --dev "apgl[3d] @ git+https://github.com/danielrvbi/apgl"   # build123d (OpenCascade) + trimesh
uv run apgl init --bundle 3d                # sticky: later `apgl init` runs keep it
```

The bundle adds the `cad`/`3mf`/`blend` scanners (and a `models` target pinning them), the
`apg_cad_*`/`apg_blend_*`/`apg_3mf_edit`/`apg_mesh_check`/`apg_slice`, the image tools (`apg_render`,
`apg_render_compare`, `apg_image_trace`) and 3D graph tools, the `print-reviewer`, `vision-analyst`, `visual-reviewer`,
the `cad`/`blend`/`threemf` implementer templates (`apg_agent_scaffold`), the 3D sections of
AGENTS.md and the agent prompts (`<!-- apgl:3d -->` blocks), and the `apgl cad|blend|3mf|mesh`
commands. `apgl init --no-bundle 3d` removes them again (your files and targets stay). A config
written before bundles existed (apgl < 0.3) keeps 3D: `init` records `"bundles": ["3d"]`.

`uv run apgl uninstall` removes exactly what `init` wrote (locally edited kit files are kept unless
`--force`); `--purge` also removes `apg/` (your authored spec). Nothing is ever written to `$HOME` —
Blender even gets a project-local HOME (`apg/.trans/blender-home`).

Requirements: Python ≥ 3.12, git, [uv](https://docs.astral.sh/uv/), opencode 2.x; for the `3d` bundle
the `apgl[3d]` extra (build123d) and Blender for `.blend` (`APGL_BLENDER`, `apg/config.json`
`blender`, PATH, or the macOS app bundle); optionally Bambu Studio for `apg_slice` — real filament grams and
print time from the slicer CLI (`APGL_SLICER`, `apg/config.json` `slicer`, PATH, or the macOS app bundle; profiles
from the app's `profiles/BBL` tree or `slicer_profiles`).

## Targets — targeted graphs

`apg/config.json`:

```json
{
  "version": "0.3.0",
  "bundles": ["3d"],
  "default_target": "models",
  "targets": [
    {"name": "models", "include": ["models/**"], "exclude": ["**/archive/**", "**/*.blend1"], "scanners": ["3mf", "blend", "cad"]},
    {"name": "prints", "include": ["prints"], "scanners": ["3mf"]},
    {"name": "docs",   "include": ["docs/**"]},
    {"name": "code",   "include": ["src/**", "package.json"], "scanners": ["ts"]}
  ],
  "frontend_dir": "/path/to/apg/frontends",
  "blender": "/Applications/Blender.app/Contents/MacOS/Blender",
  "types": [{"name": "test", "globs": ["tests/**"]}]
}
```

- Only a target's include roots are walked; exclude globs and `.gitignore` prune them.
- `scanners` pins the frontends; empty = auto-detect from the files in the target.
- Agent definitions (`.opencode/agents/*.md`) join every target (plan tasks are assigned to them).
- `uv run apgl targets`, `apgl scan --target prints`, `apgl scan --all`, `apgl query -t prints "MATCH …"`.
- Rescans are incremental: unchanged targets short-circuit on a content key; unchanged `.blend`/`.3mf`
  files replay cached facts from `<git-common-dir>/apgl/facts` (shared across worktrees).

## The 3D graph (`3d` bundle)

```
Language(3mf|blend) -Contains-> Asset (fqn = repo path; format, units, generator, code_type model|print)
Asset -Contains-> Scene -Contains-> Collection -Contains-> Object -Contains-> Object   (parenting / 3MF components)
Object -HasMesh-> Mesh      (evaluated, world space, mm: vertices, triangles, dims_x/y/z, volume, manifold, watertight)
Object -HasModifier-> Modifier (mod_type, position, params)     Object|Mesh -UsesMaterial-> Material (color)
BuildItem (printable, transform) -Builds-> Object;  BuildItem -OnPlate-> Plate;  Asset|Plate -ConfiguredBy-> PrintProfile
Asset(.3mf|.step) -DerivedFrom-> Asset(.blend|.cad.json)    Object(3mf) -DerivedFrom-> Object(blend|cad)
                                            (exports record apgl:source per package and per object)
Asset(.cad.json) -Contains-> Parameter(value, expr, min, max) | Feature | Solid
Object(obj_type cad_part) -HasFeature-> Feature(op, position, mode)   Feature|Parameter -UsesParameter-> Parameter
Feature -DependsOn-> Object (boolean/script input part) | Asset (imported STEP/BREP)
Object -HasSolid-> Solid(solids, faces, edges, volume, area, valid, closed)   Object -HasMesh-> Mesh (tessellated)
Asset(.step|.brep) -Contains-> Object -HasSolid-> Solid                       (one per solid)
```

Part FQNs: `<asset>::<object name>`, `<asset>::mesh:<object>`, `<asset>::material:<name>`,
`<asset>::build:<i>`, `<asset>::plate:<n>`, `<asset>::profile:<name>`, `<asset>::<object>#<modifier>`,
and for CAD `<asset>::param:<name>`, `<asset>::<part>#<feature id>`, `<asset>::solid:<part>`.
CAD parts are ordinary `Object`s, so spec claims, plan targets and 3MF provenance treat CAD and Blender
objects alike — both can live in one print project with their identities intact.
Authored spec claims parts directly: `solution.component.lid -[implemented-by]-> models/case.blend::Lid`.

## Parametric CAD (`.cad.json`)

The `.cad.json` is the native, editable CAD source; B-Rep, STEP, meshes and its 3MF exports are
derived and regenerated, never hand-edited.

```json
{"format": "apgl-cad", "version": 1, "units": "mm",
 "params": {"width": {"value": 40, "min": 20}, "wall": 2, "inner": {"expr": "width - 2*wall"}, "h": 20},
 "parts": {
   "Case": {"material": {"name": "PETG", "color": "#2266FF"}, "expect": {"max_dims": [256, 256, 256]},
            "features": [
              {"id": "body",   "op": "box", "size": ["width", "width", "h"]},
              {"id": "cavity", "op": "box", "size": ["inner", "inner", "h"], "at": [0, 0, "wall"], "mode": "subtract"},
              {"id": "round",  "op": "fillet", "radius": 1, "select": "edges|Z"}]},
   "Clip": {"features": [{"id": "gen", "op": "script", "code": "result = Box(10, 5, P['wall'])",
                          "inputs": {"params": ["wall"]}}]}},
 "exports": [{"path": "prints/case.3mf", "parts": ["Case"], "into": "prints/bambu-template.3mf"},
             {"path": "prints/case.step", "parts": ["Case"]}]}
```

- **Ops:** `box`, `cylinder`, `sphere`, `cone`, `extrude` (`rect`/`circle`/`polygon` profile) — centred
  in x/y on z=0, then `at`/`rotate`, `mode` add|subtract|intersect; `hole`, `fillet`, `chamfer`
  (`select` all, `edges|X|Y|Z`, `>Z`, `<Z`, …), `shell`, `mirror`; `union`/`subtract`/`intersect` with
  another `part`; `import` a `.step`/`.brep`; `script` — opaque build123d code that sees only its
  declared `inputs` (`P`, `PARTS`, `FILES`, `current`) and sets `result`. Any string where a number
  goes is an expression over parameters.
- **Dependencies are explicit:** parameter → parameter (expressions), feature → parameter / part /
  file; scripts count only through their declared inputs. `apgl cad impact <file> <param>` gives the
  transitive features, parts and exports a change touches.
- **Incremental regeneration:** each part's cache key hashes its resolved features, upstream part keys
  and imported file digests; built B-Rep is cached in `apg/.trans/cad/`. An edit rebuilds only parts
  whose inputs changed and rewrites only exports holding them.
- **3MF for Bambu Studio:** exports go through the same writer as Blender exports; `into` updates a
  slicer project in place (plates, settings, thumbnails and other objects kept, same-named objects
  replaced). Parts are laid out side by side on the plate centre (from the project's printer/bed, else
  256 mm).

```bash
uv run apgl cad new models/case.cad.json --param width=40 --param wall=2
uv run apgl cad add-part models/case.cad.json Case --material PETG --color '#2266FF'
uv run apgl cad add-feature models/case.cad.json Case '{"op": "box", "size": ["width", "width", 20]}'
uv run apgl cad add-export models/case.cad.json prints/case.3mf --parts Case --into prints/template.3mf
uv run apgl cad set-param models/case.cad.json wall=3     # validates, regenerates what wall touches
uv run apgl cad build|inspect|impact|export models/case.cad.json …
uv run apgl mesh check models/case.cad.json                 # B-Rep valid/closed/solids/bounds + mesh checks
```

## Editing 3D files

```bash
uv run apgl blend new  models/case.blend --code "import bpy; bpy.ops.mesh.primitive_cube_add(size=30)"
uv run apgl blend run  models/case.blend fillet.py          # or --code; saved in place; JSON report with --json
uv run apgl blend export-3mf models/case.blend prints/case.3mf [--objects Case,Lid] [--into existing.3mf]
uv run apgl 3mf inspect|set-metadata|set-profile|transform|set-printable|set-material|add-object|remove-object|rename|merge …
uv run apgl mesh check prints/case.3mf [--bed 256,256,256] [--angle 45] [--json]
```

`mesh check` reports manifold/watertight, degenerate triangles, volume, overhang share, on-bed and
fits-build-volume (from the slicer profile's printable area, a known printer model, or `--bed`); for
`.cad.json`/`.step`/`.brep` also B-Rep validity, closed shells, solid count, parameter bounds and a
part's declared `expect` (`solids`, `max_dims`, `min_dims`).
3MF edits keep every untouched zip entry byte-for-byte (thumbnails, Bambu/Prusa settings, extensions).

## Spec, plans, reviews, projects (apg's workflow, unchanged in shape)

- `apgl project start <name>` → branch + `apg/.worktrees/<name>` with main's graphs; main changes only via
  `apgl project merge <name>` (plan verify + merge-strength lint → merge → rebuild → cleanup).
- `apgl session start|save|end|abort` around `apgl node|edge add|update|rm …` (durable node files in
  `apg/layers/<layer>/<type>/<name>.json`, both edge halves, validated by apg's edge matrix and rules;
  `save` = one commit `apg: graph mutation (…)`).
- `apgl plan add|update|rm <project> [phase|task|planned] …`, `done|undone` (refused until the branch is
  rescanned after the task's commit), `complete`, `render`, `verify`; planned nodes may be 3D assets/objects.
- `apgl review add|action|resolve|reject|list` — the open → actioned → resolved/rejected lifecycle.
- `apgl spec lint [--tier …]` — model rules, cardinalities, R3/R4, body budget, wording advisories.

## opencode kit

`.opencode/plugins/apgl.ts` registers every tool listed in `.opencode/lib/apgl-tools.json`
(generated from the Python registry — `uv run apgl tools`); each call runs the project's own
`.venv/bin/apgl tool <name>` (or `uv run`) with the input on stdin. Tools that write files declare
their path fields, and the shim asserts them against opencode's permission engine (`edit`) first, so
an agent's worktree-rooted grants decide what it may touch (verified live: an implementer's write in
`apg/.worktrees/<p>/models/` is allowed, the same write in `models/` is refused).

Agents (`.opencode/agents/`): `codebase-navigator` (primary), `spec-writer`, `spec-review`,
`plan-writer`, `plan-review`, `implementation-phase-reviewer`, `print-reviewer`, `agent-builder`,
`migration-agent`, `researcher`. The agent-builder renders `blend-implementer` /
`threemf-implementer` with `apg_agent_scaffold` (deny-by-default, worktree-rooted grants over the
target roots). Permissions are generated from one table in `src/apgl/agents.py`.

## JSON configs (structural `json` stream)

`.json` / `.jsonc` files in a target that scans `json` become a depth-limited tree (exact lines, JSONC
comments and trailing commas accepted). Objects are nodes; scalars are leaves carrying their `value`;
lists of scalars, of lists, or mixed lists are **one leaf** carrying `items`; lists of objects expand
one node per element, named by the first `id`/`name`/`key` field (`filaments[name=PETG]`) else by
index (`moves[0]`). Every node's `properties` holds its RFC 6901 `pointer` and `type`;
`truncated: true` marks where a limit stopped the graph.

```json
{"key": [1, 2, 3]}   →   json.cfg/a.json.key   {pointer:"/key", type:"array", length:3, items:[1,2,3]}
```

Knobs (global `structural.json`, overridable per target with a `json` block):

```json
"structural": {"json": {"max_depth": 3, "arrays": "auto|leaf|index", "max_array_items": 50,
                        "array_key": ["id", "name", "key"], "values": "scalars|none",
                        "max_value_chars": 200, "max_nodes": 5000,
                        "shallow": ["package-lock.json", "*.lock.json", "composer.lock"]}}
```

`apg_json {path, prefix?}` lists a file's nodes with pointers, lines and values.

## Re-using apg's code frontends

Set `frontend_dir` (or `APGL_FRONTEND_DIR`) to a directory holding apg's built artifacts
(`gofrontend`, `rustfrontend`, `cppfrontend`, `pyfrontend`, `cobolfrontend`, `csharpfrontend`,
`java-classes/`, `tsfrontend/scanner.mjs`) and name the language in a target's `scanners`. They are
spawned with apg's exact argv/JSONL contract (`--targets`, `--id-prefix`, `--cache-dir/--cache-key`),
and the ingestor renders apg-identical FQNs (verified with apg's `tsfrontend` on apg's `testdata/ts`).

## Development

```bash
uv sync
uv run pytest -q                                  # 53 tests: unit, int, e2e (real ladybug, git, Blender)
APGL_TEST_FRONTEND_DIR=/path/to/frontends uv run pytest tests/test_frontends.py   # + apg tsfrontend re-use
```

Blender tests skip when no Blender is found.

## Parity notes (honest)

Ported with apg's semantics: the record contract, FQN rendering (overloads, Go `init`, struct >
function > module shadowing), the graph schema, layers/validation/cardinalities/lint, sessions,
projects/merge gate, plans (planned nodes, operation edges, staleness-gated done, verify coverage over
the merge-base delta), reviews, the version gate, the agent workflow. Deliberate differences:

- **Sessions** are a journal + flock instead of a socket server; mutations are re-projected into every
  built target graph immediately, so reads see them without the socket.
- **Incremental scans** reuse per-file facts (3D) and frontends' native caches (code) but re-ingest the
  whole target graph (no splice/impact-set partial DB update) — target graphs are small by design.
- **Structural scanner** is a compact port: sections for Markdown headings, top-level YAML/TOML
  keys, INI tables, shell functions, Make targets, Dockerfile stages, XML children; JSON gets the full
  depth-limited tree described above.
- **Code frontends are not bundled**; they are re-used from an apg build. Only `tsfrontend` was
  exercised here (no cargo/go toolchain on the build machine); the others share the same contract.
- **3MF**: core + production + materials (base/color groups) + Bambu/Prusa configs are parsed; other
  extensions (slices, beam lattice, volumetric) are preserved but not modelled.
- **Blender → 3MF export** goes through an evaluated-mesh dump + the native 3MF writer (no add-on);
  each object takes its first material slot's colour.
- No `release-agent` ships (repo-specific; the agent-builder writes one on request).

## Attribution and license

apgl is derived from [apg](https://github.com/antz29/apg) © 2026 John Le Drew, MIT License. The
architecture — the unified graph schema, the frontend contract, ingestion and FQN rules, the authored
layers, sessions, plans, reviews, projects and the opencode agent suite — is apg's; apgl re-works it as a
project-local Python package and adds the targeted graphs, the structural/JSON scanners and the optional
`3d` bundle (CAD, Blender, 3MF). apg's compiled frontends are re-used unchanged when `frontend_dir` is set.

apgl is released under the MIT License, retaining apg's original copyright notice; see [LICENSE](LICENSE) and [NOTICE](NOTICE).
It is an independent re-work, not an official part of or endorsed by the apg project.
