/** Icons and colors come from the server or from a stored agent; only these names are ever drawn. Anything else is the default. */

export const COLORS = ["red", "orange", "yellow", "green", "mint", "teal", "blue", "indigo", "purple", "pink"] as const
export type AgentColor = (typeof COLORS)[number]
export const DEFAULT_COLOR: AgentColor = "blue"

/** The class of a color name: the allowed ones as they are, anything else the default. */
export function resolvedColor(name: string | null | undefined): AgentColor {
  return (COLORS as readonly string[]).includes(name ?? "") ? (name as AgentColor) : DEFAULT_COLOR
}

/** SF Symbol names an agent may carry, each drawn as simple strokes in a 24 x 24 box (bundled, no external files). */
export const ICONS: Record<string, string[]> = {
  waveform: ["M3 12h0M7 8v8M11 4v16M15 7v10M19 10v4"],
  "note.text": ["M6 3h9l4 4v14H6z", "M15 3v4h4M9 12h7M9 16h7"],
  "person.wave.2": ["M10 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z", "M3 20a7 7 0 0 1 14 0", "M18 8a4 4 0 0 1 0 5M20.5 6a7.5 7.5 0 0 1 0 9"],
  "bubble.left": ["M4 5h16v11H9l-5 4z"],
  mic: ["M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z", "M19 11a7 7 0 0 1-14 0M12 18v3"],
  brain: ["M9 4a3 3 0 0 0-3 3 3 3 0 0 0-2 5 3 3 0 0 0 2 5 3 3 0 0 0 6 1V4a3 3 0 0 0-3 0z", "M15 4a3 3 0 0 1 3 3 3 3 0 0 1 2 5 3 3 0 0 1-2 5 3 3 0 0 1-6 1"],
  sparkles: ["M10 4l1.8 4.6L16.5 10l-4.7 1.4L10 16l-1.8-4.6L3.5 10l4.7-1.4z", "M18 14l.9 2.1L21 17l-2.1.9L18 20l-.9-2.1L15 17l2.1-.9z"],
}
export const DEFAULT_ICON = "waveform"

export function resolvedIcon(name: string | null | undefined): string {
  return Object.prototype.hasOwnProperty.call(ICONS, name ?? "") ? (name as string) : DEFAULT_ICON
}

export const ICON_NAMES = Object.keys(ICONS)
