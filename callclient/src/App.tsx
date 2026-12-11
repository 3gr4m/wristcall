// SPDX-License-Identifier: AGPL-3.0-only
import { useEffect, useRef, useState } from "preact/hooks"
import { Api, ApiError, DEFAULT_SOURCE_URL, type About, type AgentDetail, type AgentSummary, type Provider } from "./api/client"
import { browserAudio } from "./call/audio"
import { CallModel, type CallTarget } from "./models/call"
import { emptyForm, formFromAgent, inlineAgent, type AgentForm } from "./models/agentForm"
import { canSendSecrets, INSECURE_PAGE } from "./lib/transport"
import { clearToken, deleteLocalAgent, forgetServer, keepAdminTokenForSession, loadAcks, loadLocalAgents, loadToken, newLocalId, saveAck, saveLocalAgent, saveToken, type AckKind, type LocalAgent, type TokenKeep } from "./store/store"
import { AgentEditor } from "./ui/AgentEditor"
import { CallScreen } from "./ui/CallScreen"
import { requestErrorText, isUnauthorized } from "./ui/errors"
import { Home } from "./ui/Home"
import { PairScreen, pairErrorText } from "./ui/PairScreen"
import { SourceFooter } from "./ui/SourceFooter"
import { Warning } from "./ui/Warning"

type Screen =
  | { name: "boot" }
  | { name: "pair" }
  | { name: "home" }
  | { name: "editLocal"; agent: LocalAgent | null }
  | { name: "editServer"; detail: AgentDetail | null }

interface PendingCall {
  kind: AckKind
  target: CallTarget
}

function summaryTarget(agent: AgentSummary): CallTarget {
  return { agent: { shared: agent.slug }, name: agent.display_name, icon: agent.icon, color: agent.color, callType: agent.call_type, turnEnd: agent.turn_end }
}

function localTarget(agent: LocalAgent): CallTarget {
  const turnEnd = agent.spec.turn_end === "manual" ? "manual" : "auto"
  return { agent: inlineAgent(agent), name: agent.display_name, icon: agent.icon, color: agent.color, callType: agent.call_type, turnEnd }
}

/** Whether this page may send a pairing code or a token (see `canSendSecrets`). */
function pageCanPair(): boolean {
  return canSendSecrets(location.hostname, typeof isSecureContext === "undefined" || isSecureContext)
}

export interface AppProps {
  /** A pairing code taken from the address before anything rendered (never stored). */
  initialCode: string | null
  api?: Api
  /** Whether a code or token may be sent from this page. By default, from the page's address and secure context. */
  canPair?: boolean
  /** Told when a call starts (true) and ends (false). */
  onCallActive?(active: boolean): void
}

export function App({ initialCode, api = new Api(), canPair = pageCanPair(), onCallActive }: AppProps) {
  const [screen, setScreen] = useState<Screen>({ name: "boot" })
  const [token, setToken] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [pairing, setPairing] = useState(false)
  const [agents, setAgents] = useState<AgentSummary[]>([])
  const [admin, setAdmin] = useState(false)
  const [providers, setProviders] = useState<Provider[]>([])
  const [localAgents, setLocalAgents] = useState<LocalAgent[]>([])
  const [loading, setLoading] = useState(false)
  const [homeError, setHomeError] = useState<string | null>(null)
  const [pending, setPending] = useState<PendingCall | null>(null)
  const [call, setCall] = useState<CallModel | null>(null)
  const [about, setAbout] = useState<About>({ version: null, source: DEFAULT_SOURCE_URL })
  const started = useRef(false)
  // Kept in memory so a tap can start a call at once (the audio context must be made inside the tap).
  const acks = useRef<Record<AckKind, boolean>>({ local: false, server: false })

  async function adopt(newToken: string, keep: TokenKeep | null = "device"): Promise<void> {
    // `null`: the token is already kept where it should be.
    if (keep !== null) await saveToken(newToken, keep)
    setToken(newToken)
    setScreen({ name: "home" })
    await refresh(newToken)
  }

  async function refresh(current: string): Promise<void> {
    setLoading(true)
    setHomeError(null)
    try {
      setLocalAgents(await loadLocalAgents().catch(() => []))
      acks.current = await loadAcks().catch(() => ({ local: false, server: false }))
      const list = await api.agents(current)
      setAgents(list.agents)
      setAdmin(list.admin)
      if (list.admin) await keepAdminTokenForSession(current).catch(() => {})
      api
        .providers(current)
        .then(setProviders)
        .catch(() => setProviders([]))
    } catch (error) {
      if (isUnauthorized(error)) await signedOut("The server no longer accepts this browser. Pair it again.")
      else setHomeError(requestErrorText(error))
    } finally {
      setLoading(false)
    }
  }

  async function signedOut(message: string | null): Promise<void> {
    await clearToken().catch(() => {})
    setToken(null)
    setAgents([])
    setNotice(message)
    setScreen({ name: "pair" })
  }

  /** Exchanges a pairing code (typed, or from the link). Returns an error text, or null on success. */
  async function pairWithCode(code: string): Promise<string | null> {
    if (!canPair) return INSECURE_PAGE
    try {
      const { token: fresh } = await api.pair(code)
      await adopt(fresh)
      return null
    } catch (error) {
      return pairErrorText(error)
    }
  }

  /** An admin token is kept for this session only, unless `remember` (then on this device, for a limited time). */
  async function pairWithToken(value: string, remember: boolean): Promise<string | null> {
    if (!canPair) return INSECURE_PAGE
    const candidate = value.trim()
    let isAdmin: boolean
    try {
      isAdmin = (await api.agents(candidate)).admin
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) return "The server did not accept that token."
      return requestErrorText(error)
    }
    await adopt(candidate, isAdmin ? (remember ? "remember" : "session") : "device")
    return null
  }

  useEffect(() => {
    if (started.current) return
    started.current = true
    void (async () => {
      const stored = await loadToken().catch(() => null)
      if (initialCode !== null && !canPair) {
        // The code is not sent (nor used up): it would travel in clear text.
        setNotice(INSECURE_PAGE)
        if (stored !== null) await adopt(stored, null)
        else setScreen({ name: "pair" })
        return
      }
      if (initialCode !== null && stored !== null && !confirm("This browser is already paired with this server. Replace the saved token with a new one from this pairing link?")) {
        // Declined: the code is not sent, so it stays unused.
        await adopt(stored, null)
        return
      }
      if (initialCode !== null) {
        setPairing(true)
        setScreen({ name: "pair" })
        const failure = await pairWithCode(initialCode)
        setPairing(false)
        if (failure === null) return
        if (stored !== null) {
          setNotice(`${failure} You are still paired with the previous token.`)
          await adopt(stored, null)
          return
        }
        setNotice(failure)
        return
      }
      if (stored !== null) await adopt(stored, null)
      else setScreen({ name: "pair" })
    })()
  }, [])

  // Nothing secret goes out: the health check takes no credential. Unreachable: the project's repository stays.
  useEffect(() => {
    api
      .about()
      .then(setAbout)
      .catch(() => {})
  }, [])

  useEffect(() => onCallActive?.(call !== null), [call])

  // The call starts inside the tap, so the audio context can be made and resumed there.
  function startCall(target: CallTarget): void {
    if (token === null) return
    const model = new CallModel({ token, api, audio: browserAudio }, target)
    setCall(model)
    model.start()
  }

  function requestCall(kind: AckKind, target: CallTarget): void {
    if (acks.current[kind]) startCall(target)
    else setPending({ kind, target })
  }

  function finishCall(): void {
    const model = call
    setCall(null)
    if (model === null) return
    const refused = model.state.unauthorized
    model.dispose()
    if (refused) void signedOut("The server no longer accepts this browser. Pair it again.")
  }

  async function openServerAgent(summary: AgentSummary): Promise<void> {
    if (token === null) return
    try {
      setScreen({ name: "editServer", detail: await api.agent(token, summary.slug) })
    } catch (error) {
      if (isUnauthorized(error)) await signedOut(null)
      else setHomeError(requestErrorText(error))
    }
  }

  async function deleteServerAgent(summary: AgentSummary): Promise<void> {
    if (token === null || !confirm(`Delete "${summary.display_name}" from the server?`)) return
    try {
      await api.deleteAgent(token, summary.slug)
      await refresh(token)
    } catch (error) {
      if (isUnauthorized(error)) await signedOut(null)
      else setHomeError(requestErrorText(error))
    }
  }

  if (call !== null) return <CallScreen model={call} onDone={finishCall} />

  if (screen.name === "boot") return <main class="page narrow"><p role="status">Loading…</p></main>

  if (screen.name === "pair" || token === null)
    return (
      <>
        <PairScreen busy={pairing} notice={notice} blocked={canPair ? null : INSECURE_PAGE} onCode={pairWithCode} onToken={pairWithToken} />
        <SourceFooter about={about} />
      </>
    )

  if (screen.name === "editLocal") {
    const existing = screen.agent
    return (
      <AgentEditor
        title={existing === null ? "Add an agent" : "Edit agent"}
        initial={existing === null ? emptyForm() : formFromAgent(existing)}
        providers={providers}
        onCancel={() => setScreen({ name: "home" })}
        onSave={async (body) => {
          const saved: LocalAgent = { id: existing?.id ?? newLocalId(), ...body }
          setLocalAgents(await saveLocalAgent(saved))
          setScreen({ name: "home" })
        }}
      />
    )
  }

  if (screen.name === "editServer") {
    const detail = screen.detail
    const initial: AgentForm = detail === null ? emptyForm() : formFromAgent(detail)
    return (
      <AgentEditor
        title={detail === null ? "Add a server agent" : detail.source === "config" ? "Server agent (read-only)" : "Edit server agent"}
        initial={initial}
        providers={providers}
        slug={{ value: detail?.slug ?? "", editable: detail === null }}
        readOnly={detail?.source === "config"}
        onCancel={() => setScreen({ name: "home" })}
        onSave={async (body, slug) => {
          try {
            await api.saveAgent(token, slug, body)
          } catch (error) {
            if (isUnauthorized(error)) await signedOut(null)
            throw error
          }
          setScreen({ name: "home" })
          await refresh(token)
        }}
      />
    )
  }

  return (
    <>
      <Home
        agents={agents}
        localAgents={localAgents}
        admin={admin}
        loading={loading}
        error={homeError}
        onCallServer={(agent) => requestCall("server", summaryTarget(agent))}
        onCallLocal={(agent) => requestCall("local", localTarget(agent))}
        onNewLocal={() => setScreen({ name: "editLocal", agent: null })}
        onEditLocal={(agent) => setScreen({ name: "editLocal", agent })}
        onDeleteLocal={(agent) => {
          if (confirm(`Delete "${agent.display_name}" from this browser?`)) void deleteLocalAgent(agent.id).then(setLocalAgents)
        }}
        onNewServer={() => setScreen({ name: "editServer", detail: null })}
        onOpenServer={(agent) => void openServerAgent(agent)}
        onDeleteServer={(agent) => void deleteServerAgent(agent)}
        onReload={() => void refresh(token)}
        onForget={() => {
          void forgetServer()
            .catch(() => {})
            .then(() => {
              setLocalAgents([])
              acks.current = { local: false, server: false }
              return signedOut(null)
            })
        }}
      />
      <SourceFooter about={about} />
      {pending !== null ? (
        <Warning
          kind={pending.kind}
          onCancel={() => setPending(null)}
          onAccept={() => {
            const { kind, target } = pending
            setPending(null)
            acks.current[kind] = true
            startCall(target)
            void saveAck(kind).catch(() => {})
          }}
        />
      ) : null}
    </>
  )
}
