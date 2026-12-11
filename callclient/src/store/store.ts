import { kvClear, kvDelete, kvGet, kvSet } from "../lib/idb"
import type { CallType } from "../call/protocol"

const TOKEN = "token"
const LOCAL_AGENTS = "localAgents"
const ACKS = "acks"

/** An agent that lives only in this browser. Its spec (and the keys in it) is sent inline when it is called. */
export interface LocalAgent {
  id: string
  display_name: string
  icon: string
  color: string
  call_type: CallType
  spec: Record<string, unknown>
}

/** Which warnings the person already accepted on this server. */
export type AckKind = "local" | "server"

/**
 * Where a token is kept:
 * - `device`: IndexedDB, until it is forgotten (a paired token, or another token that is not an admin's).
 * - `session`: sessionStorage only, gone when this tab's session ends (an admin token, by default).
 * - `remember`: IndexedDB with an expiry of `REMEMBER_MS` (an admin token the person chose to remember on this device).
 */
export type TokenKeep = "device" | "session" | "remember"

export const REMEMBER_MS = 7 * 24 * 60 * 60 * 1000

interface ExpiringToken {
  token: string
  expiresAt: number
}

// Used only where sessionStorage is not available (storage turned off): the token then lasts until the page closes.
const memory = new Map<string, string>()

function sessionStore(): Pick<Storage, "getItem" | "setItem" | "removeItem"> {
  try {
    if (typeof sessionStorage !== "undefined") return sessionStorage
  } catch {
    // sessionStorage throws when storage is turned off.
  }
  return { getItem: (key) => memory.get(key) ?? null, setItem: (key, value) => void memory.set(key, value), removeItem: (key) => void memory.delete(key) }
}

function isExpiring(value: unknown): value is ExpiringToken {
  return typeof value === "object" && value !== null && typeof (value as ExpiringToken).token === "string" && typeof (value as ExpiringToken).expiresAt === "number"
}

/** The session's token first, then the device's. An expired remembered token is dropped. */
export async function loadToken(now = Date.now()): Promise<string | null> {
  const session = sessionStore().getItem(TOKEN) ?? null
  if (session !== null && session !== "") return session
  const value = await kvGet<unknown>(TOKEN)
  if (typeof value === "string") return value !== "" ? value : null
  if (isExpiring(value)) {
    if (value.expiresAt > now && value.token !== "") return value.token
    await kvDelete(TOKEN)
  }
  return null
}

export async function saveToken(token: string, keep: TokenKeep = "device", now = Date.now()): Promise<void> {
  if (keep === "session") {
    sessionStore().setItem(TOKEN, token)
    await kvDelete(TOKEN)
    return
  }
  sessionStore().removeItem(TOKEN)
  await kvSet(TOKEN, keep === "remember" ? ({ token, expiresAt: now + REMEMBER_MS } satisfies ExpiringToken) : token)
}

/**
 * An admin token found kept on the device with no expiry (saved before admin tokens were session-only) is moved to
 * the session. A token remembered with an expiry, or kept in the session, stays where it is.
 */
export async function keepAdminTokenForSession(token: string): Promise<void> {
  if ((await kvGet<unknown>(TOKEN)) === token) await saveToken(token, "session")
}

export async function clearToken(): Promise<void> {
  sessionStore().removeItem(TOKEN)
  await kvDelete(TOKEN)
}

export async function loadLocalAgents(): Promise<LocalAgent[]> {
  const value = await kvGet<unknown>(LOCAL_AGENTS)
  return Array.isArray(value) ? (value as LocalAgent[]).filter((a) => typeof a?.id === "string" && typeof a.spec === "object" && a.spec !== null) : []
}

export async function saveLocalAgent(agent: LocalAgent): Promise<LocalAgent[]> {
  const all = await loadLocalAgents()
  const index = all.findIndex((a) => a.id === agent.id)
  if (index >= 0) all[index] = agent
  else all.push(agent)
  await kvSet(LOCAL_AGENTS, all)
  return all
}

export async function deleteLocalAgent(id: string): Promise<LocalAgent[]> {
  const all = (await loadLocalAgents()).filter((a) => a.id !== id)
  await kvSet(LOCAL_AGENTS, all)
  return all
}

export async function loadAcks(): Promise<Record<AckKind, boolean>> {
  const value = await kvGet<Record<string, unknown>>(ACKS)
  return { local: value?.local === true, server: value?.server === true }
}

export async function saveAck(kind: AckKind): Promise<void> {
  const acks = await loadAcks()
  await kvSet(ACKS, { ...acks, [kind]: true })
}

/** "Forget this server": the token, the local agents and the accepted warnings. */
export async function forgetServer(): Promise<void> {
  sessionStore().removeItem(TOKEN)
  await kvClear()
}

export function newLocalId(): string {
  return `la_${crypto.randomUUID()}`
}
