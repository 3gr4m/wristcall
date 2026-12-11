import { render } from "preact"
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { App } from "./App"
import { Api, type FetchLike } from "./api/client"
import { kvClear, kvGet } from "./lib/idb"
import { loadToken, saveToken } from "./store/store"

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

function apiWith(routes: Record<string, (init: RequestInit) => Response>) {
  const log: string[] = []
  const fetchFn: FetchLike = async (path, init) => {
    const key = `${init?.method} ${path}`
    // The footer's health check carries no credential: left out of the log, answered unless a test routes it.
    if (key === "GET /v1/health" && !routes[key]) return json(200, { status: "ok", protocol: 2, version: "1.0.0", source: "https://github.com/3gr4m/wristcall" })
    if (key !== "GET /v1/health") log.push(key)
    const route = routes[key]
    return route ? route(init ?? {}) : json(404, { error: "not_found" })
  }
  return { api: new Api(fetchFn), log }
}

const AGENTS = { agents: [{ slug: "helper", display_name: "<i>Helper</i>", icon: "evil", color: "evil", call_type: "conversation", turn_end: "auto" }], admin: false }

async function settle(root: HTMLElement, until: () => boolean) {
  for (let i = 0; i < 50 && !until(); i++) await new Promise((r) => setTimeout(r, 5))
  expect(until(), root.innerText).toBe(true)
}

let root: HTMLElement
beforeEach(async () => {
  await kvClear()
  sessionStorage.clear()
  root = document.createElement("div")
  document.body.append(root)
})
afterEach(() => {
  render(null, root)
  root.remove()
  vi.unstubAllGlobals()
})

async function pasteToken(value: string, remember = false) {
  await settle(root, () => root.querySelector('input[type="password"]') !== null)
  const input = root.querySelector('input[type="password"]') as HTMLInputElement
  input.value = value
  input.dispatchEvent(new Event("input", { bubbles: true }))
  if (remember) {
    const box = root.querySelector('input[type="checkbox"]') as HTMLInputElement
    box.checked = true
    box.dispatchEvent(new Event("change", { bubbles: true }))
  }
  await new Promise((r) => setTimeout(r, 10))
  ;(root.querySelectorAll("form")[1] as HTMLFormElement).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }))
}

const ADMIN_ROUTES = {
  "GET /v1/agents": (init: RequestInit) => ((init.headers as Record<string, string>).Authorization === "Bearer fixed-admin" ? json(200, { ...AGENTS, admin: true }) : json(401, { error: "unauthorized" })),
  "GET /v1/providers": () => json(200, { providers: [] }),
}

describe("App", () => {
  test("a pairing code from the link is exchanged at once; the token goes to IndexedDB; agents are drawn as text", async () => {
    const { api, log } = apiWith({
      "POST /v1/pair": (init) => (JSON.parse(init.body as string).code === "K7M2Q-9XR4T" ? json(200, { token: "wct_new", token_id: "tk_1", server: { protocol: 2 } }) : json(401, { error: "invalid_code" })),
      "GET /v1/agents": () => json(200, AGENTS),
      "GET /v1/providers": () => json(200, { providers: [] }),
    })
    render(<App initialCode="K7M2Q-9XR4T" api={api} />, root)
    await settle(root, () => root.textContent!.includes("Helper"))
    expect(await loadToken()).toBe("wct_new")
    expect(log[0]).toBe("POST /v1/pair")
    // Server-provided text is text, never markup; unknown icon and color are drawn as the defaults.
    expect(root.querySelector("i")).toBeNull()
    expect(root.textContent).toContain("<i>Helper</i>")
    expect(root.querySelector(".agent-icon.agent-blue")).not.toBeNull()
  })

  test("the footer links to the server's source code, never to a non-http address", async () => {
    const health = (source: string) => ({ "GET /v1/health": () => json(200, { status: "ok", protocol: 2, version: "9.9.9", source }) })
    const fork = apiWith(health("https://git.example.com/me/wristcall-fork"))
    render(<App initialCode={null} api={fork.api} />, root)
    await settle(root, () => root.textContent!.includes("wristcall 9.9.9"))
    const link = root.querySelector("footer a") as HTMLAnchorElement
    expect(link.getAttribute("href")).toBe("https://git.example.com/me/wristcall-fork")
    expect(link.textContent).toBe("Source code")
    render(null, root)

    const evil = apiWith(health("javascript:alert(1)"))
    render(<App initialCode={null} api={evil.api} />, root)
    await settle(root, () => root.textContent!.includes("wristcall 9.9.9"))
    expect((root.querySelector("footer a") as HTMLAnchorElement).getAttribute("href")).toBe("https://github.com/3gr4m/wristcall")
  })

  test("a wrong code shows an error and stores nothing", async () => {
    const { api } = apiWith({ "POST /v1/pair": () => json(401, { error: "invalid_code" }) })
    render(<App initialCode="BAD" api={api} />, root)
    await settle(root, () => root.textContent!.includes("not valid"))
    expect(await loadToken()).toBeNull()
  })

  test("a stored token the server refuses is forgotten and the pairing screen is shown", async () => {
    await saveToken("wct_old")
    const { api } = apiWith({ "GET /v1/agents": () => json(401, { error: "unauthorized" }), "GET /v1/providers": () => json(401, { error: "unauthorized" }) })
    render(<App initialCode={null} api={api} />, root)
    await settle(root, () => root.textContent!.includes("Pairing code"))
    expect(await loadToken()).toBeNull()
  })

  test("a pasted token is validated with GET /v1/agents before it is stored", async () => {
    const { api } = apiWith({ "GET /v1/agents": (init) => ((init.headers as Record<string, string>).Authorization === "Bearer wct_fixed" ? json(200, AGENTS) : json(401, { error: "unauthorized" })), "GET /v1/providers": () => json(200, { providers: [] }) })
    render(<App initialCode={null} api={api} />, root)
    await settle(root, () => root.querySelector('input[type="password"]') !== null)
    const input = root.querySelector('input[type="password"]') as HTMLInputElement
    input.value = "wct_fixed"
    input.dispatchEvent(new Event("input", { bubbles: true }))
    await new Promise((r) => setTimeout(r, 10))
    ;(root.querySelectorAll("form")[1] as HTMLFormElement).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }))
    await settle(root, () => root.textContent!.includes("Agents on this server"))
    expect(await loadToken()).toBe("wct_fixed")
  })

  test("a pasted admin token is kept for this session only", async () => {
    const { api } = apiWith(ADMIN_ROUTES)
    render(<App initialCode={null} api={api} />, root)
    await pasteToken("fixed-admin")
    await settle(root, () => root.textContent!.includes("Agents on this server"))
    expect(sessionStorage.getItem("token")).toBe("fixed-admin")
    expect(await kvGet("token")).toBeUndefined()
    expect(await loadToken()).toBe("fixed-admin")
  })

  test("a pasted admin token remembered on this device is kept with an expiry", async () => {
    const { api } = apiWith(ADMIN_ROUTES)
    render(<App initialCode={null} api={api} />, root)
    await pasteToken("fixed-admin", true)
    await settle(root, () => root.textContent!.includes("Agents on this server"))
    expect(sessionStorage.getItem("token")).toBeNull()
    const kept = (await kvGet("token")) as { token: string; expiresAt: number }
    expect(kept.token).toBe("fixed-admin")
    expect(kept.expiresAt).toBeGreaterThan(Date.now())
  })

  test("an admin token kept on the device with no expiry is moved to the session", async () => {
    await saveToken("fixed-admin")
    const { api } = apiWith(ADMIN_ROUTES)
    render(<App initialCode={null} api={api} />, root)
    await settle(root, () => root.textContent!.includes("Agents on this server"))
    await settle(root, () => sessionStorage.getItem("token") === "fixed-admin")
    expect(await kvGet("token")).toBeUndefined()
  })

  test("on an insecure page, nothing is sent: the link's code is not used and the forms are off", async () => {
    const { api, log } = apiWith({})
    render(<App initialCode="K7M2Q-9XR4T" api={api} canPair={false} />, root)
    await settle(root, () => root.textContent!.includes("clear text"))
    expect(log).toEqual([])
    expect([...root.querySelectorAll("button")].every((b) => b.disabled)).toBe(true)
    expect(await loadToken()).toBeNull()
  })

  test("a pairing link asks before replacing a saved token; declined, the code is not used", async () => {
    await saveToken("wct_old")
    const ask = vi.fn(() => false)
    vi.stubGlobal("confirm", ask)
    const { api, log } = apiWith({ "POST /v1/pair": () => json(200, { token: "wct_new" }), "GET /v1/agents": () => json(200, AGENTS), "GET /v1/providers": () => json(200, { providers: [] }) })
    render(<App initialCode="K7M2Q-9XR4T" api={api} />, root)
    await settle(root, () => root.textContent!.includes("Helper"))
    expect(ask).toHaveBeenCalledTimes(1)
    expect(log).not.toContain("POST /v1/pair")
    expect(await loadToken()).toBe("wct_old")
  })

  test("a pairing link replaces a saved token once confirmed", async () => {
    await saveToken("wct_old")
    vi.stubGlobal("confirm", () => true)
    const { api, log } = apiWith({ "POST /v1/pair": () => json(200, { token: "wct_new" }), "GET /v1/agents": () => json(200, AGENTS), "GET /v1/providers": () => json(200, { providers: [] }) })
    render(<App initialCode="K7M2Q-9XR4T" api={api} />, root)
    await settle(root, () => root.textContent!.includes("Helper"))
    expect(log[0]).toBe("POST /v1/pair")
    expect(await loadToken()).toBe("wct_new")
  })

  test("with no saved token, a pairing link does not ask", async () => {
    const ask = vi.fn(() => false)
    vi.stubGlobal("confirm", ask)
    const { api } = apiWith({ "POST /v1/pair": () => json(200, { token: "wct_new" }), "GET /v1/agents": () => json(200, AGENTS), "GET /v1/providers": () => json(200, { providers: [] }) })
    render(<App initialCode="K7M2Q-9XR4T" api={api} />, root)
    await settle(root, () => root.textContent!.includes("Helper"))
    expect(ask).not.toHaveBeenCalled()
    expect(await loadToken()).toBe("wct_new")
  })
})
