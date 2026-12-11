import { describe, expect, test, vi } from "vitest"
import { updateReloader } from "./swUpdate"

describe("updateReloader", () => {
  test("reloads at once when the controller changes outside a call", () => {
    const reload = vi.fn()
    updateReloader(true, reload).controllerChanged()
    expect(reload).toHaveBeenCalledTimes(1)
  })

  test("during a call, waits until the call ends", () => {
    const reload = vi.fn()
    const r = updateReloader(true, reload)
    r.setInCall(true)
    r.controllerChanged()
    expect(reload).not.toHaveBeenCalled()
    r.setInCall(true)
    expect(reload).not.toHaveBeenCalled()
    r.setInCall(false)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  test("a call that ends with no update does not reload", () => {
    const reload = vi.fn()
    const r = updateReloader(true, reload)
    r.setInCall(true)
    r.setInCall(false)
    expect(reload).not.toHaveBeenCalled()
  })

  test("reloads only once", () => {
    const reload = vi.fn()
    const r = updateReloader(true, reload)
    r.controllerChanged()
    r.controllerChanged()
    r.setInCall(false)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  test("the first worker claiming a page that had none is not an update", () => {
    const reload = vi.fn()
    const r = updateReloader(false, reload)
    r.controllerChanged()
    expect(reload).not.toHaveBeenCalled()
    r.controllerChanged()
    expect(reload).toHaveBeenCalledTimes(1)
  })
})
