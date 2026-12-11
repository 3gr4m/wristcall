import { describe, expect, test } from "vitest"
import { canSendSecrets, isLoopbackHost, isTailnetHost } from "./transport"

describe("canSendSecrets", () => {
  test("a secure context always may", () => {
    expect(canSendSecrets("calls.example.com", true)).toBe(true)
  })

  test("without one, only loopback and tailnet hosts may", () => {
    for (const host of ["localhost", "app.localhost", "127.0.0.1", "127.8.9.10", "[::1]", "::1", "100.64.0.1", "100.101.102.103", "100.127.255.255", "box.tail1234.ts.net", "BOX.TAIL1234.TS.NET."]) {
      expect(canSendSecrets(host, false), host).toBe(true)
    }
    for (const host of ["calls.example.com", "192.168.1.10", "10.0.0.2", "100.63.255.255", "100.128.0.1", "101.64.0.1", "128.0.0.1", "ts.net.evil.com", "evilts.net", "127.0.0.1.example.com", "localhost.example.com", "100.64.0", "100.64.0.256", "[::2]", ""]) {
      expect(canSendSecrets(host, false), host).toBe(false)
    }
  })
})

test("isLoopbackHost and isTailnetHost do not overlap", () => {
  expect(isLoopbackHost("127.0.0.1")).toBe(true)
  expect(isTailnetHost("127.0.0.1")).toBe(false)
  expect(isTailnetHost("100.100.100.100")).toBe(true)
  expect(isLoopbackHost("100.100.100.100")).toBe(false)
})
