/**
 * Whether a pairing code or a token may be sent from this page. A secure context (HTTPS) always may. Without one,
 * only a loopback host (the traffic never leaves the machine) or a tailnet address (WireGuard encrypts it) may;
 * anywhere else the code or token would travel in clear text.
 */
export function canSendSecrets(hostname: string, secureContext: boolean): boolean {
  return secureContext || isLoopbackHost(hostname) || isTailnetHost(hostname)
}

function ipv4(host: string): number[] | null {
  const parts = host.split(".")
  if (parts.length !== 4 || !parts.every((p) => /^\d{1,3}$/.test(p))) return null
  const octets = parts.map(Number)
  return octets.every((o) => o <= 255) ? octets : null
}

function bare(hostname: string): string {
  const host = hostname.trim().toLowerCase().replace(/\.$/, "")
  return host.startsWith("[") && host.endsWith("]") ? host.slice(1, -1) : host
}

export function isLoopbackHost(hostname: string): boolean {
  const host = bare(hostname)
  if (host === "localhost" || host.endsWith(".localhost") || host === "::1") return true
  return ipv4(host)?.[0] === 127
}

/** A tailnet address: IPv4 in 100.64.0.0/10 (Tailscale's CGNAT range), or a MagicDNS name under `.ts.net`. */
export function isTailnetHost(hostname: string): boolean {
  const host = bare(hostname)
  if (host.endsWith(".ts.net")) return true
  const [first, second] = ipv4(host) ?? []
  return first === 100 && second !== undefined && (second & 0xc0) === 64
}

export const INSECURE_PAGE =
  "This page is not on a secure (HTTPS) connection, so a pairing code or token would travel in clear text. Open this server's https:// address to pair."
