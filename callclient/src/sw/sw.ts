// Service worker: keeps the app shell for offline starts. Built on its own, as a classic script, by scripts/swPlugin.ts.
// It never answers /v1/* (the server's API): those requests go straight to the network.
import { classify } from "./rules"

declare const self: ServiceWorkerGlobalScope
// Replaced at build time by scripts/swPlugin.ts: the shell's files and the cache name of this build.
declare const __WC_SHELL__: string[] | undefined
declare const __WC_CACHE__: string | undefined

const PREFIX = "wristcall-shell-"
const CACHE = typeof __WC_CACHE__ === "string" ? __WC_CACHE__ : `${PREFIX}dev`
const SHELL = typeof __WC_SHELL__ !== "undefined" ? __WC_SHELL__ : []
const PRECACHED = new Set(SHELL)

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  )
})

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((name) => name.startsWith(PREFIX) && name !== CACHE).map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  )
})

async function respond(request: Request, kind: "navigate" | "shell"): Promise<Response> {
  const cache = await caches.open(CACHE)
  if (kind === "navigate") {
    // Network first, and a navigation is never stored (its URL may carry a pairing code).
    try {
      return await fetch(request)
    } catch (error) {
      const shell = await cache.match("/index.html")
      if (shell) return shell
      throw error
    }
  }
  return (await cache.match(request)) ?? fetch(request)
}

self.addEventListener("fetch", (event) => {
  const kind = classify(event.request, self.location.origin, PRECACHED)
  if (kind !== "ignore") event.respondWith(respond(event.request, kind))
})
