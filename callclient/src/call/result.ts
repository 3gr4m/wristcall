import { ApiError, type CallRecord } from "../api/client"

export const POLL_INTERVAL_MS = 1500
export const POLL_DEADLINE_MS = 180_000

/** Statuses after which the server does nothing more with the call. */
export function isFinal(status: string): boolean {
  return status === "delivered" || status === "failed" || status === "empty"
}

export type PollOutcome =
  | { kind: "final"; call: CallRecord }
  /** 404 (or a refused result token): unknown or expired. */
  | { kind: "unknown" }
  /** The deadline came while the call was still being processed. */
  | { kind: "timeout"; last: CallRecord | null }
  | { kind: "cancelled" }

export interface PollDeps {
  fetchCall: () => Promise<CallRecord>
  sleep?: (ms: number) => Promise<void>
  now?: () => number
  isCancelled?: () => boolean
  onUpdate?: (call: CallRecord) => void
  intervalMs?: number
  deadlineMs?: number
}

/**
 * Polls a one-way call's record every 1.5 s until its status is final, for at most 3 minutes. A 404 (or 401/403) ends it
 * as unknown; any other failure (the network, a 5xx) is tried again until the deadline.
 */
export async function pollResult(deps: PollDeps): Promise<PollOutcome> {
  const sleep = deps.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)))
  const now = deps.now ?? Date.now
  const interval = deps.intervalMs ?? POLL_INTERVAL_MS
  const deadline = now() + (deps.deadlineMs ?? POLL_DEADLINE_MS)
  let last: CallRecord | null = null
  for (;;) {
    if (deps.isCancelled?.() === true) return { kind: "cancelled" }
    try {
      const call = await deps.fetchCall()
      last = call
      deps.onUpdate?.(call)
      if (isFinal(call.status)) return { kind: "final", call }
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 401 || error.status === 403)) return { kind: "unknown" }
    }
    if (now() + interval > deadline) return { kind: "timeout", last }
    await sleep(interval)
  }
}
