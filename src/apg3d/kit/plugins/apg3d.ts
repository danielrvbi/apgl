// apg3d opencode plugin — registers every apg3d tool for THIS project.
// Generated tool list: ../lib/apg3d-tools.json (written by `uv run apg3d init`).
import path from "node:path"
import { fileURLToPath } from "node:url"
import { Plugin } from "@opencode/plugin"
import { assertFsScope, findApgRoot, loadSpecs, NO_PROJECT_ERROR, runTool, type ToolContext } from "../lib/apg3d.ts"

const LIB = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "lib")

export default Plugin.define({
  id: "apg3d",
  async setup(ctx) {
    const specs = loadSpecs(LIB)
    await ctx.tool.transform((editor) => {
      for (const spec of specs) {
        editor.add({
          name: spec.name,
          options: { codemode: false },
          description: spec.description,
          input: spec.input,
          async execute(input: Record<string, unknown>, context) {
            const merged: ToolContext = {
              agent: context.agent,
              sessionID: context.sessionID,
              messageID: context.messageID,
              id: context.id,
              location: ctx.location,
            }
            const root = findApgRoot(merged, input.directory as string | undefined)
            if (!root) return { content: NO_PROJECT_ERROR }
            if (spec.fsPaths?.length) {
              const resources = spec.fsPaths
                .flatMap((f) => (Array.isArray(input[f]) ? (input[f] as string[]) : input[f] ? [input[f] as string] : []))
                .map((p) => path.resolve(root, p))
              if (resources.length) {
                const refusal = await assertFsScope(ctx.permission, merged, root, resources)
                if (refusal) return { content: `Error: ${spec.name} refused by permissions: ${refusal}` }
              }
            }
            return { content: await runTool(root, spec.name, input, merged, spec.timeoutMs) }
          },
        })
      }
    })
  },
})
