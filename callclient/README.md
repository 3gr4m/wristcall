# wristcall call client

A small PWA that makes calls to a wristcall open-source server (protocol v2). The server serves it from its own
origin, so the app only talks to that origin: relative URLs, and a WebSocket URL derived from `location`.

It can pair with the server (a code, a `#pair=CODE` link, or a pasted token), list the server's agents, keep the user's
own agents in the browser (IndexedDB), call either kind, show a transcript, and for one-way agents (`one-shot`,
`monologue`) show the result after hang up. A server admin can also manage the server's agents from it.

## Self-contained on purpose

`src/call/` (the audio worklets, `pcm.ts`, `jitter.ts`, `audio.ts`, `session.ts` and their tests), the icons and some
text helpers are this app's own copies, adapted to protocol v2: the app imports nothing outside this directory. Keep
it that way.

## Develop

```sh
npm ci --ignore-scripts
npm run dev          # http://localhost:5173, /v1 (HTTP and WebSocket) proxied to http://127.0.0.1:8080
npm run typecheck
npm test
```

## Build

```sh
npm run build -- --outDir /some/dir --emptyOutDir   # default outDir: dist
```

One `vite build` makes the whole static app: `index.html`, `assets/` (JS, CSS, the two worklets), `manifest.webmanifest`,
`icons/` and `sw.js` (emitted by `scripts/swPlugin.ts`, with the shell file list and a cache name that changes with every
build).

The server must serve `/` (and `/index.html`), `/assets/*`, `/sw.js`, `/manifest.webmanifest` and `/icons/*` from that
directory, and `/sw.js` must be served from the root (scope `/`).

## Security notes

- A paired token lives in IndexedDB (no `localStorage`, no cookies). An admin token (the server says so in
  `GET /v1/agents`) is kept in `sessionStorage` only, gone when the browser session ends, unless "Remember on this
  device" is ticked: then it is kept in IndexedDB for 7 days. Requests carry the token as `Authorization: Bearer`, with
  `credentials: "omit"`; the WebSocket carries it in the `wristcall.bearer.<token>` subprotocol.
- Pairing (a code or a pasted token) is refused on a page that is not a secure context, unless its host is loopback or a
  tailnet address (`100.64.0.0/10`, `*.ts.net`).
- A pairing code from `#pair=CODE` is read and removed with `history.replaceState` before anything else runs, and is
  never stored. If this browser already has a token, the app asks before replacing it; declined, the code is not used.
  "Forget this server" clears the token (in both places), the local agents and the accepted warnings.
- A one-way call's `call_id` and `result_token` stay in memory.
- The app works under a strict CSP (`default-src 'self'`, no inline script or style, `connect-src 'self'`). There is no
  `innerHTML`, `dangerouslySetInnerHTML` or `eval`; every string from the server (names, transcripts, errors) is
  rendered as text, and `icon` and `color` go through allowlists (`src/ui/appearance.ts`).
- The service worker precaches the app shell only and never touches `/v1/*`. When a new one takes over, an open tab reloads (after
  the call, if one is in progress) so it never asks for files of an older build.
- A local agent's address and key are sent to the server inline with each call, so the server's owner can see them. The
  app warns about this once; prefer a virtual key with a spending limit.
