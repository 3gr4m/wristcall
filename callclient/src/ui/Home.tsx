import { useState } from "preact/hooks"
import type { AgentSummary } from "../api/client"
import type { CallType } from "../call/protocol"
import type { LocalAgent } from "../store/store"
import { AgentIcon } from "./Icons"

const TYPE_LABEL: Record<CallType, string> = { conversation: "Conversation", "one-shot": "One shot", monologue: "Monologue" }

export interface HomeProps {
  agents: AgentSummary[]
  localAgents: LocalAgent[]
  admin: boolean
  loading: boolean
  error: string | null
  onCallServer(agent: AgentSummary): void
  onCallLocal(agent: LocalAgent): void
  onNewLocal(): void
  onEditLocal(agent: LocalAgent): void
  onDeleteLocal(agent: LocalAgent): void
  onNewServer(): void
  onOpenServer(agent: AgentSummary): void
  onDeleteServer(agent: AgentSummary): void
  onReload(): void
  onForget(): void
}

function Row({ icon, color, name, type, children }: { icon: string; color: string; name: string; type: CallType; children: preact.ComponentChildren }) {
  return (
    <li class="agent-row">
      <AgentIcon icon={icon} color={color} />
      <span class="agent-text">
        <span class="agent-name">{name}</span>
        <span class="agent-type">{TYPE_LABEL[type]}</span>
      </span>
      <span class="agent-actions">{children}</span>
    </li>
  )
}

export function Home(props: HomeProps) {
  const [confirmForget, setConfirmForget] = useState(false)
  return (
    <main class="page">
      <header class="bar">
        <h1>wristcall</h1>
        {confirmForget ? (
          <span class="row">
            <span>Forget this server and your local agents?</span>
            <button type="button" class="danger" onClick={props.onForget}>
              Forget
            </button>
            <button type="button" onClick={() => setConfirmForget(false)}>
              Keep
            </button>
          </span>
        ) : (
          <button type="button" onClick={() => setConfirmForget(true)}>
            Forget this server
          </button>
        )}
      </header>
      {props.error !== null ? (
        <p class="error" role="alert">
          {props.error}{" "}
          <button type="button" onClick={props.onReload}>
            Try again
          </button>
        </p>
      ) : null}
      <section aria-labelledby="server-agents">
        <h2 id="server-agents">Agents on this server</h2>
        {props.loading ? <p role="status">Loading…</p> : null}
        {!props.loading && props.agents.length === 0 && props.error === null ? <p class="muted">The server has no agents yet.</p> : null}
        <ul class="list">
          {props.agents.map((agent) => (
            <Row key={agent.slug} icon={agent.icon} color={agent.color} name={agent.display_name} type={agent.call_type}>
              <button type="button" class="primary" onClick={() => props.onCallServer(agent)} aria-label={`Call ${agent.display_name}`}>
                Call
              </button>
            </Row>
          ))}
        </ul>
      </section>
      <section aria-labelledby="local-agents">
        <h2 id="local-agents">My agents (kept in this browser)</h2>
        {props.localAgents.length === 0 ? <p class="muted">None yet.</p> : null}
        <ul class="list">
          {props.localAgents.map((agent) => (
            <Row key={agent.id} icon={agent.icon} color={agent.color} name={agent.display_name} type={agent.call_type}>
              <button type="button" class="primary" onClick={() => props.onCallLocal(agent)} aria-label={`Call ${agent.display_name}`}>
                Call
              </button>
              <button type="button" onClick={() => props.onEditLocal(agent)} aria-label={`Edit ${agent.display_name}`}>
                Edit
              </button>
              <button type="button" onClick={() => props.onDeleteLocal(agent)} aria-label={`Delete ${agent.display_name}`}>
                Delete
              </button>
            </Row>
          ))}
        </ul>
        <button type="button" onClick={props.onNewLocal}>
          Add an agent
        </button>
      </section>
      {props.admin ? (
        <section aria-labelledby="admin-agents">
          <h2 id="admin-agents">Manage the server's agents</h2>
          <ul class="list">
            {props.agents.map((agent) => (
              <Row key={agent.slug} icon={agent.icon} color={agent.color} name={agent.display_name} type={agent.call_type}>
                <button type="button" onClick={() => props.onOpenServer(agent)} aria-label={`Open ${agent.display_name}`}>
                  Open
                </button>
                <button type="button" onClick={() => props.onDeleteServer(agent)} aria-label={`Delete ${agent.display_name}`}>
                  Delete
                </button>
              </Row>
            ))}
          </ul>
          <p class="muted">Agents from the server's configuration open read-only and cannot be deleted.</p>
          <button type="button" onClick={props.onNewServer}>
            Add a server agent
          </button>
        </section>
      ) : null}
    </main>
  )
}
