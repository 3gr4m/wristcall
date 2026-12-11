import { useState } from "preact/hooks"
import type { Provider } from "../api/client"
import { isOneWay, type CallType } from "../call/protocol"
import {
  bodyFromForm,
  CALL_TYPES,
  customTypeFor,
  providerKindFor,
  SLUG,
  type AgentBodyResult,
  type AgentForm,
  type EndpointForm,
  type EndpointRole,
} from "../models/agentForm"
import { COLORS, ICON_NAMES } from "./appearance"
import { requestErrorText } from "./errors"

const ROLE_TITLE: Record<EndpointRole, string> = { stt: "Speech to text", action: "Answers", tts: "Voice" }
const CALL_TYPE_LABEL: Record<CallType, string> = { conversation: "Conversation", "one-shot": "One shot (record, then send)", monologue: "Monologue (record, then send)" }

function EndpointFields({
  role,
  callType,
  value,
  providers,
  onChange,
}: {
  role: EndpointRole
  callType: CallType
  value: EndpointForm
  providers: Provider[]
  onChange(next: EndpointForm): void
}) {
  const kind = providerKindFor(role, callType)
  const named = providers.filter((p) => p.kind === kind)
  const type = customTypeFor(role, callType)
  const set = (patch: Partial<EndpointForm>) => onChange({ ...value, ...patch })
  const choice = value.mode === "provider" ? `p:${value.provider}` : "custom"
  return (
    <fieldset class="endpoint">
      <legend>{ROLE_TITLE[role]}</legend>
      <label class="field">
        <span>Source</span>
        <select
          value={choice}
          onChange={(e) => {
            const v = e.currentTarget.value
            if (v === "custom") set({ mode: "custom", provider: "" })
            else set({ mode: "provider", provider: v.slice(2) })
          }}
        >
          {named.map((p) => (
            <option key={p.name} value={`p:${p.name}`}>
              {`Server provider: ${p.name}`}
            </option>
          ))}
          {value.mode === "provider" && !named.some((p) => p.name === value.provider) ? <option value={choice}>{`Server provider: ${value.provider}`}</option> : null}
          <option value="custom">Custom endpoint</option>
        </select>
      </label>
      {value.mode === "custom" && type === "webhook" ? (
        <>
          <label class="field">
            <span>URL (https)</span>
            <input type="url" autocomplete="off" value={value.url} onInput={(e) => set({ url: e.currentTarget.value })} />
          </label>
          <label class="field">
            <span>Headers (one per line, Name: value)</span>
            <textarea rows={3} spellcheck={false} value={value.headers} onInput={(e) => set({ headers: e.currentTarget.value })} />
          </label>
        </>
      ) : null}
      {value.mode === "custom" && type !== "webhook" ? (
        <>
          <label class="field">
            <span>Base URL (https)</span>
            <input type="url" autocomplete="off" value={value.base_url} onInput={(e) => set({ base_url: e.currentTarget.value })} />
          </label>
          <label class="field">
            <span>Model</span>
            <input type="text" autocomplete="off" spellcheck={false} value={value.model} onInput={(e) => set({ model: e.currentTarget.value })} />
          </label>
          {type === "openai_tts" ? (
            <label class="field">
              <span>Voice</span>
              <input type="text" autocomplete="off" spellcheck={false} value={value.voice} onInput={(e) => set({ voice: e.currentTarget.value })} />
            </label>
          ) : null}
          <label class="field">
            <span>API key</span>
            <input type="password" autocomplete="off" spellcheck={false} value={value.api_key} onInput={(e) => set({ api_key: e.currentTarget.value })} />
          </label>
        </>
      ) : null}
    </fieldset>
  )
}

export interface AgentEditorProps {
  title: string
  initial: AgentForm
  providers: Provider[]
  /** A server agent: its slug (editable for a new one). Absent for a local agent. */
  slug?: { value: string; editable: boolean }
  /** An agent of the server's configuration: shown, not editable. */
  readOnly?: boolean
  onSave(body: AgentBodyResult, slug: string): Promise<void>
  onCancel(): void
}

/** The form of an agent, for a local agent and for a server agent alike. */
export function AgentEditor({ title, initial, providers, slug, readOnly, onSave, onCancel }: AgentEditorProps) {
  const [form, setForm] = useState<AgentForm>(initial)
  const [slugValue, setSlugValue] = useState(slug?.value ?? "")
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const set = (patch: Partial<AgentForm>) => setForm((current) => ({ ...current, ...patch }))
  const oneWay = isOneWay(form.call_type)

  function changeType(callType: CallType) {
    // The answer's endpoint differs by type (chat or webhook): the fields start over, the rest stays.
    const resetAction = isOneWay(callType) !== isOneWay(form.call_type)
    setForm((current) => ({
      ...current,
      call_type: callType,
      action: resetAction ? { ...current.action, mode: "custom", provider: "", type: customTypeFor("action", callType), extra: {} } : current.action,
    }))
  }

  async function submit(event: Event) {
    event.preventDefault()
    setError(null)
    let body: AgentBodyResult
    try {
      if (slug?.editable && !SLUG.test(slugValue)) throw new Error("The id may use lowercase letters, digits and dash (up to 32 characters), starting with a letter or digit.")
      body = bodyFromForm(form)
    } catch (e) {
      setError(e instanceof Error ? e.message : "The form is not valid.")
      return
    }
    setSaving(true)
    try {
      await onSave(body, slugValue)
    } catch (e) {
      setError(requestErrorText(e))
      setSaving(false)
    }
  }

  return (
    <main class="page">
      <h1>{title}</h1>
      <form onSubmit={(e) => void submit(e)}>
        <fieldset disabled={readOnly === true || saving} class="plain">
          {slug !== undefined ? (
            <label class="field">
              <span>Id</span>
              <input type="text" autocomplete="off" spellcheck={false} disabled={!slug.editable} value={slugValue} onInput={(e) => setSlugValue(e.currentTarget.value)} />
            </label>
          ) : null}
          <label class="field">
            <span>Name</span>
            <input type="text" autocomplete="off" value={form.display_name} onInput={(e) => set({ display_name: e.currentTarget.value })} />
          </label>
          <div class="grid2">
            <label class="field">
              <span>Icon</span>
              <select value={form.icon} onChange={(e) => set({ icon: e.currentTarget.value })}>
                {ICON_NAMES.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label class="field">
              <span>Color</span>
              <select value={form.color} onChange={(e) => set({ color: e.currentTarget.value })}>
                {COLORS.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label class="field">
            <span>Type</span>
            <select value={form.call_type} onChange={(e) => changeType(e.currentTarget.value as CallType)}>
              {CALL_TYPES.map((t) => (
                <option key={t} value={t}>
                  {CALL_TYPE_LABEL[t]}
                </option>
              ))}
            </select>
          </label>
          <label class="field">
            <span>Language (for example en)</span>
            <input type="text" autocomplete="off" spellcheck={false} value={form.language} onInput={(e) => set({ language: e.currentTarget.value })} />
          </label>
          {!oneWay ? (
            <>
              <label class="field">
                <span>When your turn ends</span>
                <select value={form.turn_end} onChange={(e) => set({ turn_end: e.currentTarget.value === "manual" ? "manual" : "auto" })}>
                  <option value="auto">Automatically, when you stop talking</option>
                  <option value="manual">When you press Mute</option>
                </select>
              </label>
              <label class="field">
                <span>System prompt</span>
                <textarea rows={4} value={form.system_prompt} onInput={(e) => set({ system_prompt: e.currentTarget.value })} />
              </label>
            </>
          ) : null}
          <label class="field">
            <span>Fallback message (spoken or shown when something fails)</span>
            <input type="text" autocomplete="off" value={form.fallback_message} onInput={(e) => set({ fallback_message: e.currentTarget.value })} />
          </label>
          <EndpointFields role="stt" callType={form.call_type} value={form.stt} providers={providers} onChange={(stt) => set({ stt })} />
          <EndpointFields role="action" callType={form.call_type} value={form.action} providers={providers} onChange={(action) => set({ action })} />
          {!oneWay ? <EndpointFields role="tts" callType={form.call_type} value={form.tts} providers={providers} onChange={(tts) => set({ tts })} /> : null}
          {!oneWay ? (
            <fieldset class="endpoint">
              <legend>Filler</legend>
              <label class="check">
                <input type="checkbox" checked={form.filler_on} onChange={(e) => set({ filler_on: e.currentTarget.checked })} />
                <span>Say something while the answer takes long</span>
              </label>
              {form.filler_on ? (
                <>
                  <label class="field">
                    <span>After (seconds)</span>
                    <input type="number" min="0.5" step="0.5" value={form.filler_after_s} onInput={(e) => set({ filler_after_s: e.currentTarget.value })} />
                  </label>
                  <label class="field">
                    <span>Text</span>
                    <input type="text" autocomplete="off" value={form.filler_text} onInput={(e) => set({ filler_text: e.currentTarget.value })} />
                  </label>
                </>
              ) : null}
            </fieldset>
          ) : null}
          <fieldset class="endpoint">
            <legend>Callback</legend>
            <label class="check">
              <input type="checkbox" checked={form.callback_on} onChange={(e) => set({ callback_on: e.currentTarget.checked })} />
              <span>Send the call's result to a URL</span>
            </label>
            {form.callback_on ? (
              <>
                <label class="field">
                  <span>URL (https)</span>
                  <input type="url" autocomplete="off" value={form.callback_url} onInput={(e) => set({ callback_url: e.currentTarget.value })} />
                </label>
                <label class="field">
                  <span>Headers (one per line, Name: value)</span>
                  <textarea rows={3} spellcheck={false} value={form.callback_headers} onInput={(e) => set({ callback_headers: e.currentTarget.value })} />
                </label>
              </>
            ) : null}
          </fieldset>
          <label class="field">
            <span>Advanced settings (JSON: vad, timeouts, speech, ...)</span>
            <textarea rows={5} spellcheck={false} value={form.advanced} onInput={(e) => set({ advanced: e.currentTarget.value })} />
          </label>
        </fieldset>
        {error !== null ? (
          <p class="error" role="alert">
            {error}
          </p>
        ) : null}
        {readOnly === true ? <p class="notice">This agent comes from the server's configuration and cannot be changed here.</p> : null}
        <div class="row">
          <button type="button" onClick={onCancel}>
            {readOnly === true ? "Back" : "Cancel"}
          </button>
          {readOnly !== true ? (
            <button type="submit" class="primary" disabled={saving}>
              Save
            </button>
          ) : null}
        </div>
      </form>
    </main>
  )
}
