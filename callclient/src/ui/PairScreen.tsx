import { useState } from "preact/hooks"
import { ApiError } from "../api/client"
import { requestErrorText } from "./errors"

export interface PairScreenProps {
  busy: boolean
  notice: string | null
  /** Why pairing is refused on this page (an insecure connection), or null. */
  blocked?: string | null
  onCode(code: string): Promise<string | null>
  /** `remember`: keep an admin token on this device (for a limited time) rather than for this session only. */
  onToken(token: string, remember: boolean): Promise<string | null>
}

/** The first screen: a pairing code (from the owner of the server) or a token to paste. */
export function PairScreen({ busy, notice, blocked = null, onCode, onToken }: PairScreenProps) {
  const [code, setCode] = useState("")
  const [token, setToken] = useState("")
  const [remember, setRemember] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [working, setWorking] = useState(false)
  const disabled = busy || working || blocked !== null

  async function run(task: () => Promise<string | null>) {
    setWorking(true)
    setError(null)
    try {
      setError(await task())
    } finally {
      setWorking(false)
    }
  }

  return (
    <main class="page narrow">
      <h1>wristcall</h1>
      <p class="lead">Pair this browser with a wristcall server to start calling its agents.</p>
      {blocked !== null ? (
        <p class="error" role="alert">
          {blocked}
        </p>
      ) : null}
      {notice !== null && notice !== blocked ? <p class="notice">{notice}</p> : null}
      {busy ? <p role="status">Pairing…</p> : null}
      <form
        class="card"
        onSubmit={(event) => {
          event.preventDefault()
          void run(() => onCode(code))
        }}
      >
        <h2>Pairing code</h2>
        <label class="field">
          <span>Code from the server's owner</span>
          <input type="text" inputMode="text" autocomplete="off" autocapitalize="characters" spellcheck={false} placeholder="K7M2Q-9XR4T" value={code} onInput={(e) => setCode(e.currentTarget.value)} />
        </label>
        <button type="submit" class="primary" disabled={disabled || code.trim() === ""}>
          Pair
        </button>
      </form>
      <form
        class="card"
        onSubmit={(event) => {
          event.preventDefault()
          void run(() => onToken(token, remember))
        }}
      >
        <h2>Or paste a token</h2>
        <label class="field">
          <span>Token (starts with wct_)</span>
          <input type="password" autocomplete="off" spellcheck={false} placeholder="wct_…" value={token} onInput={(e) => setToken(e.currentTarget.value)} />
        </label>
        <label class="check">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.currentTarget.checked)} />
          <span>Remember on this device</span>
        </label>
        <p class="muted">An admin token is forgotten when this browser session ends, unless remembered (then for 7 days).</p>
        <button type="submit" disabled={disabled || token.trim() === ""}>
          Use token
        </button>
      </form>
      {error !== null ? (
        <p class="error" role="alert">
          {error}
        </p>
      ) : null}
    </main>
  )
}

/** The text for a failed pairing code. */
export function pairErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "invalid_code") return "That code is not valid, or it was already used."
    if (error.code === "pairing_disabled" || error.status === 404) return "This server has turned pairing off. Paste a token instead."
  }
  return requestErrorText(error)
}
