import type { Api } from "../api/client"
import { browserCanCall, MicrophoneError, type AudioFactory, type CallAudio } from "../call/audio"
import { callUrl, isOneWay, type AgentRef, type CallType, type ServerEvent, type SessionReady, type TurnEnd } from "../call/protocol"
import { pollResult } from "../call/result"
import { CallSession, type EndReason, type OpenSocket } from "../call/session"
import * as T from "../call/texts"

export interface CallTarget {
  agent: AgentRef
  name: string
  icon: string
  color: string
  callType: CallType
  turnEnd: TurnEnd
}

export interface CallLine {
  id: number
  role: "user" | "agent"
  text: string
}

export type CallPhase = "starting" | "live" | "result" | "ended"

export interface CallState {
  phase: CallPhase
  activity: string
  muted: boolean
  oneWay: boolean
  manual: boolean
  lines: CallLine[]
  /** An end or failure text, shown as text. */
  message: string | null
  result: T.ResultView | null
  /** The token was refused: the app must forget it. */
  unauthorized: boolean
}

export interface CallDeps {
  token: string
  api: Api
  audio: AudioFactory
  open?: OpenSocket
  url?: string
  sleep?: (ms: number) => Promise<void>
  now?: () => number
}

/** One call: the microphone, the socket, the transcript, and for a one-way call its result. Observed by `subscribe`. */
export class CallModel {
  state: CallState
  readonly #deps: CallDeps
  readonly #target: CallTarget
  readonly #listeners = new Set<() => void>()
  #audio: CallAudio | null = null
  #session: CallSession | null = null
  #callId: string | null = null
  #resultToken: string | null = null
  #limit = false
  #cancelled = false
  #lineId = 0

  constructor(deps: CallDeps, target: CallTarget) {
    this.#deps = deps
    this.#target = target
    const oneWay = isOneWay(target.callType)
    this.state = { phase: "starting", activity: T.CONNECTING, muted: false, oneWay, manual: !oneWay && target.turnEnd === "manual", lines: [], message: null, result: null, unauthorized: false }
  }

  get target(): CallTarget {
    return this.#target
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener)
    return () => this.#listeners.delete(listener)
  }

  #set(patch: Partial<CallState>): void {
    this.state = { ...this.state, ...patch }
    for (const listener of this.#listeners) listener()
  }

  /** Call this inside the tap that starts the call: the audio context must be made and resumed there. */
  start(): void {
    if (typeof isSecureContext !== "undefined" && !isSecureContext) return this.#endWith(T.NEEDS_SECURE_CONTEXT)
    if (!browserCanCall()) return this.#endWith(T.CANT_CALL)
    try {
      this.#audio = this.#deps.audio()
    } catch {
      return this.#endWith(T.CANT_CALL)
    }
    void this.#run()
  }

  async #run(): Promise<void> {
    const audio = this.#audio!
    const session = new CallSession(
      { url: this.#deps.url ?? callUrl(), token: this.#deps.token, agent: this.#target.agent, open: this.#deps.open },
      {
        ready: (info) => this.#ready(info),
        audio: (bytes) => audio.play(bytes),
        event: (event) => this.#event(event),
        ended: (reason) => this.#ended(reason),
      },
    )
    this.#session = session
    try {
      await audio.start(null, (frame) => session.sendAudio(frame))
    } catch (error) {
      if (this.#cancelled) return
      this.#session = null
      return this.#endWith(error instanceof MicrophoneError && error.kind === "denied" ? T.MICROPHONE_BLOCKED : error instanceof MicrophoneError ? T.MICROPHONE_UNAVAILABLE : T.CALL_NOT_STARTED)
    }
    if (this.#cancelled) return
    try {
      session.start()
    } catch {
      this.#session = null
      this.#endWith(T.CALL_NOT_STARTED)
    }
  }

  setMuted(muted: boolean): void {
    this.#session?.setMuted(muted)
    this.#audio?.setMuted(muted)
    this.#set({ muted })
    if (this.state.phase === "live" && this.state.oneWay) this.#set({ activity: this.#idle() })
  }

  /** Hangs up (a one-way call is then sent). Before the socket opened (a microphone prompt, say), cancels the call. */
  end(): void {
    if (this.state.phase === "ended" || this.state.phase === "result") return
    const session = this.#session
    if (session !== null && session.phase !== "idle") {
      session.end()
      return
    }
    this.#cancelled = true
    this.#session = null
    this.#stopAudio()
    this.#endWith(null)
  }

  /** Leaves the call screen for good: stops anything still running. */
  dispose(): void {
    this.#cancelled = true
    this.#session?.end()
    this.#stopAudio()
    this.#listeners.clear()
  }

  async checkAgain(): Promise<void> {
    if (this.#callId !== null && this.#resultToken !== null) await this.#poll(this.#callId, this.#resultToken)
  }

  #ready(info: SessionReady): void {
    this.#audio?.setVoiceRate(info.sample_rate)
    const callType = info.agent?.call_type ?? this.#target.callType
    const oneWay = isOneWay(callType)
    this.#callId = oneWay ? info.call_id : null
    this.#resultToken = oneWay ? info.result_token : null
    this.#set({ phase: "live", oneWay, manual: !oneWay && info.turn_end === "manual", activity: oneWay ? (this.state.muted ? T.PAUSED : T.RECORDING) : T.LISTENING })
  }

  #idle(): string {
    return this.state.oneWay ? (this.state.muted ? T.PAUSED : T.RECORDING) : T.LISTENING
  }

  #addLine(role: "user" | "agent", text: string): void {
    if (text === "") return
    this.#set({ lines: [...this.state.lines, { id: ++this.#lineId, role, text }] })
  }

  #event(event: Exclude<ServerEvent, { type: "session.ready" }>): void {
    switch (event.type) {
      case "turn.user_end":
        if (!this.state.oneWay) this.#set({ activity: T.THINKING })
        return
      case "transcript":
        if (event.role === "user") this.#addLine("user", event.text)
        else if (event.role === "assistant") this.#addLine("agent", event.text)
        return
      case "turn.agent_start":
        this.#set({ activity: T.SPEAKING })
        return
      case "turn.agent_end":
        this.#audio?.turnEnded()
        this.#set({ activity: this.#idle() })
        return
      case "call.captured":
        if (event.reason === "limit") this.#limit = true
        return
      case "error":
        if (!event.error.fatal) this.#set({ activity: this.#idle(), message: T.failureText(event.error) })
        return
    }
  }

  #ended(reason: EndReason): void {
    this.#stopAudio()
    this.#session = null
    const callId = this.#callId
    const token = this.#resultToken
    if (this.state.oneWay && callId !== null && token !== null && (reason.kind === "normal" || reason.kind === "connectionLost")) {
      void this.#poll(callId, token)
      return
    }
    this.#endWith(this.#endText(reason), reason.kind === "unauthorized")
  }

  #endText(reason: EndReason): string | null {
    switch (reason.kind) {
      case "unauthorized":
        return T.TOKEN_REFUSED
      case "originRefused":
        return T.ORIGIN_REFUSED
      case "connectionLost":
        return T.CONNECTION_LOST
      case "serverFatal":
        return T.failureText(reason.error)
      case "tooOld":
        return T.NOT_SPEAKING_TO_V2
      case "notStarted":
        return T.CALL_NOT_STARTED
      case "normal":
        return this.state.oneWay ? T.NOTHING_SENT : null
    }
  }

  async #poll(callId: string, resultToken: string): Promise<void> {
    this.#set({ phase: "result", result: T.SENDING, message: this.#limit ? T.LIMIT_REACHED : null })
    const outcome = await pollResult({
      fetchCall: () => this.#deps.api.call(callId, resultToken),
      sleep: this.#deps.sleep,
      now: this.#deps.now,
      isCancelled: () => this.#cancelled,
      onUpdate: (call) => this.#set({ result: T.resultView(call) }),
    })
    if (this.#cancelled) return
    if (outcome.kind === "final") this.#set({ result: T.resultView(outcome.call) })
    else if (outcome.kind === "unknown") this.#set({ result: T.RESULT_UNAVAILABLE })
    else if (outcome.kind === "timeout") this.#set({ result: T.STILL_PROCESSING })
  }

  #endWith(message: string | null, unauthorized = false): void {
    this.#set({ phase: "ended", message, unauthorized })
  }

  #stopAudio(): void {
    this.#audio?.stop()
    this.#audio = null
  }
}
