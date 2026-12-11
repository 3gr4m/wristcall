import { afterEach, beforeEach, describe, expect, test, vi } from "vitest"
import { fakeSockets } from "../test/fakeSocket"
import { callProtocols, callUrl, isOneWay, parseServerEvent, sessionStart, type AgentRef } from "./protocol"
import { CallSession, type EndReason, type SessionListener } from "./session"

function recorder() {
  const log: { ready: unknown[]; audio: ArrayBuffer[]; events: unknown[]; ended: EndReason[] } = { ready: [], audio: [], events: [], ended: [] }
  const listener: SessionListener = {
    ready: (r) => log.ready.push(r),
    audio: (a) => log.audio.push(a),
    event: (e) => log.events.push(e),
    ended: (r) => log.ended.push(r),
  }
  return { log, listener }
}

const SHARED: AgentRef = { shared: "helper" }

function setup(over: { readyTimeoutMs?: number } = {}) {
  const sockets = fakeSockets()
  const { log, listener } = recorder()
  const session = new CallSession({ url: "wss://home.example.com/v1/call", token: "tok.en-_1", agent: SHARED, open: sockets.open, ...over }, listener)
  session.start()
  return { session, socket: sockets.last(), log }
}

describe("protocol", () => {
  test("callUrl: the page's own origin, wss for https and ws for http", () => {
    expect(callUrl({ protocol: "https:", host: "home.example.com" })).toBe("wss://home.example.com/v1/call")
    expect(callUrl({ protocol: "http:", host: "localhost:5173" })).toBe("ws://localhost:5173/v1/call")
    expect(() => callUrl({ protocol: "file:", host: "" })).toThrow()
  })

  test("callProtocols offers wristcall.v2 and the token; refuses characters a subprotocol cannot carry", () => {
    expect(callProtocols("eyJ.a-b_c")).toEqual(["wristcall.v2", "wristcall.bearer.eyJ.a-b_c"])
    for (const bad of ["", "a b", "a,b", "a/b", "é"]) expect(() => callProtocols(bad), bad).toThrow()
  })

  test("sessionStart: a shared agent by slug, a local agent inline; turn_end only when given", () => {
    const audio_in = { codec: "pcm16", sample_rate: 16000, channels: 1 }
    expect(sessionStart({ shared: "helper" })).toEqual({ type: "session.start", protocol: 2, agent: { shared: "helper" }, audio_in })
    const local: AgentRef = { call_type: "conversation", display_name: "My agent", spec: { language: "en", stt: { provider: "speaches" } } }
    expect(sessionStart(local)).toEqual({ type: "session.start", protocol: 2, agent: local, audio_in })
    expect(sessionStart(SHARED, "manual").turn_end).toBe("manual")
    expect("turn_end" in sessionStart(SHARED)).toBe(false)
  })

  test("parseServerEvent reads every event and ignores the malformed and the unknown", () => {
    expect(parseServerEvent('{"type":"session.ready","session_id":"s","call_id":"c_1","turn_end":"manual","audio_out":{"sample_rate":22050}}')).toEqual({
      type: "session.ready",
      ready: { session_id: "s", call_id: "c_1", result_token: null, turn_end: "manual", sample_rate: 22050, agent: null },
    })
    expect(parseServerEvent('{"type":"session.ready","session_id":"s"}')).toMatchObject({ ready: { sample_rate: 24000, call_id: null, turn_end: "auto" } })
    expect(parseServerEvent('{"type":"session.ready","session_id":"s","call_id":"c","result_token":"rt","agent":{"slug":"a","display_name":"A","icon":"mic","color":"red","call_type":"one-shot","turn_end":"manual"}}')).toMatchObject({
      ready: { result_token: "rt", agent: { slug: "a", display_name: "A", icon: "mic", color: "red", call_type: "one-shot", turn_end: "manual" } },
    })
    expect(parseServerEvent('{"type":"session.ready"}')).toBeNull()
    expect(parseServerEvent('{"type":"error","code":"busy","message":"m","fatal":true,"reason":"too_many_calls"}')).toEqual({
      type: "error",
      error: { code: "busy", message: "m", fatal: true, reason: "too_many_calls" },
    })
    expect(parseServerEvent('{"type":"error"}')).toMatchObject({ error: { code: "internal", fatal: false, reason: null } })
    expect(parseServerEvent('{"type":"turn.user_end","reason":"vad"}')).toEqual({ type: "turn.user_end", reason: "vad" })
    expect(parseServerEvent('{"type":"transcript","role":"user","text":"hello there"}')).toEqual({ type: "transcript", role: "user", text: "hello there" })
    expect(parseServerEvent('{"type":"transcript","role":"assistant","text":"Hi!","extra":1}')).toEqual({ type: "transcript", role: "assistant", text: "Hi!" })
    expect(parseServerEvent('{"type":"transcript","role":7}')).toEqual({ type: "transcript", role: "", text: "" })
    expect(parseServerEvent('{"type":"call.captured","call_id":"c","reason":"limit"}')).toEqual({ type: "call.captured", call_id: "c", reason: "limit" })
    expect(parseServerEvent('{"type":"later.thing"}')).toBeNull()
    expect(parseServerEvent("not json")).toBeNull()
    expect(parseServerEvent("[1]")).toBeNull()
  })

  test("isOneWay", () => {
    expect(isOneWay("one-shot")).toBe(true)
    expect(isOneWay("monologue")).toBe(true)
    expect(isOneWay("conversation")).toBe(false)
    expect(isOneWay(undefined)).toBe(false)
  })
})

describe("CallSession", () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  test("opens the call URL with the subprotocols and binary frames as ArrayBuffer", () => {
    const { socket } = setup()
    expect(socket.url).toBe("wss://home.example.com/v1/call")
    expect(socket.protocols).toEqual(["wristcall.v2", "wristcall.bearer.tok.en-_1"])
    expect(socket.binaryType).toBe("arraybuffer")
  })

  test("sends session.start on open, and audio only once ready", () => {
    const { session, socket, log } = setup()
    socket.open()
    expect(session.phase).toBe("starting")
    expect(socket.messages).toEqual([sessionStart(SHARED)])
    session.sendAudio(new ArrayBuffer(640))
    expect(socket.frames).toHaveLength(0)
    socket.ready()
    expect(session.phase).toBe("ready")
    expect(log.ready).toHaveLength(1)
    session.sendAudio(new ArrayBuffer(640))
    expect(socket.frames).toHaveLength(1)
  })

  test("a server that selects no subprotocol is not v2: closed, nothing sent", () => {
    const { socket, log } = setup()
    socket.open("")
    expect(log.ended).toEqual([{ kind: "tooOld" }])
    expect(socket.sent).toEqual([])
    expect(socket.closedWith).toBe(1000)
  })

  test("no session.ready within the limit ends the call", () => {
    const { socket, log } = setup({ readyTimeoutMs: 10_000 })
    socket.open()
    vi.advanceTimersByTime(9_999)
    expect(log.ended).toEqual([])
    vi.advanceTimersByTime(1)
    expect(log.ended).toEqual([{ kind: "notStarted" }])
    expect(socket.closedWith).toBe(1000)
  })

  test("mute: dropped audio, sent once per change; muted before ready is sent on ready", () => {
    const { session, socket } = setup()
    socket.open()
    session.setMuted(true)
    expect(socket.messages.filter((m) => m.type === "mute")).toEqual([])
    socket.ready()
    expect(socket.messages.at(-1)).toEqual({ type: "mute", muted: true })
    session.setMuted(true)
    session.sendAudio(new ArrayBuffer(640))
    expect(socket.frames).toHaveLength(0)
    session.setMuted(false)
    session.sendAudio(new ArrayBuffer(640))
    expect(socket.messages.filter((m) => m.type === "mute")).toEqual([
      { type: "mute", muted: true },
      { type: "mute", muted: false },
    ])
    expect(socket.frames).toHaveLength(1)
  })

  test("binary frames are the agent's audio once ready; events pass through", () => {
    const { socket, log } = setup()
    socket.open()
    socket.receive(new ArrayBuffer(4)) // before ready: dropped
    socket.ready()
    socket.receive(new ArrayBuffer(8))
    socket.receive({ type: "turn.agent_start" })
    socket.receive({ type: "nothing.known" })
    expect(log.audio.map((a) => a.byteLength)).toEqual([8])
    expect(log.events).toEqual([{ type: "turn.agent_start" }])
  })

  test("end sends session.end then closes with 1000; later events change nothing", () => {
    const { session, socket, log } = setup()
    socket.open()
    socket.ready()
    session.end()
    expect(socket.messages.at(-1)).toEqual({ type: "session.end" })
    expect(socket.closedWith).toBe(1000)
    expect(log.ended).toEqual([{ kind: "normal" }])
    socket.serverClose(1000)
    session.end()
    expect(log.ended).toHaveLength(1)
  })

  test("end while connecting closes without session.end", () => {
    const { session, socket, log } = setup()
    session.end()
    expect(socket.sent).toEqual([])
    expect(log.ended).toEqual([{ kind: "normal" }])
  })

  test("close codes: 4401 before and after ready, fatal error, 4400, 1000, dropped", () => {
    const cases: [(s: ReturnType<typeof setup>["socket"]) => void, EndReason][] = [
      [(s) => (s.open(), s.serverClose(4401)), { kind: "unauthorized", beforeReady: true }],
      [(s) => (s.open(), s.ready(), s.serverClose(4401)), { kind: "unauthorized", beforeReady: false }],
      [(s) => (s.open(), s.serverClose(4403)), { kind: "originRefused" }],
      [
        (s) => (s.open(), s.receive({ type: "error", code: "busy", message: "x", fatal: true }), s.serverClose(4400)),
        { kind: "serverFatal", error: { code: "busy", message: "x", fatal: true, reason: null } },
      ],
      [(s) => (s.open(), s.serverClose(4400)), { kind: "serverFatal", error: null }],
      [(s) => (s.open(), s.ready(), s.receive({ type: "call.captured", call_id: "c", reason: "limit" }), s.serverClose(1000)), { kind: "normal" }],
      [(s) => (s.open(), s.ready(), s.serverClose(1006)), { kind: "connectionLost", beforeOpen: false }],
      [(s) => s.fail(), { kind: "connectionLost", beforeOpen: true }],
    ]
    for (const [drive, expected] of cases) {
      const { socket, log } = setup()
      drive(socket)
      expect(log.ended).toEqual([expected])
    }
  })

  test("a non-fatal error is an event and the call goes on", () => {
    const { session, socket, log } = setup()
    socket.open()
    socket.ready()
    socket.receive({ type: "error", code: "stt_failed", message: "", fatal: false })
    expect(log.events).toHaveLength(1)
    expect(session.phase).toBe("ready")
    socket.serverClose(1000)
    expect(log.ended).toEqual([{ kind: "normal" }])
  })

  test("start twice throws; a token a subprotocol cannot carry throws before any socket opens", () => {
    const { session } = setup()
    expect(() => session.start()).toThrow()
    const sockets = fakeSockets()
    const { listener } = recorder()
    expect(() => new CallSession({ url: "wss://h.example/v1/call", token: "a b", agent: SHARED, open: sockets.open }, listener).start()).toThrow()
    expect(sockets.sockets).toHaveLength(0)
  })
})
