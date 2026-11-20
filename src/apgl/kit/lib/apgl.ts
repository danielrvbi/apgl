// Shared plumbing for the apgl opencode kit. Installed by `uv run apgl init`
// into THIS project's .opencode/lib/ (never a global opencode dir). Lives
// outside .opencode/plugins/ so opencode does not load it as a plugin.
//
// Every tool is a thin shim: it resolves the project root, then runs the
// project's own apgl (the uv-managed .venv entry point, else `uv run`) as
// `apgl tool <name>` with the tool input on stdin. All graph logic, Cypher
// templating and escaping live in Python.

import { existsSync, readFileSync, realpathSync } from "node:fs"
import path from "node:path"
import { spawn } from "node:child_process"

export interface ToolContext {
  agent: string
  sessionID: string
  messageID: string
  id: string
  location?: { directory?: string; project?: { id: string; directory?: string; canonical?: string } }
}

export interface ToolSpec {
  name: string
  description: string
  input: Record<string, unknown>
  /** Input fields holding filesystem paths the tool writes; asserted against
   *  opencode's permission engine (action "edit") before the call. */
  fsPaths?: string[]
  timeoutMs?: number
}

export const NO_PROJECT_ERROR =
  "Error: no apgl project found (no apg/config.json at or above the directory). Run `uv run apgl init` in the project root."

/** Walks up from `directory` (authoritative when given) or the plugin load
 *  location / cwd to the nearest dir holding apg/config.json. Inside a project
 *  worktree (apg/.worktrees/<name>) this resolves to the worktree itself. */
export function findApgRoot(context: ToolContext, directory?: string): string | null {
  const starts = directory
    ? [directory]
    : [context.location?.directory, context.location?.project?.directory, context.location?.project?.canonical, process.cwd()]
  for (const s of starts) {
    if (!s) continue
    let dir = path.resolve(s)
    while (true) {
      if (existsSync(path.join(dir, "apg", "config.json"))) return dir
      const parent = path.dirname(dir)
      if (parent === dir) break
      dir = parent
    }
  }
  return null
}

/** The MAIN checkout a worktree belongs to (`<main>/apg/.worktrees/<p>` → `<main>`). */
export function mainRoot(root: string): string {
  const m = /^(.*)\/apg\/\.worktrees\/[^/]+$/.exec(root)
  return m ? m[1] : root
}

/** The command that runs apgl for `root`: APGL_CMD override (space-split),
 *  the main checkout's .venv entry point, else `uv run --project <main>`. */
export function apglCommand(root: string): string[] {
  const override = process.env.APGL_CMD || process.env.APG3D_CMD
  if (override) return override.split(" ").filter(Boolean)
  const main = mainRoot(root)
  const venv = path.join(main, ".venv", "bin", "apgl")
  if (existsSync(venv)) return [venv]
  return ["uv", "run", "--quiet", "--project", main, "apgl"]
}

export function loadSpecs(libDir: string): ToolSpec[] {
  return JSON.parse(readFileSync(path.join(libDir, "apgl-tools.json"), "utf8")).tools as ToolSpec[]
}

export function canonicalPath(p: string): string {
  let cur = path.resolve(p)
  const tail: string[] = []
  while (true) {
    try {
      const real = realpathSync(cur)
      return tail.length ? path.join(real, ...tail.reverse()) : real
    } catch {
      const parent = path.dirname(cur)
      if (parent === cur) return path.resolve(p)
      tail.push(path.basename(cur))
      cur = parent
    }
  }
}

/** Main-checkout-relative spelling of an absolute path (what permission
 *  patterns like `apg/.worktrees/*\/models/**` match); outside paths stay absolute. */
export function mainAnchoredResource(abs: string, main: string): string {
  const rel = path.relative(main, abs)
  if (rel === "" || rel.startsWith("..") || path.isAbsolute(rel)) return abs
  return rel.split(path.sep).join("/")
}

/** Fail-closed fs scope assert against opencode's permission engine. */
export async function assertFsScope(
  permission: { assert?: (args: unknown) => Promise<void> } | undefined,
  context: ToolContext,
  root: string,
  resources: string[],
): Promise<string | null> {
  if (!permission || typeof permission.assert !== "function")
    return "opencode permission surface unavailable (fail-closed): refusing every path"
  const main = canonicalPath(mainRoot(root))
  const args: Record<string, unknown> = {
    sessionID: context.sessionID,
    source: { type: "tool", messageID: context.messageID, id: context.id },
    action: "edit",
    resources: resources.map((p) => mainAnchoredResource(canonicalPath(p), main)),
  }
  if (context.agent) args.agent = context.agent
  try {
    await permission.assert(args)
    return null
  } catch (err) {
    const e = err as { message?: string; reason?: string }
    return e?.message || e?.reason || String(err)
  }
}

/** Runs `apgl tool <name>` in `root` with `{input, agent, sessionID}` on stdin. */
export function runTool(root: string, name: string, input: unknown, context: ToolContext, timeoutMs = 600_000): Promise<string> {
  const [cmd, ...pre] = apglCommand(root)
  return new Promise((resolve) => {
    const child = spawn(cmd, [...pre, "tool", name], {
      cwd: root,
      env: { ...process.env, APGL_AGENT: context.agent ?? "", APGL_SESSION: context.sessionID ?? "" },
      stdio: ["pipe", "pipe", "pipe"],
    })
    let out = ""
    let err = ""
    const timer = setTimeout(() => child.kill("SIGTERM"), timeoutMs)
    child.stdout.on("data", (d) => (out += d))
    child.stderr.on("data", (d) => (err += d))
    child.on("error", (e) => {
      clearTimeout(timer)
      resolve(`Error: could not run apgl (${[cmd, ...pre].join(" ")}): ${e.message}`)
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code === 0) resolve(out.trim())
      else resolve(`apgl tool ${name} failed (exit ${code}):\n${(err || out).trim()}`)
    })
    child.stdin.end(JSON.stringify({ input, agent: context.agent ?? "", sessionID: context.sessionID ?? "" }))
  })
}
