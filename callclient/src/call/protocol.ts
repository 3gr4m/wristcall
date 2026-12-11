/** The subprotocol the server selects when it took the token from `wristcall.bearer.<token>`. */
export const SUBPROTOCOL = "wristcall.v2"
export const PROTOCOL_VERSION = 2
export const BEARER_PREFIX = "wristcall.bearer."

/** Close codes. */
export const CLOSE_NORMAL = 1000
export const CLOSE_PROTOCOL = 4400
export const CLOSE_UNAUTHORIZED = 4401
export const CLOSE_ORIGIN = 4403

/** RFC 7230 token characters: the only ones a subprotocol may hold. */
const TOKEN_CHARS = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/

/** The subprotocols to offer: `wristcall.v2` and the token. Throws for a token a subprotocol cannot carry. */
export function callProtocols(token: string): string[] {
  if (!TOKEN_CHARS.test(token)) throw new Error("This token cannot be sent from a browser.")
  return [SUBPROTOCOL, BEARER_PREFIX + token]
}

/** `wss://host/v1/call` for the page's own origin (`https:` gives `wss:`, `http:` gives `ws:`). */
export function callUrl(loc: Pick<Location, "protocol" | "host"> = location): string {
  if (loc.protocol !== "https:" && loc.protocol !== "http:") throw new Error("Invalid page address.")
  return `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}/v1/call`
}

export type TurnEnd = "auto" | "manual"
export type CallType = "conversation" | "one-shot" | "monologue"

/** The agent of a call: a server agent by slug, or a local agent sent inline. */
export type AgentRef = { shared: string } | { call_type: CallType; display_name: string; spec: Record<string, unknown> }

export interface SessionStart {
  type: "session.start"
  protocol: 2
  agent: AgentRef
  audio_in: { codec: "pcm16"; sample_rate: 16000; channels: 1 }
  turn_end?: TurnEnd
}

export function sessionStart(agent: AgentRef, turnEnd?: TurnEnd): SessionStart {
  const start: SessionStart = { type: "session.start", protocol: PROTOCOL_VERSION, agent, audio_in: { codec: "pcm16", sample_rate: 16000, channels: 1 } }
  if (turnEnd !== undefined) start.turn_end = turnEnd
  return start
}

export interface SessionReady {
  session_id: string
  call_id: string | null
  /** Only for a one-way call: the bearer for `GET /v1/calls/{call_id}`. */
  result_token: string | null
  turn_end: TurnEnd
  /** The rate of the agent's voice (24000 today). */
  sample_rate: number
  agent: { slug: string | null; display_name: string; icon: string; color: string; call_type: string; turn_end: TurnEnd } | null
}

export interface ServerError {
  code: string
  message: string
  fatal: boolean
  reason: string | null
}

export type ServerEvent =
  | { type: "session.ready"; ready: SessionReady }
  | { type: "turn.user_end"; reason: string }
  /** The text of a turn: what the user said (after transcription) or the agent's whole answer. */
  | { type: "transcript"; role: string; text: string }
  | { type: "turn.agent_start" }
  | { type: "turn.agent_end" }
  | { type: "error"; error: ServerError }
  | { type: "call.captured"; call_id: string | null; reason: string | null }

const str = (value: unknown): string | null => (typeof value === "string" ? value : null)
const turnEndOf = (value: unknown): TurnEnd => (value === "manual" ? "manual" : "auto")

/** A text frame of the server, or null for anything malformed or unknown (ignored). */
export function parseServerEvent(text: string): ServerEvent | null {
  let body: unknown
  try {
    body = JSON.parse(text)
  } catch {
    return null
  }
  if (typeof body !== "object" || body === null) return null
  const m = body as Record<string, unknown>
  switch (m.type) {
    case "session.ready": {
      const sessionId = str(m.session_id)
      if (sessionId === null) return null
      const audio = typeof m.audio_out === "object" && m.audio_out !== null ? (m.audio_out as Record<string, unknown>) : {}
      const rate = typeof audio.sample_rate === "number" && audio.sample_rate > 0 ? audio.sample_rate : 24000
      const agent = typeof m.agent === "object" && m.agent !== null ? (m.agent as Record<string, unknown>) : null
      return {
        type: "session.ready",
        ready: {
          session_id: sessionId,
          call_id: str(m.call_id),
          result_token: str(m.result_token),
          turn_end: turnEndOf(m.turn_end),
          sample_rate: rate,
          agent:
            agent === null
              ? null
              : {
                  slug: str(agent.slug),
                  display_name: str(agent.display_name) ?? "",
                  icon: str(agent.icon) ?? "",
                  color: str(agent.color) ?? "",
                  call_type: str(agent.call_type) ?? "conversation",
                  turn_end: turnEndOf(agent.turn_end),
                },
        },
      }
    }
    case "turn.user_end":
      return { type: "turn.user_end", reason: str(m.reason) ?? "" }
    case "transcript":
      return { type: "transcript", role: str(m.role) ?? "", text: str(m.text) ?? "" }
    case "turn.agent_start":
      return { type: "turn.agent_start" }
    case "turn.agent_end":
      return { type: "turn.agent_end" }
    case "error":
      return { type: "error", error: { code: str(m.code) ?? "internal", message: str(m.message) ?? "", fatal: m.fatal === true, reason: str(m.reason) } }
    case "call.captured":
      return { type: "call.captured", call_id: str(m.call_id), reason: str(m.reason) }
    default:
      return null
  }
}

/** The agent types that only listen: the call records, and its transcript goes to a webhook. */
export function isOneWay(callType: string | null | undefined): boolean {
  return callType === "one-shot" || callType === "monologue"
}
