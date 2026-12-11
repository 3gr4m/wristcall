import { describe, expect, test } from "vitest"
import { bodyFromForm, emptyForm, formFromAgent, inlineAgent, parseHeaders, SLUG, type AgentForm } from "./agentForm"

function conversation(): AgentForm {
  return {
    ...emptyForm(),
    display_name: "Helper",
    stt: { ...emptyForm().stt, mode: "provider", provider: "speaches" },
    action: { ...emptyForm().action, base_url: "https://llm.example.com/v1", model: "gpt-x", api_key: "sk-1" },
    tts: { ...emptyForm().tts, base_url: "https://tts.example.com/v1", model: "tts-1", voice: "alloy" },
  }
}

describe("bodyFromForm", () => {
  test("a conversation: provider stt, custom chat, custom tts", () => {
    expect(bodyFromForm(conversation())).toEqual({
      display_name: "Helper",
      icon: "waveform",
      color: "blue",
      call_type: "conversation",
      spec: {
        language: "en",
        stt: { provider: "speaches" },
        action: { type: "openai_chat", base_url: "https://llm.example.com/v1", model: "gpt-x", api_key: "sk-1" },
        tts: { type: "openai_tts", base_url: "https://tts.example.com/v1", model: "tts-1", voice: "alloy" },
        turn_end: "auto",
      },
    })
  })

  test("a one-way agent has a webhook action and no tts", () => {
    const form: AgentForm = {
      ...conversation(),
      call_type: "one-shot",
      action: { ...emptyForm().action, url: "https://hooks.example.com/x", headers: "Authorization: Bearer abc\nX-Tag: 1" },
    }
    const { spec } = bodyFromForm(form)
    expect(spec.action).toEqual({ type: "webhook", url: "https://hooks.example.com/x", headers: { Authorization: "Bearer abc", "X-Tag": "1" } })
    expect("tts" in spec).toBe(false)
    expect("turn_end" in spec).toBe(false)
  })

  test("filler, callback and advanced JSON", () => {
    const form: AgentForm = {
      ...conversation(),
      filler_on: true,
      filler_after_s: "2.5",
      filler_text: "One moment",
      callback_on: true,
      callback_url: "https://cb.example.com/",
      callback_headers: "X-Key: k",
      advanced: '{"vad":{"threshold":0.5}}',
    }
    const { spec } = bodyFromForm(form)
    expect(spec.filler).toEqual({ after_s: 2.5, text: "One moment" })
    expect(spec.callback).toEqual({ url: "https://cb.example.com/", headers: { "X-Key": "k" } })
    expect(spec.vad).toEqual({ threshold: 0.5 })
  })

  test("refuses what is missing or wrong, with a message", () => {
    expect(() => bodyFromForm({ ...conversation(), display_name: " " })).toThrow(/Name/)
    expect(() => bodyFromForm({ ...conversation(), action: { ...conversation().action, base_url: "ftp://x" } })).toThrow(/https/)
    // http is left to the server: it reaches only addresses its operator allows.
    expect(() => bodyFromForm({ ...conversation(), action: { ...conversation().action, base_url: "http://100.64.0.9:8080/v1" } })).not.toThrow()
    expect(() => bodyFromForm({ ...conversation(), advanced: "{" })).toThrow(/JSON/)
    expect(() => bodyFromForm({ ...conversation(), advanced: '{"stt":{}}' })).toThrow(/stt/)
    expect(() => bodyFromForm({ ...conversation(), callback_on: true })).toThrow(/Callback/)
  })

  test("unknown icon and color are saved as the defaults", () => {
    const body = bodyFromForm({ ...conversation(), icon: "nope", color: "plaid" })
    expect([body.icon, body.color]).toEqual(["waveform", "blue"])
  })
})

describe("formFromAgent", () => {
  test("round trips, keeping '***' secrets, unknown spec fields and unknown endpoint fields", () => {
    const spec = {
      language: "pt",
      stt: { provider: "speaches" },
      action: { type: "openai_chat", base_url: "https://a.example/v1", model: "m", api_key: "***", temperature: 0.2 },
      tts: { type: "openai_tts", base_url: "https://t.example/v1", model: "m", voice: "v", api_key: "***" },
      system_prompt: "Be brief.",
      turn_end: "manual",
      speech: { rate: 1 },
    }
    const form = formFromAgent({ display_name: "A", icon: "brain", color: "teal", call_type: "conversation", spec })
    expect(form.action.api_key).toBe("***")
    expect(form.turn_end).toBe("manual")
    expect(bodyFromForm(form).spec).toEqual(spec)
  })

  test("a hostile icon or color from the server becomes the default in the form", () => {
    const form = formFromAgent({ display_name: "A", icon: "<img src=x>", color: "x;y", call_type: "conversation", spec: {} })
    expect([form.icon, form.color]).toEqual(["waveform", "blue"])
  })
})

describe("helpers", () => {
  test("parseHeaders", () => {
    expect(parseHeaders("A: 1\n\n B : x:y ")).toEqual({ A: "1", B: "x:y" })
    expect(() => parseHeaders("nope")).toThrow()
  })

  test("SLUG", () => {
    for (const ok of ["a", "0", "my-agent-2", "a-", "a".repeat(32)]) expect(SLUG.test(ok)).toBe(true)
    for (const bad of ["", "-a", "A", "a b", "a/b", "../x", "a.b"]) expect(SLUG.test(bad)).toBe(false)
  })

  test("SLUG follows the server: no underscore, at most 32 characters, no trailing newline", () => {
    for (const bad of ["my_agent", "_a", "a".repeat(33), "a".repeat(63), "a\n", "\na", "é"]) expect(SLUG.test(bad)).toBe(false)
  })

  test("a local agent is sent inline without icon and color", () => {
    const agent = { call_type: "conversation" as const, display_name: "X", spec: { language: "en" } }
    expect(inlineAgent({ ...agent, ...{ icon: "mic", color: "red" } } as typeof agent)).toEqual(agent)
  })
})
