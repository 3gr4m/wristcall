import type { CallType, TurnEnd } from "../call/protocol"

/** An HTTP error of the server: its status and its own error code. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryAfter: number | null = null,
  ) {
    super(message)
    this.name = "ApiError"
  }
}

/** `fetch` rejected: no network, or the server is down. */
export class NetworkError extends Error {
  constructor() {
    super("Could not reach the server.")
    this.name = "NetworkError"
  }
}

export interface AgentSummary {
  slug: string
  display_name: string
  icon: string
  color: string
  call_type: CallType
  turn_end: TurnEnd
}

export interface AgentList {
  agents: AgentSummary[]
  admin: boolean
}

export interface AgentDetail {
  slug: string
  display_name: string
  icon: string
  color: string
  call_type: CallType
  source: "config" | "data"
  spec: Record<string, unknown>
}

export interface AgentBody {
  display_name: string
  icon: string
  color: string
  call_type: CallType
  spec: Record<string, unknown>
}

export interface Provider {
  name: string
  kind: "stt" | "responder" | "tts" | "webhook"
}

export interface PairResult {
  token: string
}

/** The record of a one-way call (`GET /v1/calls/{id}`). */
export interface CallRecord {
  id: string
  call_type: string
  status: string
  error: string | null
  text: string | null
  attempts: number
  last_http_status: number | null
  ended_at: string | null
  finished_at: string | null
}

/** Where the project's source code is; the server's `source` (its `server.source_url`) replaces it. */
export const DEFAULT_SOURCE_URL = "https://github.com/3gr4m/wristcall"

/** `GET /v1/health`: the server's version and where its source code is (AGPL-3.0, section 13). */
export interface About {
  version: string | null
  source: string
}

/** An http(s) URL to link to, or null (anything else, `javascript:` included, is never put in a link). */
export function safeSourceUrl(value: unknown): string | null {
  if (typeof value !== "string") return null
  try {
    const url = new URL(value)
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null
  } catch {
    return null
  }
}

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value)
const text = (value: unknown, fallback = ""): string => (typeof value === "string" ? value : fallback)
const callType = (value: unknown): CallType => (value === "one-shot" || value === "monologue" ? value : "conversation")
const turnEnd = (value: unknown): TurnEnd => (value === "manual" ? "manual" : "auto")

export function parseAgentSummary(value: unknown): AgentSummary | null {
  if (!isRecord(value) || typeof value.slug !== "string" || value.slug === "") return null
  return {
    slug: value.slug,
    display_name: text(value.display_name, value.slug),
    icon: text(value.icon),
    color: text(value.color),
    call_type: callType(value.call_type),
    turn_end: turnEnd(value.turn_end),
  }
}

export function parseAgentDetail(value: unknown): AgentDetail | null {
  const summary = parseAgentSummary(value)
  if (summary === null || !isRecord(value)) return null
  return {
    slug: summary.slug,
    display_name: summary.display_name,
    icon: summary.icon,
    color: summary.color,
    call_type: summary.call_type,
    source: value.source === "config" ? "config" : "data",
    spec: isRecord(value.spec) ? value.spec : {},
  }
}

export function parseCallRecord(value: unknown): CallRecord | null {
  if (!isRecord(value) || typeof value.status !== "string") return null
  const orNull = (v: unknown) => (typeof v === "string" ? v : null)
  return {
    id: text(value.id),
    call_type: text(value.call_type),
    status: value.status,
    error: orNull(value.error),
    text: orNull(value.text),
    attempts: typeof value.attempts === "number" ? value.attempts : 0,
    last_http_status: typeof value.last_http_status === "number" ? value.last_http_status : null,
    ended_at: orNull(value.ended_at),
    finished_at: orNull(value.finished_at),
  }
}

const TIMEOUT_MS = 20_000

/** The server's API, on the page's own origin (relative URLs). The token goes only in the `Authorization` header. */
export class Api {
  readonly #fetch: FetchLike

  constructor(fetchFn: FetchLike = (input, init) => fetch(input, init)) {
    this.#fetch = fetchFn
  }

  async #request(method: string, path: string, token: string | null, body?: unknown): Promise<unknown> {
    const headers: Record<string, string> = { Accept: "application/json" }
    if (token !== null) headers.Authorization = `Bearer ${token}`
    if (body !== undefined) headers["Content-Type"] = "application/json"
    let response: Response
    try {
      response = await this.#fetch(path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        credentials: "omit",
        cache: "no-store",
        signal: typeof AbortSignal.timeout === "function" ? AbortSignal.timeout(TIMEOUT_MS) : undefined,
      })
    } catch {
      throw new NetworkError()
    }
    if (response.status === 204) return null
    let payload: unknown = null
    try {
      payload = await response.json()
    } catch {
      payload = null
    }
    if (!response.ok) {
      const error = isRecord(payload) ? payload : {}
      const retry = typeof error.retry_after === "number" ? error.retry_after : null
      throw new ApiError(response.status, text(error.error, "error"), text(error.message), retry)
    }
    return payload
  }

  /** `GET /v1/health`, no credential. A missing or odd answer falls back to the project's repository. */
  async about(): Promise<About> {
    const body = await this.#request("GET", "/v1/health", null)
    if (!isRecord(body)) return { version: null, source: DEFAULT_SOURCE_URL }
    return {
      version: typeof body.version === "string" && body.version !== "" ? body.version : null,
      source: safeSourceUrl(body.source) ?? DEFAULT_SOURCE_URL,
    }
  }

  /** `POST /v1/pair`. The code is sent as typed (the server normalizes dashes, spaces and case). */
  async pair(code: string): Promise<PairResult> {
    const body = await this.#request("POST", "/v1/pair", null, { code })
    if (!isRecord(body) || typeof body.token !== "string" || body.token === "") throw new ApiError(500, "bad_reply", "The server's reply was not understood.")
    return { token: body.token }
  }

  async agents(token: string): Promise<AgentList> {
    const body = await this.#request("GET", "/v1/agents", token)
    if (!isRecord(body)) throw new ApiError(500, "bad_reply", "The server's reply was not understood.")
    const agents = Array.isArray(body.agents) ? body.agents.map(parseAgentSummary).filter((a): a is AgentSummary => a !== null) : []
    return { agents, admin: body.admin === true }
  }

  async providers(token: string): Promise<Provider[]> {
    const body = await this.#request("GET", "/v1/providers", token)
    const list = isRecord(body) && Array.isArray(body.providers) ? body.providers : []
    return list
      .filter((p): p is Record<string, unknown> => isRecord(p) && typeof p.name === "string" && (p.kind === "stt" || p.kind === "responder" || p.kind === "tts" || p.kind === "webhook"))
      .map((p) => ({ name: p.name as string, kind: p.kind as Provider["kind"] }))
  }

  async agent(token: string, slug: string): Promise<AgentDetail> {
    const detail = parseAgentDetail(await this.#request("GET", `/v1/agents/${encodeURIComponent(slug)}`, token))
    if (detail === null) throw new ApiError(500, "bad_reply", "The server's reply was not understood.")
    return detail
  }

  async saveAgent(token: string, slug: string, body: AgentBody): Promise<AgentDetail> {
    const detail = parseAgentDetail(await this.#request("PUT", `/v1/agents/${encodeURIComponent(slug)}`, token, body))
    if (detail === null) throw new ApiError(500, "bad_reply", "The server's reply was not understood.")
    return detail
  }

  async deleteAgent(token: string, slug: string): Promise<void> {
    await this.#request("DELETE", `/v1/agents/${encodeURIComponent(slug)}`, token)
  }

  /** `GET /v1/calls/{id}` with the call's own result token (not the account token). */
  async call(callId: string, resultToken: string): Promise<CallRecord> {
    const record = parseCallRecord(await this.#request("GET", `/v1/calls/${encodeURIComponent(callId)}`, resultToken))
    if (record === null) throw new ApiError(500, "bad_reply", "The server's reply was not understood.")
    return record
  }
}
