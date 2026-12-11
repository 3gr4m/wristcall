import { useEffect, useRef } from "preact/hooks"

export type WarningKind = "local" | "server"

export const WARNING_TEXT: Record<WarningKind, string> = {
  local:
    "The owner of this server can see this agent's address and key, and what you say. Prefer a virtual key with a spending limit (for example a LiteLLM virtual key).",
  server: "This agent belongs to the owner of this server: they can see what you say.",
}

/** The warning shown once per server before the first call of each kind. */
export function Warning({ kind, onAccept, onCancel }: { kind: WarningKind; onAccept(): void; onCancel(): void }) {
  const button = useRef<HTMLButtonElement>(null)
  useEffect(() => button.current?.focus(), [])
  return (
    <div class="overlay" role="alertdialog" aria-modal="true" aria-labelledby="warning-title" aria-describedby="warning-text">
      <div class="dialog">
        <h2 id="warning-title">Before you call</h2>
        <p id="warning-text">{WARNING_TEXT[kind]}</p>
        <div class="row">
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
          <button ref={button} type="button" class="primary" onClick={onAccept}>
            I understand
          </button>
        </div>
      </div>
    </div>
  )
}
