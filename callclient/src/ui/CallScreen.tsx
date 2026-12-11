import { useEffect, useLayoutEffect, useRef } from "preact/hooks"
import type { CallModel } from "../models/call"
import { MANUAL_HINT } from "../call/texts"
import { resolvedColor } from "./appearance"
import { AgentIcon, Glyph } from "./Icons"
import { useModel } from "./useModel"

const FOLLOW_SLACK = 32

/** What was said, as text bubbles, newest at the bottom. */
function Transcript({ model }: { model: CallModel }) {
  const { lines } = model.state
  const list = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  useLayoutEffect(() => {
    const el = list.current
    if (el !== null && following.current) el.scrollTop = el.scrollHeight
  }, [lines.length])
  return (
    <div
      ref={list}
      class="transcript"
      role="log"
      aria-live="polite"
      aria-relevant="additions"
      aria-label="Transcript"
      tabIndex={0}
      onScroll={(event) => {
        const el = event.currentTarget
        following.current = el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_SLACK
      }}
    >
      {lines.map((line) => (
        <p key={line.id} class={`bubble ${line.role}`}>
          <span class="visually-hidden">{line.role === "user" ? "You: " : `${model.target.name}: `}</span>
          {line.text}
        </p>
      ))}
    </div>
  )
}

function Round({ label, glyph, onClick, pressed, danger }: { label: string; glyph: "mic" | "micOff" | "hangUp" | "send"; onClick(): void; pressed?: boolean; danger?: boolean }) {
  return (
    <div class="control">
      <button type="button" class={`round${danger ? " danger" : ""}${pressed ? " on" : ""}`} aria-label={label} aria-pressed={pressed} onClick={onClick}>
        <Glyph name={glyph} />
      </button>
      <span class="control-label" aria-hidden="true">
        {label}
      </span>
    </div>
  )
}

/** The call: the agent, what is happening, the transcript, Mute and End (Send for a one-way agent), and a one-way result. */
export function CallScreen({ model, onDone }: { model: CallModel; onDone(): void }) {
  const state = useModel(model)
  const done = useRef<HTMLButtonElement>(null)
  const { target } = model
  const finished = state.phase === "ended" || state.phase === "result"
  useEffect(() => {
    if (finished) done.current?.focus()
  }, [finished])
  const color = resolvedColor(target.color)
  const showTranscript = state.lines.length > 0
  return (
    <div class={`call agent-${color}`} role="dialog" aria-modal="true" aria-label={`Call with ${target.name}`}>
      <div class={`call-head${showTranscript ? " compact" : ""}`}>
        <AgentIcon icon={target.icon} color={target.color} size="lg" />
        <h1>{target.name}</h1>
        <div class="call-status" role="status" aria-live="polite">
          {state.phase === "starting" || state.phase === "live" ? <p>{state.activity}</p> : null}
          {state.phase === "result" && state.result !== null ? (
            <div class={`result tone-${state.result.tone}`}>
              <p class="headline">{state.result.headline}</p>
              {state.result.detail !== null ? <p class="detail">{state.result.detail}</p> : null}
            </div>
          ) : null}
          {state.message !== null ? <p class="message">{state.message}</p> : null}
          {state.phase === "live" && state.manual ? <p class="detail">{MANUAL_HINT}</p> : null}
        </div>
      </div>
      {showTranscript ? <Transcript model={model} /> : <div class="spacer" />}
      <div class="foot">
        {state.phase === "live" ? (
          <div class="controls">
            <Round label={state.muted ? "Unmute" : "Mute"} glyph={state.muted ? "micOff" : "mic"} pressed={state.muted} onClick={() => model.setMuted(!state.muted)} />
            <Round label={state.oneWay ? "Send" : "End"} glyph={state.oneWay ? "send" : "hangUp"} danger onClick={() => model.end()} />
          </div>
        ) : null}
        {state.phase === "starting" ? (
          <button type="button" class="wide" onClick={() => model.end()}>
            Cancel
          </button>
        ) : null}
        {finished ? (
          <div class="controls wide-row">
            {state.phase === "result" && state.result?.tone === "timeout" ? (
              <button type="button" class="wide" onClick={() => void model.checkAgain()}>
                Check again
              </button>
            ) : null}
            <button ref={done} type="button" class="wide primary" onClick={onDone}>
              Done
            </button>
          </div>
        ) : null}
      </div>
    </div>
  )
}
