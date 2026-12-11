import { describe, expect, test } from "vitest"
import { COLORS, ICONS, resolvedColor, resolvedIcon } from "./appearance"

describe("allowlists", () => {
  test("allowed colors pass; everything else is the default", () => {
    for (const c of COLORS) expect(resolvedColor(c)).toBe(c)
    expect(COLORS).toHaveLength(10)
    for (const bad of ["", "blue; background:url(x)", "RED", "javascript:1", null, undefined, "__proto__"]) expect(resolvedColor(bad)).toBe("blue")
  })

  test("allowed icons pass; unknown names, prototype keys and markup are the waveform", () => {
    for (const name of ["waveform", "note.text", "person.wave.2", "bubble.left", "mic", "brain", "sparkles"]) expect(resolvedIcon(name)).toBe(name)
    for (const bad of ["", "nope", "toString", "__proto__", "<svg onload=1>", null, undefined]) expect(resolvedIcon(bad)).toBe("waveform")
    for (const paths of Object.values(ICONS)) for (const d of paths) expect(d).toMatch(/^[MmLlHhVvCcSsQqTtAaZz0-9\s.,-]+$/)
  })
})
