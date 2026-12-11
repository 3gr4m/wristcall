import { ICONS, resolvedColor, resolvedIcon } from "./appearance"

/** Control glyphs (24 x 24, stroked). */
const GLYPHS: Record<string, string[]> = {
  mic: ICONS.mic!,
  micOff: ["M9 9v3a3 3 0 0 0 5.1 2.1M15 9.3V6a3 3 0 0 0-5.7-1.3", "M19 11a7 7 0 0 1-1.2 3.9M5 11a7 7 0 0 0 10.4 6.1M12 18v3M3 3l18 18"],
  hangUp: ["M3 13.5c5-4.7 13-4.7 18 0l-2.3 2.6-3.6-1.4-.3-2.5a10 10 0 0 0-5.6 0l-.3 2.5-3.6 1.4z"],
  send: ["M22 2L11 13", "M22 2l-7 20-4-9-9-4z"],
}

function Svg({ paths }: { paths: string[] }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" focusable="false" aria-hidden="true">
      {paths.map((d, i) => (
        <path key={i} d={d} />
      ))}
    </svg>
  )
}

export function Glyph({ name }: { name: keyof typeof GLYPHS }) {
  return <Svg paths={GLYPHS[name]!} />
}

/** An agent's icon on its color; unknown names fall back to the default icon and color. */
export function AgentIcon({ icon, color, size }: { icon: string | null | undefined; color: string | null | undefined; size?: "lg" }) {
  return (
    <span class={`agent-icon agent-${resolvedColor(color)}${size === "lg" ? " lg" : ""}`} aria-hidden="true">
      <Svg paths={ICONS[resolvedIcon(icon)]!} />
    </span>
  )
}
