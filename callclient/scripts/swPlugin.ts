import { createHash } from "node:crypto"
import { readFileSync, readdirSync, statSync } from "node:fs"
import { join, relative, resolve, sep } from "node:path"
import { build, type Plugin } from "vite"

function filesUnder(dir: string): string[] {
  const out: string[] = []
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) out.push(...filesUnder(path))
    else out.push(path)
  }
  return out
}

/**
 * Emits `sw.js` into the same output directory as the app (so `vite build --outDir X` makes the whole app in one go).
 * The worker precaches the app shell only: index.html, everything under assets/ and the files of public/.
 */
export function serviceWorker(): Plugin {
  let root = ""
  let publicDir = ""
  return {
    name: "wristcall-service-worker",
    apply: "build",
    enforce: "post",
    configResolved(config) {
      root = config.root
      publicDir = config.publicDir
    },
    async generateBundle(_options, bundle) {
      const hash = createHash("sha256")
      const shell = new Set<string>(["/", "/index.html"])
      for (const name of Object.keys(bundle).sort()) {
        if (name.startsWith("assets/")) shell.add(`/${name}`)
        hash.update(name)
      }
      const html = bundle["index.html"]
      if (html?.type === "asset") hash.update(html.source)
      if (publicDir !== "") {
        for (const file of filesUnder(publicDir).sort()) {
          shell.add(`/${relative(publicDir, file).split(sep).join("/")}`)
          hash.update(readFileSync(file))
        }
      }
      shell.delete("/sw.js")
      const result = await build({
        configFile: false,
        logLevel: "silent",
        publicDir: false,
        define: { __WC_SHELL__: JSON.stringify([...shell].sort()), __WC_CACHE__: JSON.stringify(`wristcall-shell-${hash.digest("hex").slice(0, 12)}`) },
        build: {
          write: false,
          lib: { entry: resolve(root, "src/sw/sw.ts"), formats: ["iife"], name: "wcsw", fileName: () => "sw.js" },
        },
      })
      const output = (Array.isArray(result) ? result[0] : result) as { output: { type: string; code?: string }[] }
      const code = output.output.find((chunk) => chunk.type === "chunk")?.code
      if (code === undefined) throw new Error("The service worker build produced nothing.")
      this.emitFile({ type: "asset", fileName: "sw.js", source: code })
    },
  }
}
