import type { About } from "../api/client"

/** The server's version and a link to its source code (AGPL-3.0, section 13), from `GET /v1/health`. */
export function SourceFooter({ about }: { about: About }) {
  return (
    <footer class="page source-footer muted">
      wristcall{about.version !== null ? ` ${about.version}` : ""} ·{" "}
      <a href={about.source} target="_blank" rel="noopener noreferrer">
        Source code
      </a>
    </footer>
  )
}
