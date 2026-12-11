import { beforeEach, describe, expect, test } from "vitest"
import { kvClear, kvGet } from "../lib/idb"
import { clearToken, deleteLocalAgent, forgetServer, keepAdminTokenForSession, loadAcks, loadLocalAgents, loadToken, REMEMBER_MS, saveAck, saveLocalAgent, saveToken, type LocalAgent } from "./store"

const agent = (id: string): LocalAgent => ({ id, display_name: id, icon: "mic", color: "red", call_type: "conversation", spec: { language: "en" } })

beforeEach(async () => {
  await kvClear()
  localStorage.clear()
  sessionStorage.clear()
})

describe("token", () => {
  test("is kept in IndexedDB and never in localStorage or cookies", async () => {
    expect(await loadToken()).toBeNull()
    await saveToken("wct_abc")
    expect(await loadToken()).toBe("wct_abc")
    expect(await kvGet("token")).toBe("wct_abc")
    expect(localStorage.length).toBe(0)
    expect(document.cookie).toBe("")
    await clearToken()
    expect(await loadToken()).toBeNull()
  })

  test("a session token is kept only in sessionStorage", async () => {
    await saveToken("wct_device")
    await saveToken("admin-secret", "session")
    expect(sessionStorage.getItem("token")).toBe("admin-secret")
    expect(await kvGet("token")).toBeUndefined()
    expect(localStorage.length).toBe(0)
    expect(await loadToken()).toBe("admin-secret")
    // A new browser session: sessionStorage is empty, and nothing was left on the device.
    sessionStorage.clear()
    expect(await loadToken()).toBeNull()
  })

  test("a remembered token expires, and an expired one is dropped on read", async () => {
    const now = 1_000_000
    await saveToken("admin-secret", "session")
    await saveToken("admin-secret", "remember", now)
    expect(sessionStorage.getItem("token")).toBeNull()
    expect(await kvGet("token")).toEqual({ token: "admin-secret", expiresAt: now + REMEMBER_MS })
    expect(await loadToken(now + REMEMBER_MS - 1)).toBe("admin-secret")
    expect(await loadToken(now + REMEMBER_MS)).toBeNull()
    expect(await kvGet("token")).toBeUndefined()
  })

  test("an admin token kept on the device with no expiry is moved to the session", async () => {
    await saveToken("admin-secret")
    await keepAdminTokenForSession("admin-secret")
    expect(await kvGet("token")).toBeUndefined()
    expect(sessionStorage.getItem("token")).toBe("admin-secret")

    await saveToken("admin-secret", "remember")
    await keepAdminTokenForSession("admin-secret")
    expect(sessionStorage.getItem("token")).toBeNull()
    expect(await loadToken()).toBe("admin-secret")
  })

  test("clearing and forgetting the server empty both places", async () => {
    await saveToken("a", "session")
    await clearToken()
    expect(await loadToken()).toBeNull()
    await saveToken("b", "remember")
    sessionStorage.setItem("token", "c")
    await forgetServer()
    expect(sessionStorage.getItem("token")).toBeNull()
    expect(await kvGet("token")).toBeUndefined()
    expect(await loadToken()).toBeNull()
  })
})

describe("local agents and acknowledgements", () => {
  test("save, replace, delete", async () => {
    await saveLocalAgent(agent("a"))
    await saveLocalAgent(agent("b"))
    await saveLocalAgent({ ...agent("a"), display_name: "A2" })
    expect((await loadLocalAgents()).map((a) => a.display_name)).toEqual(["A2", "b"])
    expect((await deleteLocalAgent("a")).map((a) => a.id)).toEqual(["b"])
  })

  test("a warning is accepted once per kind", async () => {
    expect(await loadAcks()).toEqual({ local: false, server: false })
    await saveAck("local")
    expect(await loadAcks()).toEqual({ local: true, server: false })
  })

  test("forgetting the server clears the token, the agents and the acknowledgements", async () => {
    await saveToken("wct_abc")
    await saveLocalAgent(agent("a"))
    await saveAck("server")
    await forgetServer()
    expect(await loadToken()).toBeNull()
    expect(await loadLocalAgents()).toEqual([])
    expect(await loadAcks()).toEqual({ local: false, server: false })
  })
})
