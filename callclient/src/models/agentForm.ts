import type { CallType, TurnEnd } from "../call/protocol"
import { isOneWay } from "../call/protocol"
import type { Provider } from "../api/client"
import { COLORS, ICONS, resolvedColor, resolvedIcon } from "../ui/appearance"

/** The agent editor's model: the form's fields, and the conversion to and from the agent JSON (`spec`). */

export type EndpointRole = "stt" | "action" | "tts"

export interface EndpointForm {
  mode: "provider" | "custom"
  provider: string
  type: string
  base_url: string
  model: string
  voice: string
  api_key: string
  url: string
  /** "Name: value" lines. */
  headers: string
  /** Fields of the endpoint this form does not edit; kept and sent back. */
  extra: Record<string, unknown>
}

export interface AgentForm {
  display_name: string
  icon: string
  color: string
  call_type: CallType
  turn_end: TurnEnd
  language: string
  system_prompt: string
  fallback_message: string
  stt: EndpointForm
  action: EndpointForm
  tts: EndpointForm
  filler_on: boolean
  filler_after_s: string
  filler_text: string
  callback_on: boolean
  callback_url: string
  callback_headers: string
  /** JSON object with every other field of the spec (vad, timeouts, speech, ...). */
  advanced: string
}

/** The spec keys the form edits itself. */
const CONTROLLED = ["language", "stt", "action", "tts", "system_prompt", "fallback_message", "turn_end", "filler", "callback"]

export const CALL_TYPES: CallType[] = ["conversation", "one-shot", "monologue"]

/** The custom endpoint type of a role (the action's depends on whether the agent talks back). */
export function customTypeFor(role: EndpointRole, callType: CallType): string {
  if (role === "stt") return "openai_stt"
  if (role === "tts") return "openai_tts"
  return isOneWay(callType) ? "webhook" : "openai_chat"
}

/** The kind a provider must have to serve a role. */
export function providerKindFor(role: EndpointRole, callType: CallType): Provider["kind"] {
  if (role === "stt") return "stt"
  if (role === "tts") return "tts"
  return isOneWay(callType) ? "webhook" : "responder"
}

export function emptyEndpoint(type: string): EndpointForm {
  return { mode: "custom", provider: "", type, base_url: "", model: "", voice: "", api_key: "", url: "", headers: "", extra: {} }
}

export function emptyForm(): AgentForm {
  return {
    display_name: "",
    icon: "waveform",
    color: "blue",
    call_type: "conversation",
    turn_end: "auto",
    language: "en",
    system_prompt: "",
    fallback_message: "",
    stt: emptyEndpoint("openai_stt"),
    action: emptyEndpoint("openai_chat"),
    tts: emptyEndpoint("openai_tts"),
    filler_on: false,
    filler_after_s: "3",
    filler_text: "",
    callback_on: false,
    callback_url: "",
    callback_headers: "",
    advanced: "",
  }
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)
const asText = (value: unknown): string => (typeof value === "string" ? value : "")

export function formatHeaders(headers: unknown): string {
  if (!isRecord(headers)) return ""
  return Object.entries(headers)
    .map(([name, value]) => `${name}: ${asText(value)}`)
    .join("\n")
}

/** "Name: value" lines to an object. Throws a readable message for a line that is not one. */
export function parseHeaders(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const raw of text.split("\n")) {
    const line = raw.trim()
    if (line === "") continue
    const colon = line.indexOf(":")
    if (colon <= 0) throw new Error(`Header "${line}" must look like "Name: value".`)
    out[line.slice(0, colon).trim()] = line.slice(colon + 1).trim()
  }
  return out
}

export function endpointToForm(value: unknown, fallbackType: string): EndpointForm {
  if (!isRecord(value)) return emptyEndpoint(fallbackType)
  if (typeof value.provider === "string") {
    const { provider: _provider, ...extra } = value
    return { ...emptyEndpoint(fallbackType), mode: "provider", provider: value.provider, extra }
  }
  const { type, base_url, model, voice, api_key, url, headers, ...extra } = value
  return {
    mode: "custom",
    provider: "",
    type: asText(type) || fallbackType,
    base_url: asText(base_url),
    model: asText(model),
    voice: asText(voice),
    api_key: asText(api_key),
    url: asText(url),
    headers: formatHeaders(headers),
    extra,
  }
}

/** The form of an agent as the server (or the local store) holds it. */
export function formFromAgent(agent: { display_name: string; icon: string; color: string; call_type: CallType; spec: Record<string, unknown> }): AgentForm {
  const spec = agent.spec
  const filler = isRecord(spec.filler) ? spec.filler : null
  const callback = isRecord(spec.callback) ? spec.callback : null
  const advanced: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(spec)) if (!CONTROLLED.includes(key)) advanced[key] = value
  const form = emptyForm()
  return {
    ...form,
    display_name: agent.display_name,
    icon: resolvedIcon(agent.icon),
    color: resolvedColor(agent.color),
    call_type: agent.call_type,
    turn_end: spec.turn_end === "manual" ? "manual" : "auto",
    language: asText(spec.language) || "en",
    system_prompt: asText(spec.system_prompt),
    fallback_message: asText(spec.fallback_message),
    stt: endpointToForm(spec.stt, "openai_stt"),
    action: endpointToForm(spec.action, customTypeFor("action", agent.call_type)),
    tts: endpointToForm(spec.tts, "openai_tts"),
    filler_on: filler !== null,
    filler_after_s: filler !== null && typeof filler.after_s === "number" ? String(filler.after_s) : "3",
    filler_text: filler !== null ? asText(filler.text) : "",
    callback_on: callback !== null,
    callback_url: callback !== null ? asText(callback.url) : "",
    callback_headers: callback !== null ? formatHeaders(callback.headers) : "",
    advanced: Object.keys(advanced).length === 0 ? "" : JSON.stringify(advanced, null, 2),
  }
}

// https, or http for an address the server's operator allows (the server has the last word on both).
const HTTPS = /^https?:\/\/\S+$/

function required(value: string, label: string): string {
  const v = value.trim()
  if (v === "") throw new Error(`${label} is required.`)
  return v
}

function secure(value: string, label: string): string {
  const v = required(value, label)
  if (!HTTPS.test(v)) throw new Error(`${label} must be an https:// address (http:// only where the server allows it).`)
  return v
}

const ROLE_LABEL: Record<EndpointRole, string> = { stt: "Speech to text", action: "Answers", tts: "Voice" }

export function endpointFromForm(role: EndpointRole, ep: EndpointForm, callType: CallType): Record<string, unknown> {
  const label = ROLE_LABEL[role]
  if (ep.mode === "provider") return { ...ep.extra, provider: required(ep.provider, `${label}: provider`) }
  const type = customTypeFor(role, callType)
  const out: Record<string, unknown> = { ...ep.extra, type }
  if (type === "webhook") {
    out.url = secure(ep.url, `${label}: URL`)
    const headers = parseHeaders(ep.headers)
    if (Object.keys(headers).length > 0) out.headers = headers
    return out
  }
  out.base_url = secure(ep.base_url, `${label}: base URL`)
  out.model = required(ep.model, `${label}: model`)
  if (type === "openai_tts") out.voice = required(ep.voice, `${label}: voice`)
  if (ep.api_key.trim() !== "") out.api_key = ep.api_key.trim()
  return out
}

export interface AgentBodyResult {
  display_name: string
  icon: string
  color: string
  call_type: CallType
  spec: Record<string, unknown>
}

/** The agent JSON of a form. Throws an Error with a message for the person when a field is wrong. */
export function bodyFromForm(form: AgentForm): AgentBodyResult {
  const name = required(form.display_name, "Name")
  let advanced: Record<string, unknown> = {}
  if (form.advanced.trim() !== "") {
    let parsed: unknown
    try {
      parsed = JSON.parse(form.advanced)
    } catch {
      throw new Error("Advanced settings are not valid JSON.")
    }
    if (!isRecord(parsed)) throw new Error("Advanced settings must be a JSON object.")
    advanced = parsed
  }
  for (const key of CONTROLLED) if (key in advanced) throw new Error(`"${key}" has its own field above; remove it from Advanced settings.`)
  const oneWay = isOneWay(form.call_type)
  const spec: Record<string, unknown> = { ...advanced }
  spec.language = required(form.language, "Language")
  spec.stt = endpointFromForm("stt", form.stt, form.call_type)
  spec.action = endpointFromForm("action", form.action, form.call_type)
  if (!oneWay) spec.tts = endpointFromForm("tts", form.tts, form.call_type)
  if (form.system_prompt !== "") spec.system_prompt = form.system_prompt
  if (form.fallback_message.trim() !== "") spec.fallback_message = form.fallback_message
  if (!oneWay) spec.turn_end = form.turn_end
  if (form.filler_on && !oneWay) {
    const after = Number(form.filler_after_s)
    if (!Number.isFinite(after) || after <= 0) throw new Error("Filler: the delay must be a number of seconds above zero.")
    spec.filler = { after_s: after, text: required(form.filler_text, "Filler: text") }
  }
  if (form.callback_on) spec.callback = { url: secure(form.callback_url, "Callback: URL"), headers: parseHeaders(form.callback_headers) }
  return { display_name: name, icon: ICON_OR_DEFAULT(form.icon), color: COLOR_OR_DEFAULT(form.color), call_type: form.call_type, spec }
}

const ICON_OR_DEFAULT = (icon: string): string => (Object.prototype.hasOwnProperty.call(ICONS, icon) ? icon : "waveform")
const COLOR_OR_DEFAULT = (color: string): string => ((COLORS as readonly string[]).includes(color) ? color : "blue")

/** A slug an admin may give a server agent: the same rule as the server's (`wristcall_common.agent_spec.SLUG`). */
export const SLUG = /^[a-z0-9][a-z0-9-]{0,31}$/

/** What a call sends as `agent` for a local agent: inline, without icon and color (those stay in this browser). */
export function inlineAgent(agent: { call_type: CallType; display_name: string; spec: Record<string, unknown> }): { call_type: CallType; display_name: string; spec: Record<string, unknown> } {
  return { call_type: agent.call_type, display_name: agent.display_name, spec: agent.spec }
}
