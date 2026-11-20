# apgl — apg, local

A **project-local** rebuild of [apg](../apg) in Python: the program graph + opencode agent workflow,
installed per project, over **targeted graphs** of whatever the project holds — code (through apg's
own frontends), docs and configs, agent definitions, and first-class **3D assets**: `.blend` (via
headless Blender) and `.3mf` (native), so an opencode agent team can spec, plan, generate, edit and
print-check models next to everything else. (Formerly `apg3d`; `apgl init` migrates apg3d installs.)

What changes compared to apg:

| | apg | apgl |
|---|---|---|
| Install | Homebrew/`install.sh` binary on PATH | `uv add --dev apgl` in the project — nothing on PATH |
| opencode suite | `apg init` writes `~/.config/opencode/{plugins,lib,agents}` and runs `bun install` there | `apgl init` writes only `<project>/.opencode/…`, `apg/`, an `AGENTS.md` block and `.gitignore` lines (manifest-tracked; `apgl uninstall` reverses it) |
| Graph scope | the whole repo, one `apg/.trans/db.lbug` | named **targets** (include/exclude folder globs) → one graph each, `apg/.trans/graphs/<target>/db.lbug` |
| Scanners | compiled per-language frontends | built-in `3mf`, `blend`, `agent`, structural (`md`, `json`, `yaml`, …) — and apg's own compiled frontends re-used unchanged via `frontend_dir` |
| Tools | 38 hand-written TS plugins | one TS shim + a Python tool registry (50 tools), Cypher parameterised (`$param`) |
| Agents | 9 suite agents | the same 9 (adapted) + `print-reviewer`, and `blend-`/`threemf-implementer` templates rendered per project |

## Install into a project

```bash
cd my-print-project            # a git repo
uv init --bare                 # if it has no pyproject.toml yet
uv add --dev apgl --git <this repo>   # or: uv add --dev --editable ../apgl
uv run apgl init              # project-local: apg/, .opencode/, AGENTS.md block, .gitignore
git add -A && git commit -m "apgl"
uv run apgl scan              # builds the default target's graph
opencode                       # the codebase-navigator + apg_* tools are now available here only
```

`uv run apgl uninstall` removes exactly what `init` wrote (locally edited kit files are kept unless
`--force`); `--purge` also removes `apg/` (your authored spec). Nothing is ever written to `$HOME` —
Blender even gets a project-local HOME (`apg/.trans/blender-home`).

Requirements: Python ≥ 3.12, git, [uv](https://docs.astral.sh/uv/), opencode 2.x, Blender (for
`.blend`: `APGL_BLENDER`, `apg/config.json` `blender`, PATH, or the macOS app bundle).

## Targets — targeted graphs

`apg/config.json`:

```json
{
  "version": "0.1.0",
  "default_target": "models",
  "targets": [
    {"name": "models", "include": ["models/**"], "exclude": ["**/archive/**", "**/*.blend1"], "scanners": ["3mf", "blend"]},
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

## The 3D graph

```
Language(3mf|blend) -Contains-> Asset (fqn = repo path; format, units, generator, code_type model|print)
Asset -Contains-> Scene -Contains-> Collection -Contains-> Object -Contains-> Object   (parenting / 3MF components)
Object -HasMesh-> Mesh      (evaluated, world space, mm: vertices, triangles, dims_x/y/z, volume, manifold, watertight)
Object -HasModifier-> Modifier (mod_type, position, params)     Object|Mesh -UsesMaterial-> Material (color)
BuildItem (printable, transform) -Builds-> Object;  BuildItem -OnPlate-> Plate;  Asset|Plate -ConfiguredBy-> PrintProfile
Asset(.3mf) -DerivedFrom-> Asset(.blend)    (exports record apgl:source)
```

Part FQNs: `<asset>::<object name>`, `<asset>::mesh:<object>`, `<asset>::material:<name>`,
`<asset>::build:<i>`, `<asset>::plate:<n>`, `<asset>::profile:<name>`, `<asset>::<object>#<modifier>`.
Authored spec claims parts directly: `solution.component.lid -[implemented-by]-> models/case.blend::Lid`.

## Editing 3D files

```bash
uv run apgl blend new  models/case.blend --code "import bpy; bpy.ops.mesh.primitive_cube_add(size=30)"
uv run apgl blend run  models/case.blend fillet.py          # or --code; saved in place; JSON report with --json
uv run apgl blend export-3mf models/case.blend prints/case.3mf [--objects Case,Lid] [--into existing.3mf]
uv run apgl 3mf inspect|set-metadata|set-profile|transform|set-printable|set-material|add-object|remove-object|rename|merge …
uv run apgl mesh check prints/case.3mf [--bed 256,256,256] [--angle 45] [--json]
```

`mesh check` reports manifold/watertight, degenerate triangles, volume, overhang share, on-bed and
fits-build-volume (from the slicer profile's printable area, a known printer model, or `--bed`).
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
