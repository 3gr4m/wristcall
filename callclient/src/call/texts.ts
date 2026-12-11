import type { CallRecord } from "../api/client"
import type { ServerError } from "./protocol"

/** The words of a call screen. Server-provided text (messages, transcripts) is shown only as text, never as markup. */

export const CONNECTING = "Connecting…"
export const LISTENING = "Listening"
export const THINKING = "Thinking…"
export const SPEAKING = "Speaking"
export const RECORDING = "Recording"
export const PAUSED = "Paused"

export const NEEDS_SECURE_CONTEXT = "The microphone only works on a secure page (https, or localhost). Open this app over https to call."
export const CANT_CALL = "This browser can't make calls. Use a recent Chrome, Edge, Safari or Firefox."
export const MICROPHONE_UNAVAILABLE = "Microphone unavailable."
export const MICROPHONE_BLOCKED = "The microphone is blocked for this site. Allow it in the browser's site settings, then call again."
export const CONNECTION_LOST = "Connection lost."
export const CALL_NOT_STARTED = "Couldn't start the call."
export const TOKEN_REFUSED = "The server no longer accepts this browser. Pair it again."
export const ORIGIN_REFUSED = "The server refused this page's address (origin)."
export const NOT_SPEAKING_TO_V2 = "This server does not speak wristcall protocol 2."
export const NOTHING_SENT = "Nothing was sent."
export const LIMIT_REACHED = "The recording reached its time limit and was stopped."
export const MANUAL_HINT = "This agent waits for you: press Mute when you finish speaking."

/** A short text for a server error code, with the server's own message after it when it has one. */
export function failureText(error: ServerError | null): string {
  if (error === null) return CALL_NOT_STARTED
  const detail = error.message !== "" ? ` ${error.message}` : ""
  switch (error.code) {
    case "unsupported_protocol":
      return NOT_SPEAKING_TO_V2
    case "unknown_agent":
      return "That agent no longer exists."
    case "agent_unavailable":
      if (error.reason === "url_not_public") return "This agent points to an address that is not public, so the server will not call it."
      if (error.reason === "url_unresolved") return "The server could not look up this agent's address."
      return `This agent is unavailable.${detail}`
    case "inline_agents_disabled":
      return "This server does not accept agents kept in the browser. Use one of the server's agents."
    case "busy":
      return "The server is busy with another call. Try again in a moment."
    case "rate_limited":
      return "Too many calls. Wait a little, then try again."
    case "audio_flood":
      return "The microphone sent audio too fast, so the call was ended."
    case "idle":
      return "The call ended after a long silence."
    case "stt_failed":
      return `The speech to text service failed.${detail}`
    case "responder_failed":
      return `The agent's answer service failed.${detail}`
    case "tts_failed":
      return `The voice service failed.${detail}`
    case "unsupported_audio":
    case "bad_message":
    case "not_started":
    case "internal":
    default:
      return `${CALL_NOT_STARTED}${detail}`
  }
}

export interface ResultView {
  headline: string
  detail: string | null
  tone: "waiting" | "ok" | "bad" | "timeout" | "unknown"
}

export const SENDING: ResultView = { headline: "Sending…", detail: null, tone: "waiting" }
export const STILL_PROCESSING: ResultView = { headline: "Still processing. Check again later.", detail: null, tone: "timeout" }
export const RESULT_UNAVAILABLE: ResultView = { headline: "Result unavailable.", detail: "The server no longer has this call.", tone: "unknown" }

export function resultView(call: CallRecord): ResultView {
  switch (call.status) {
    case "recording":
      return { headline: "Recording…", detail: null, tone: "waiting" }
    case "processing":
      return SENDING
    case "delivered":
      return { headline: "Sent.", detail: call.text, tone: "ok" }
    case "empty":
      return { headline: "Nothing was heard.", detail: null, tone: "ok" }
    case "failed":
      return { headline: "Couldn't send it.", detail: call.error ?? (call.last_http_status !== null ? `The destination answered ${call.last_http_status}.` : null), tone: "bad" }
    default:
      return { headline: `Status: ${call.status}`, detail: null, tone: "unknown" }
  }
}
