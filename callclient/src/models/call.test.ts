import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { Api } from "../api/client"
import type { CallAudio } from "../call/audio"
import { fakeSockets } from "../test/fakeSocket"
import { CallModel, type CallTarget } from "./call"

function fakeAudio(): CallAudio & { played: ArrayBuffer[]; stopped: boolean; rate: number } {
  const audio = {
    outputSelectable: false,
    played: [] as ArrayBuffer[],
    stopped: false,
    rate: 0,
    start: async () => {},
    setVoiceRate: (r: number) => void (audio.rate = r),
    play: (b: ArrayBuffer) => void audio.played.push(b),
    turnEnded: () => {},
    setMuted: () => {},
    setInput: async () => {},
    setOutput: async () => {},
    devices: async () => ({ inputs: [], outputs: [] }),
    stop: () => void (audio.stopped = true),
  }
  return audio
}

const target = (over: Partial<CallTarget> = {}): CallTarget => ({ agent: { shared: "helper" }, name: "Helper", icon: "mic", color: "red", callType: "conversation", turnEnd: "auto", ...over })

const flush = async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve()
}

beforeEach(() => {
  vi.stubGlobal("AudioContext", class {})
  vi.stubGlobal("AudioWorkletNode", class {})
  vi.stubGlobal("isSecureContext", true)
  Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia: () => {} }, configurable: true })
})
afterEach(() => vi.unstubAllGlobals())

describe("CallModel", () => {
  test("a conversation: ready, transcript as text, agent audio played, hang up", async () => {
    const sockets = fakeSockets()
    const audio = fakeAudio()
    const model = new CallModel({ token: "wct_abc", api: new Api(), audio: () => audio, open: sockets.open, url: "wss://x/v1/call" }, target())
    model.start()
    await flush()
    const socket = sockets.last()
    expect(socket.protocols).toEqual(["wristcall.v2", "wristcall.bearer.wct_abc"])
    socket.open()
    expect(socket.messages[0]).toMatchObject({ type: "session.start", protocol: 2, agent: { shared: "helper" } })
    socket.ready()
    expect(model.state).toMatchObject({ phase: "live", activity: "Listening", oneWay: false })
    expect(audio.rate).toBe(24000)
    socket.receive({ type: "transcript", role: "user", text: "<b>hi</b>" })
    socket.receive({ type: "turn.user_end", reason: "vad" })
    expect(model.state.activity).toBe("Thinking…")
    socket.receive({ type: "turn.agent_start" })
    socket.receive(new ArrayBuffer(8))
    socket.receive({ type: "transcript", role: "assistant", text: "hello" })
    socket.receive({ type: "turn.agent_end" })
    expect(model.state.lines.map((l) => [l.role, l.text])).toEqual([
      ["user", "<b>hi</b>"],
      ["agent", "hello"],
    ])
    expect(audio.played).toHaveLength(1)
    model.end()
    expect(socket.messages.at(-1)).toEqual({ type: "session.end" })
    expect(model.state.phase).toBe("ended")
    expect(model.state.message).toBeNull()
    expect(audio.stopped).toBe(true)
  })

  test("a one-way call polls the result with the result token after hang up", async () => {
    const sockets = fakeSockets()
    const replies = [{ status: "processing" }, { status: "delivered", text: "the note" }]
    const seen: string[] = []
    const fetchFn = async (path: string, init?: RequestInit) => {
      seen.push(`${path} ${(init?.headers as Record<string, string>).Authorization}`)
      return new Response(JSON.stringify({ id: "c9", call_type: "one-shot", ...replies.shift() }), { status: 200 })
    }
    const model = new CallModel(
      { token: "wct_abc", api: new Api(fetchFn), audio: fakeAudio, open: sockets.open, url: "wss://x/v1/call", sleep: async () => {} },
      target({ callType: "one-shot" }),
    )
    model.start()
    await flush()
    const socket = sockets.last()
    socket.open()
    socket.ready({ call_id: "c9", result_token: "rt_1", agent: { display_name: "A", icon: "mic", color: "red", call_type: "one-shot", turn_end: "auto" } })
    expect(model.state).toMatchObject({ oneWay: true, activity: "Recording" })
    model.end()
    for (let i = 0; i < 20; i++) await flush()
    expect(seen).toEqual(["/v1/calls/c9 Bearer rt_1", "/v1/calls/c9 Bearer rt_1"])
    expect(model.state.phase).toBe("result")
    expect(model.state.result).toMatchObject({ headline: "Sent.", detail: "the note", tone: "ok" })
  })

  test("a refused token ends the call and says so", async () => {
    const sockets = fakeSockets()
    const model = new CallModel({ token: "wct_abc", api: new Api(), audio: fakeAudio, open: sockets.open, url: "wss://x/v1/call" }, target())
    model.start()
    await flush()
    sockets.last().open()
    sockets.last().serverClose(4401)
    expect(model.state).toMatchObject({ phase: "ended", unauthorized: true })
  })

  test("a fatal server error is shown as text", async () => {
    const sockets = fakeSockets()
    const model = new CallModel({ token: "wct_abc", api: new Api(), audio: fakeAudio, open: sockets.open, url: "wss://x/v1/call" }, target())
    model.start()
    await flush()
    const socket = sockets.last()
    socket.open()
    socket.receive({ type: "error", code: "agent_unavailable", message: "x", fatal: true, reason: "url_not_public" })
    socket.serverClose(4400)
    expect(model.state.phase).toBe("ended")
    expect(model.state.message).toContain("not public")
  })

  test("without a secure context the call does not start and says why", () => {
    vi.stubGlobal("isSecureContext", false)
    const sockets = fakeSockets()
    const model = new CallModel({ token: "t", api: new Api(), audio: fakeAudio, open: sockets.open }, target())
    model.start()
    expect(model.state.phase).toBe("ended")
    expect(model.state.message).toContain("secure")
    expect(sockets.sockets).toHaveLength(0)
  })
})
