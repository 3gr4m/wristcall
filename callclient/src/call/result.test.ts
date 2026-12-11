import { describe, expect, test } from "vitest"
import { ApiError, NetworkError, type CallRecord } from "../api/client"
import { isFinal, pollResult } from "./result"

const record = (status: string): CallRecord => ({ id: "c", call_type: "one-shot", status, error: null, text: null, attempts: 0, last_http_status: null, ended_at: null, finished_at: null })

function clock() {
  let t = 0
  return { now: () => t, sleep: async (ms: number) => void (t += ms) }
}

describe("pollResult", () => {
  test("isFinal: delivered, failed and empty", () => {
    for (const s of ["delivered", "failed", "empty"]) expect(isFinal(s)).toBe(true)
    for (const s of ["recording", "processing", "?"]) expect(isFinal(s)).toBe(false)
  })

  test("stops at the first final status, polling every 1.5 s", async () => {
    const statuses = ["recording", "processing", "processing", "delivered"]
    const sleeps: number[] = []
    const { now } = clock()
    const seen: string[] = []
    const outcome = await pollResult({
      fetchCall: async () => record(statuses.shift()!),
      now,
      sleep: async (ms) => void sleeps.push(ms),
      onUpdate: (c) => seen.push(c.status),
    })
    expect(outcome).toMatchObject({ kind: "final", call: { status: "delivered" } })
    expect(sleeps).toEqual([1500, 1500, 1500])
    expect(seen).toEqual(["recording", "processing", "processing", "delivered"])
  })

  test.each(["failed", "empty"])("%s is final", async (status) => {
    expect(await pollResult({ fetchCall: async () => record(status), sleep: async () => {} })).toMatchObject({ kind: "final" })
  })

  test("404 means unknown or expired", async () => {
    const outcome = await pollResult({ fetchCall: async () => Promise.reject(new ApiError(404, "not_found", "")), sleep: async () => {} })
    expect(outcome).toEqual({ kind: "unknown" })
  })

  test("transient failures are retried; the deadline is 3 minutes", async () => {
    const { now, sleep } = clock()
    let calls = 0
    const outcome = await pollResult({
      fetchCall: async () => {
        calls++
        if (calls === 1) throw new NetworkError()
        return record("processing")
      },
      now,
      sleep,
    })
    expect(outcome).toMatchObject({ kind: "timeout", last: { status: "processing" } })
    expect(calls).toBe(121)
    expect(now()).toBeLessThanOrEqual(180_000)
  })

  test("cancelled stops at once", async () => {
    let calls = 0
    const outcome = await pollResult({ fetchCall: async () => (calls++, record("processing")), sleep: async () => {}, isCancelled: () => calls >= 2 })
    expect(outcome).toEqual({ kind: "cancelled" })
  })
})
