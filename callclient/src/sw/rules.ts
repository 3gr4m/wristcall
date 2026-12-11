/** What the service worker may answer. Pure, so it can be tested without a worker. */

/** True for any path of the server's API: the worker must leave it alone (never cached, never intercepted). */
export function isApiPath(pathname: string): boolean {
  return pathname === "/v1" || pathname.startsWith("/v1/")
}

export type FetchKind = "navigate" | "shell" | "ignore"

/**
 * How the worker treats a request: a navigation (network first, the cached shell when offline), a precached shell file
 * (cache first), or nothing at all (the browser handles it as if there were no worker). Only same-origin GETs outside
 * `/v1/*` are ever handled.
 */
export function classify(request: { url: string; method: string; mode: string }, origin: string, precached: ReadonlySet<string>): FetchKind {
  if (request.method !== "GET") return "ignore"
  const url = new URL(request.url)
  if (url.origin !== origin || isApiPath(url.pathname)) return "ignore"
  if (request.mode === "navigate") return "navigate"
  return precached.has(url.pathname) ? "shell" : "ignore"
}
