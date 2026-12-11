import { describe, expect, test } from "vitest"
import { classify, isApiPath } from "./rules"

const origin = "https://calls.example.com"
const shell = new Set(["/", "/index.html", "/assets/app-1.js", "/manifest.webmanifest"])
const req = (path: string, method = "GET", mode = "cors", base = origin) => ({ url: base + path, method, mode })

describe("service worker rules", () => {
  test("the API is never touched, whatever the method, mode or whether it is listed", () => {
    for (const path of ["/v1/health", "/v1/agents", "/v1/call", "/v1/calls/c1", "/v1", "/v1/"]) {
      expect(isApiPath(path)).toBe(true)
      expect(classify(req(path), origin, shell)).toBe("ignore")
      expect(classify(req(path, "GET", "navigate"), origin, shell)).toBe("ignore")
      expect(classify(req(path, "POST"), origin, shell)).toBe("ignore")
      expect(classify(req(path), origin, new Set([path]))).toBe("ignore")
    }
    expect(isApiPath("/v10/x")).toBe(false)
    expect(isApiPath("/assets/v1/x.js")).toBe(false)
  })

  test("navigations are network first; precached files are the shell; the rest is ignored", () => {
    expect(classify(req("/", "GET", "navigate"), origin, shell)).toBe("navigate")
    expect(classify(req("/assets/app-1.js"), origin, shell)).toBe("shell")
    expect(classify(req("/assets/other.js"), origin, shell)).toBe("ignore")
  })

  test("other origins and non-GET requests are ignored", () => {
    expect(classify(req("/assets/app-1.js", "GET", "cors", "https://evil.example"), origin, shell)).toBe("ignore")
    expect(classify(req("/assets/app-1.js", "POST"), origin, shell)).toBe("ignore")
  })
})
