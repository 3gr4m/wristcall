import { describe, expect, test } from "vitest"
import { Api, ApiError, NetworkError, safeSourceUrl, type FetchLike } from "./client"

function respond(status: number, body: unknown): Response {
  return new Response(body === null ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })
}

function setup(reply: () => Response | Promise<Response>) {
  const calls: { path: string; init: RequestInit }[] = []
  const fetchFn: FetchLike = async (path, init) => {
    calls.push({ path, init: init ?? {} })
    return reply()
  }
  return { api: new Api(fetchFn), calls }
}

const headersOf = (init: RequestInit) => init.headers as Record<string, string>

describe("Api", () => {
  test("pair posts the code as JSON, with no credentials and no Authorization", async () => {
    const { api, calls } = setup(() => respond(200, { token: "wct_x", token_id: "tk_1", server: { protocol: 2 } }))
    expect(await api.pair("K7M2Q-9XR4T")).toEqual({ token: "wct_x" })
    expect(calls[0]!.path).toBe("/v1/pair")
    expect(calls[0]!.init.method).toBe("POST")
    expect(calls[0]!.init.credentials).toBe("omit")
    expect(JSON.parse(calls[0]!.init.body as string)).toEqual({ code: "K7M2Q-9XR4T" })
    expect(headersOf(calls[0]!.init)["Content-Type"]).toBe("application/json")
    expect(headersOf(calls[0]!.init).Authorization).toBeUndefined()
  })

  test("pair errors carry the server's code and retry_after", async () => {
    const { api } = setup(() => respond(429, { error: "rate_limited", retry_after: 60 }))
    await expect(api.pair("x")).rejects.toMatchObject({ status: 429, code: "rate_limited", retryAfter: 60 })
    const bad = setup(() => respond(401, { error: "invalid_code" }))
    await expect(bad.api.pair("x")).rejects.toMatchObject({ status: 401, code: "invalid_code" })
    const off = setup(() => respond(404, { error: "pairing_disabled" }))
    await expect(off.api.pair("x")).rejects.toMatchObject({ status: 404, code: "pairing_disabled" })
  })

  test("agents sends the bearer token in the header and reads the list and admin flag", async () => {
    const { api, calls } = setup(() => respond(200, { agents: [{ slug: "a", display_name: "A", icon: "mic", color: "red", call_type: "one-shot", turn_end: "manual" }, { nope: 1 }], admin: true }))
    const list = await api.agents("wct_x")
    expect(headersOf(calls[0]!.init).Authorization).toBe("Bearer wct_x")
    expect(list.admin).toBe(true)
    expect(list.agents).toEqual([{ slug: "a", display_name: "A", icon: "mic", color: "red", call_type: "one-shot", turn_end: "manual" }])
  })

  test("a 401 is an ApiError with status 401; a dead network is a NetworkError", async () => {
    const { api } = setup(() => respond(401, { error: "unauthorized" }))
    await expect(api.agents("t")).rejects.toBeInstanceOf(ApiError)
    await expect(api.agents("t")).rejects.toMatchObject({ status: 401 })
    const down = setup(() => Promise.reject(new TypeError("failed")))
    await expect(down.api.agents("t")).rejects.toBeInstanceOf(NetworkError)
  })

  test("admin calls: PUT body and 204 on delete; the slug is encoded", async () => {
    const detail = { slug: "my agent", display_name: "A", icon: "", color: "", call_type: "conversation", source: "data", spec: { language: "en" } }
    const { api, calls } = setup(() => respond(200, detail))
    const saved = await api.saveAgent("t", "my agent", { display_name: "A", icon: "mic", color: "red", call_type: "conversation", spec: { language: "en" } })
    expect(saved.source).toBe("data")
    expect(calls[0]!.path).toBe("/v1/agents/my%20agent")
    expect(calls[0]!.init.method).toBe("PUT")
    const gone = setup(() => new Response(null, { status: 204 }))
    await expect(gone.api.deleteAgent("t", "a")).resolves.toBeUndefined()
    expect(gone.calls[0]!.init.method).toBe("DELETE")
  })

  test("call uses the result token, not the account token", async () => {
    const { api, calls } = setup(() => respond(200, { id: "c1", call_type: "one-shot", status: "processing", error: null, text: null, attempts: 0, last_http_status: null, ended_at: null, finished_at: null }))
    expect((await api.call("c1", "rt_1")).status).toBe("processing")
    expect(headersOf(calls[0]!.init).Authorization).toBe("Bearer rt_1")
    expect(calls[0]!.path).toBe("/v1/calls/c1")
  })

  test("providers keeps only well formed entries", async () => {
    const { api } = setup(() => respond(200, { providers: [{ name: "speaches", kind: "stt" }, { name: "x", kind: "other" }, 3] }))
    expect(await api.providers("t")).toEqual([{ name: "speaches", kind: "stt" }])
  })

  test("about reads the health check with no credential; an odd source falls back to the repository", async () => {
    const { api, calls } = setup(() => respond(200, { status: "ok", protocol: 2, version: "1.0.0", source: "https://git.example.com/fork" }))
    expect(await api.about()).toEqual({ version: "1.0.0", source: "https://git.example.com/fork" })
    expect(calls[0]!.path).toBe("/v1/health")
    expect(headersOf(calls[0]!.init).Authorization).toBeUndefined()
    const odd = setup(() => respond(200, { status: "ok", version: 3, source: "data:text/html,x" }))
    expect(await odd.api.about()).toEqual({ version: null, source: "https://github.com/3gr4m/wristcall" })
  })

  test("safeSourceUrl keeps http(s) URLs only", () => {
    expect(safeSourceUrl("https://github.com/3gr4m/wristcall")).toBe("https://github.com/3gr4m/wristcall")
    for (const bad of ["javascript:alert(1)", "data:text/html,x", "//evil.example", "", 42, null]) expect(safeSourceUrl(bad)).toBeNull()
  })
})
