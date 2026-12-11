/**
 * A pairing link carries its code in the URL fragment (`/#pair=K7M2Q-9XR4T`). The fragment is never sent to a server, and
 * this reads it and takes it out of the address bar (and the history entry) before anything else happens. The code is
 * returned and kept nowhere: not in a storage, not in a cookie.
 */
export function takePairCode(loc: Pick<Location, "hash" | "pathname" | "search">, hist: Pick<History, "replaceState">): string | null {
  const params = new URLSearchParams(loc.hash.startsWith("#") ? loc.hash.slice(1) : loc.hash)
  if (!params.has("pair")) return null
  const code = params.get("pair") ?? ""
  params.delete("pair")
  const rest = params.toString()
  hist.replaceState(null, "", `${loc.pathname}${loc.search}${rest === "" ? "" : `#${rest}`}`)
  return code.trim() === "" ? null : code
}

/** Takes the code out of the address first, then hands it to `exchange`. */
export function pairFromFragment<T>(loc: Pick<Location, "hash" | "pathname" | "search">, hist: Pick<History, "replaceState">, exchange: (code: string) => T): T | null {
  const code = takePairCode(loc, hist)
  return code === null ? null : exchange(code)
}
