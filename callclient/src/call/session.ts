import {
  CLOSE_NORMAL,
  CLOSE_ORIGIN,
  CLOSE_PROTOCOL,
  CLOSE_UNAUTHORIZED,
  SUBPROTOCOL,
  callProtocols,
  parseServerEvent,
  sessionStart,
  type AgentRef,
  type ServerError,
  type ServerEvent,
  type SessionReady,
  type TurnEnd,
} from "./protocol"

/** What the session needs of a WebSocket (the browser's, or a stand-in in a test). */
export interface CallSocket {
  readonly protocol: string
  binaryType: BinaryType
  onopen: ((event: Event) => void) | null
  onmessage: ((event: MessageEvent) => void) | null
  onclose: ((event: CloseEvent) => void) | null
  onerror: ((event: Event) => void) | null
  send(data: string | ArrayBuffer): void
  close(code?: number, reason?: string): void
}

export type OpenSocket = (url: string, protocols: string[]) => CallSocket

export const openBrowserSocket: OpenSocket = (url, protocols) => new WebSocket(url, protocols)

/** Why a session ended. */
export type EndReason =
  /** Hung up here, or the server closed with 1000 (after `call.captured`, say). */
  | { kind: "normal" }
  /** 4401: the token was refused. */
  | { kind: "unauthorized"; beforeReady: boolean }
  /** 4403: the server refused this page's origin. */
  | { kind: "originRefused" }
  /** A fatal `error` (its code), or 4400 without one. */
  | { kind: "serverFatal"; error: ServerError | null }
  /** The socket dropped or never opened. `beforeOpen`: it never opened (the address, the network, or an old server). */
  | { kind: "connectionLost"; beforeOpen: boolean }
  /** The server opened the socket but did not select `wristcall.v2`. */
  | { kind: "tooOld" }
  /** No `session.ready` within the time limit. */
  | { kind: "notStarted" }

export type SessionPhase = "idle" | "connecting" | "starting" | "ready" | "ended"

export interface SessionListener {
  ready(ready: SessionReady): void
  audio(bytes: ArrayBuffer): void
  event(event: Exclude<ServerEvent, { type: "session.ready" }>): void
  ended(reason: EndReason): void
}

export interface SessionOptions {
  /** The call URL (`wss://host/v1/call`), from `callUrl()`. */
  url: string
  token: string
  agent: AgentRef
  turnEnd?: TurnEnd
  open?: OpenSocket
  readyTimeoutMs?: number
}

/** The server must answer `session.start` within this long (it gives the client 10 s for `session.start` itself). */
export const READY_TIMEOUT_MS = 10_000

/**
 * One call's socket (protocol v2): connecting, starting
 * (`session.start` sent), ready, ended. Audio goes up only while ready and not muted; `mute` only when it changes;
 * `session.end` last. The token is passed to the socket and kept in no field.
 */
export class CallSession {
  readonly #listener: SessionListener
  readonly #options: Omit<SessionOptions, "token">
  #token: string | null
  #socket: CallSocket | null = null
  #phase: SessionPhase = "idle"
  #muted = false
  #sentMuted = false
  #fatal: ServerError | null = null
  #timer: ReturnType<typeof setTimeout> | undefined

  constructor(options: SessionOptions, listener: SessionListener) {
    const { token, ...rest } = options
    this.#options = rest
    this.#token = token
    this.#listener = listener
  }

  get phase(): SessionPhase {
    return this.#phase
  }

  /** Opens the socket. Throws (before anything is opened) for an address or a token a browser cannot use. */
  start(): void {
    if (this.#phase !== "idle") throw new Error("The call already started.")
    const url = this.#options.url
    const protocols = callProtocols(this.#token ?? "")
    this.#token = null
    this.#phase = "connecting"
    const socket = (this.#options.open ?? openBrowserSocket)(url, protocols)
    socket.binaryType = "arraybuffer"
    this.#socket = socket
    socket.onopen = () => this.#opened()
    socket.onmessage = (event) => this.#received(event.data)
    socket.onclose = (event) => this.#closed(event.code)
    socket.onerror = () => {
      // A close event always follows; the reason is decided there.
    }
  }

  /** A 20 ms frame of the microphone; dropped unless the call is ready and not muted. */
  sendAudio(frame: ArrayBuffer): void {
    if (this.#phase !== "ready" || this.#muted) return
    this.#socket?.send(frame)
  }

  setMuted(muted: boolean): void {
    if (this.#phase === "ended") return
    this.#muted = muted
    if (this.#phase === "ready") this.#sendMute()
  }

  /** Hangs up: `session.end` when the session started, then the close (the browser sends what was queued first). */
  end(): void {
    if (this.#phase === "ended" || this.#phase === "idle") {
      this.#phase = "ended"
      return
    }
    if (this.#phase === "starting" || this.#phase === "ready") this.#sendJson({ type: "session.end" })
    this.#finish({ kind: "normal" }, CLOSE_NORMAL)
  }

  #opened(): void {
    if (this.#phase !== "connecting") return
    if (this.#socket?.protocol !== SUBPROTOCOL) {
      this.#finish({ kind: "tooOld" }, CLOSE_NORMAL)
      return
    }
    this.#phase = "starting"
    this.#sendJson(sessionStart(this.#options.agent, this.#options.turnEnd))
    this.#timer = setTimeout(() => {
      if (this.#phase === "starting") this.#finish({ kind: "notStarted" }, CLOSE_NORMAL)
    }, this.#options.readyTimeoutMs ?? READY_TIMEOUT_MS)
  }

  #received(data: unknown): void {
    if (this.#phase !== "starting" && this.#phase !== "ready") return
    if (data instanceof ArrayBuffer) {
      if (this.#phase === "ready") this.#listener.audio(data)
      return
    }
    if (typeof data !== "string") return
    const event = parseServerEvent(data)
    if (event === null) return
    if (event.type === "session.ready") {
      if (this.#phase !== "starting") return
      clearTimeout(this.#timer)
      this.#phase = "ready"
      this.#listener.ready(event.ready)
      // Muted before the call was ready: the server learns it now.
      if (this.#muted) this.#sendMute()
      return
    }
    if (event.type === "error" && event.error.fatal) this.#fatal = event.error
    this.#listener.event(event)
  }

  #closed(code: number): void {
    if (this.#phase === "ended") return
    const wasReady = this.#phase === "ready"
    const beforeOpen = this.#phase === "connecting"
    let reason: EndReason
    if (code === CLOSE_ORIGIN) reason = { kind: "originRefused" }
    else if (code === CLOSE_UNAUTHORIZED) reason = { kind: "unauthorized", beforeReady: !wasReady }
    else if (this.#fatal !== null) reason = { kind: "serverFatal", error: this.#fatal }
    else if (code === CLOSE_PROTOCOL) reason = { kind: "serverFatal", error: null }
    else if (code === CLOSE_NORMAL && !beforeOpen) reason = { kind: "normal" }
    else reason = { kind: "connectionLost", beforeOpen }
    this.#finish(reason, null)
  }

  #sendMute(): void {
    if (this.#sentMuted === this.#muted) return
    this.#sentMuted = this.#muted
    this.#sendJson({ type: "mute", muted: this.#muted })
  }

  #sendJson(message: unknown): void {
    try {
      this.#socket?.send(JSON.stringify(message))
    } catch {
      // A socket that is closing: its close event ends the session.
    }
  }

  #finish(reason: EndReason, close: number | null): void {
    if (this.#phase === "ended") return
    this.#phase = "ended"
    clearTimeout(this.#timer)
    const socket = this.#socket
    if (socket !== null) {
      socket.onopen = null
      socket.onmessage = null
      socket.onclose = null
      socket.onerror = null
      if (close !== null) {
        try {
          socket.close(close)
        } catch {
          // Already closed.
        }
      }
    }
    this.#socket = null
    this.#listener.ended(reason)
  }
}
