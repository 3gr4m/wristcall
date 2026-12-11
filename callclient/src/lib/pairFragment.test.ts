import { describe, expect, test } from "vitest"
import { kvGet } from "./idb"
import { pairFromFragment, takePairCode } from "./pairFragment"

function env(hash: string, pathname = "/", search = "") {
  const log: string[] = []
  const loc = { hash, pathname, search }
  const hist = { replaceState: (_state: unknown, _title: string, url?: string | URL | null) => void log.push(`replace:${String(url)}`) }
  return { loc, hist, log }
}

describe("takePairCode", () => {
  test("reads the code and removes the fragment with replaceState", () => {
    const { loc, hist, log } = env("#pair=K7M2Q-9XR4T", "/app", "?x=1")
    expect(takePairCode(loc, hist)).toBe("K7M2Q-9XR4T")
    expect(log).toEqual(["replace:/app?x=1"])
  })

  test("keeps other fragment parameters", () => {
    const { loc, hist, log } = env("#a=1&pair=ABC&b=2")
    expect(takePairCode(loc, hist)).toBe("ABC")
    expect(log).toEqual(["replace:/#a=1&b=2"])
  })

  test("no pair parameter: nothing read, the address untouched", () => {
    const { loc, hist, log } = env("#other=1")
    expect(takePairCode(loc, hist)).toBeNull()
    expect(takePairCode(env("").loc, hist)).toBeNull()
    expect(log).toEqual([])
  })

  test("an empty code is removed from the address and ignored", () => {
    const { loc, hist, log } = env("#pair=")
    expect(takePairCode(loc, hist)).toBeNull()
    expect(log).toEqual(["replace:/"])
  })
})

describe("pairFromFragment", () => {
  test("the address is cleaned before the exchange starts, and the code is stored nowhere", async () => {
    const { loc, hist, log } = env("#pair=SECRET123")
    const result = pairFromFragment(loc, hist, (code) => {
      log.push(`exchange:${code}`)
      return "done"
    })
    expect(result).toBe("done")
    expect(log).toEqual(["replace:/", "exchange:SECRET123"])
    expect(await kvGet("token")).toBeUndefined()
    expect(JSON.stringify({ ...localStorage })).not.toContain("SECRET123")
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("SECRET123")
  })

  test("no code, no exchange", () => {
    const { loc, hist } = env("")
    let called = false
    expect(pairFromFragment(loc, hist, () => (called = true))).toBeNull()
    expect(called).toBe(false)
  })
})
