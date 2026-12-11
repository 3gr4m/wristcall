# wristcall

Call your AI agents by voice. The **wristcall server** is a call gateway you host: it receives the caller's audio,
transcribes it, asks the agent, and speaks the answer back (or, for one-way agents, sends the transcript to a webhook).
Each stage is an OpenAI-compatible endpoint you choose (OpenAI, Speaches, openedai-speech, LiteLLM, Ollama, vLLM). The
same process serves a small web app (PWA) to make calls from a browser.

The server keeps no accounts, history or devices. A caller brings its agent with each call (or calls an agent of the
server by name), and authenticates with a token: a fixed token from the config, a token paired with a one-time code,
or a single-use call token from a Wristcall Cloud the server is registered in.

| Directory | What | License |
|---|---|---|
| `server/` | the server (Python, FastAPI): protocol 2 | AGPL-3.0 |
| `callclient/` | the web call client the server serves | AGPL-3.0 |
| `common/` | `wristcall-common`: protocol messages, the agent model, token checks | Apache-2.0 |
| `tools/refclient/` | reference client (Mac/Linux, Python) | Apache-2.0 |
| `docs/` | [the protocol](docs/protocol.md), version 2 | Apache-2.0 |

Project site: [wristcall.3gr.am](https://wristcall.3gr.am).

## Install

Requirements: a Linux or macOS machine with Docker Engine 28 or later and Docker Compose, and git. Nothing is built
into an image or published: the compose file uses public base images (by digest) and installs the server from this
clone.

```sh
git clone https://github.com/3gr4m/wristcall.git && cd wristcall
git config gpg.ssh.allowedSignersFile SIGNERS && git verify-tag server-v1.0.0   # signed release (SECURITY.md)
git checkout server-v1.0.0                 # or the latest server-v* tag: run a reviewed release, not main
cp docker-compose.example.yml docker-compose.yml
cp wristcall.example.yaml wristcall.yaml   # git ignores both copies
(umask 077 && touch .env) && ${EDITOR:-vi} .env   # the secrets wristcall.yaml reads with ${VAR}, e.g. OPENAI_API_KEY=...
docker compose up -d
docker compose exec server /opt/venv/bin/wristcall check
```

`docker compose up` runs a volume step and two install services, then the server:

1. `init-volumes` hands the volumes to their owners (`chown`/`chmod` only): the one step that runs as root, with no
   network and three capabilities (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`).
2. `install-py` (python:3.12-slim, uid 10002, no capabilities) makes a virtual environment in a volume. Third-party
   packages, pip itself included, come only from `server/requirements.lock`, every file a wheel checked against its
   hash (`pip install --require-hashes --only-binary :all:`). The two local packages (`common/`, `server/`) are
   installed from the clone with `--no-index --no-deps --no-build-isolation`, and their build backend comes from the
   lock as well. The lock is reinstalled only when it (or Python) changes; the local packages at every run.
3. `install-web` (node:24-slim, user `node`, no capabilities) builds `callclient/` with `npm ci --ignore-scripts` (no
   package runs code while installing) into a volume.
4. `server` runs as uid 10001 with a read-only root file system and venv, no capabilities, `no-new-privileges`, a
   small `noexec` `/tmp` and process and memory limits, listening on port 8080 published on `127.0.0.1` only.

Updating: `git fetch --tags && git checkout <new tag> && docker compose up -d --force-recreate`. `--force-recreate`
matters: a plain `docker compose up -d` runs the installers again but leaves the running server on the old code.

Without Docker (Python 3.12 or later):

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r server/requirements.lock
.venv/bin/pip install --no-index --no-deps --no-build-isolation ./common ./server
.venv/bin/wristcall serve -c wristcall.yaml     # the web app: build callclient/ and pass --web-dir
```

For development, `server/requirements-dev.lock` adds the test tools (same flags), and `-e ./common -e ./server`
installs the local packages editable.

## Expose it

The server listens on `127.0.0.1:8080`. To reach it from your devices, put TLS in front and list the URL in
`server.public_urls` (the first one goes in pairing QR codes):

- **Tailscale** (private to your tailnet): `tailscale serve --bg --https=443 http://127.0.0.1:8080`, then
  `public_urls: [https://<machine>.<tailnet>.ts.net]`.
- **A reverse proxy** (Caddy, Traefik, nginx) on the same machine or network, with a certificate. If the proxy adds the
  client's address in a header, set `server.client_ip_header` and the proxy's addresses in `server.trusted_proxies`
  (the header is ignored from anyone else). Give WebSocket upgrades on `/v1/call` a long timeout, allow request headers
  of at least 8 KiB (call tokens travel in `Sec-WebSocket-Protocol`), and do not log `Authorization` or
  `Sec-WebSocket-Protocol`. Slow clients and oversized headers are the proxy's job on the internet.

Notes: Docker publishes ports past the host's firewall (ufw does not see them), and engines older than 28 let hosts on
the same network reach ports published on `127.0.0.1`. Never run the server with `network_mode: host`. The server warns
at start when it listens outside loopback without an https `public_urls`.

## Get access

- **Pair a device**: `docker compose exec server /opt/venv/bin/wristcall pair --name "My watch"` prints a one-time code
  (valid 10 minutes, at most 15; single use) and a QR code with a link. Open the link (or type the code) in the app;
  it gets a token of its own. `wristcall tokens` lists tokens, `wristcall tokens revoke tk_...` revokes one (its open
  calls end within 15 s).
- **Fixed token**: `wristcall token new --name me [--admin]` prints a token and the line to add under
  `access.tokens` (the config keeps only its SHA-256). Restart to apply. Only `admin: true` tokens edit the server's
  agents in the web app: keep that one for the browser you manage from, not your everyday devices.
- **Wristcall Cloud**: add the server in the Cloud app, then paste the `cloud: {issuer, server_id}` block it shows.

## Agents

A caller's agent travels with each call (see [docs/protocol.md](docs/protocol.md#agents)). The server can also offer
its own agents, called by name by anyone authorized, whose endpoints and keys never leave the server: in the config
(`shared_agents`, where `${VAR}` reads secrets from the environment) or saved by an admin token in the web app
(`data_dir/agents.json`, mode 0600; secrets are shown as `***` and `${VAR}` is refused there).

An agent saved from the web app is callable by every authorized caller of the server (fixed, paired and Cloud
callers alike), and its endpoints get the private-network reach (`network.allow_private`) of the admin token that
saved it, whoever calls it. That reach is checked against the config at each call: when the saving token is removed
from `access.tokens` or loses `admin: true`, the agent reaches public addresses only until an admin saves it again
(`wristcall check` lists such agents).

Operator providers (`providers`) are available to every authorized caller, by name. A caller's own endpoints must be
https to public addresses. To let some callers reach a private address (an agent on your LAN or tailnet), list it:

```yaml
network:
  allow_private:
    - target: 100.101.102.103:8787          # IP or CIDR, optional port
      callers: [fixed:me, cloud:<account>]  # without callers: fixed tokens only
```

Only those callers' agents reach it (plain http too, only there); everyone else gets `url_not_public`. Ranges that
cover everything, loopback or link-local are refused. The target should still require its own key.

## Web app

Open the server's URL in a browser: pair with a code or a `#pair=` link (or paste a token), call the server's agents or
agents you keep in that browser, and, with an admin token, manage the server's agents. The microphone needs https (or
`localhost`). See [callclient/README.md](callclient/README.md).

## Reference client

Its third-party packages (`websockets`, `httpx`, and `sounddevice` for the microphone) come from the hashed
development lock, and the client itself from the clone, like the server. The microphone also needs the PortAudio
library (bundled in the macOS wheel; on Linux, for example, `apt install libportaudio2`):

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r server/requirements-dev.lock
.venv/bin/pip install --no-index --no-deps --no-build-isolation ./tools/refclient
.venv/bin/wristcall-refclient pair --server https://wristcall.example.com --code K7M2Q-9XR4T
.venv/bin/wristcall-refclient call --agent demo                 # a server agent, with the microphone
.venv/bin/wristcall-refclient call --agent-file my-agent.json --wav note.wav
```

## Security notes

- Packages: nothing of this project is published to a package index, and nothing needs to be. The names `wristcall`,
  `wristcall-common` and `wristcall-refclient` are not registered anywhere, so anyone could publish a package with one
  of them (dependency confusion). They are therefore never resolved from an index: no `pyproject.toml` here names a
  local package as a dependency (the server imports `wristcall-common` but does not declare it, and says how to install
  it from `common/` when it is missing), every install path here (compose, the commands above, CI) puts the local
  packages in from the clone with `--no-index --no-deps`, and third-party packages come only from the hashed lock,
  wheels only. Do not `pip install wristcall` (or the other names) from an index: whatever answers is not this project.
- What the server stores: the config (read-only), and in `data_dir` the SHA-256 of paired tokens and pending pairing
  codes, plus agents saved from the web app. Call audio, transcripts and callers' agents stay in memory for the call
  (one-way results 15 minutes); logs carry call ids, caller identities, types and durations, never keys, URLs, tokens,
  codes or transcripts. There is no access log.
- The owner of a server can see what callers say and the agents (keys included) they bring. Apps warn about it; use a
  virtual key with a spending limit (for example a LiteLLM virtual key) for agents you call on servers you do not run.
- Costs: per-caller limits protect against one caller; Cloud accounts are as many as anyone creates, so the real
  ceiling on what the server spends is `limits.max_concurrent_calls`.
  There is no time quota per caller; the Cloud caps the length of its calls with `max_s` in the call token.
- Cloud keys rotate by publishing a new key id, waiting an hour (the cache), then retiring the old one;
  `wristcall check` shows the key ids the issuer publishes; `cloud: null` and a restart stop accepting Cloud calls.
- State in memory (spent call ids, limits, results) assumes one server process.

## Configuration reference

[wristcall.example.yaml](wristcall.example.yaml) lists every setting with its default. `wristcall check` validates a
config.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Every contribution needs the [Contributor License Agreement](CLA.md).
Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) says, never in a public issue.

## License

The server (`server/`) and the web call client (`callclient/`) are licensed under the GNU Affero General Public
License, version 3 ([LICENSE](LICENSE)): if you run a modified server for others over a network, you must offer them
its source. The shared library (`common/`), the reference client (`tools/refclient/`) and the documentation (`docs/`)
are licensed under the Apache License 2.0 (the `LICENSE` file in each of those directories), so other clients and
services can use them freely. The bundled Silero VAD model is MIT (`server/src/wristcall/vad/SILERO_LICENSE`; version and SHA-256 in
`SILERO_MODEL.md` next to it). The test speech sample is synthetic (macOS text-to-speech; see
`server/tests/fixtures/README.md`).

Copyright 2026 Gustavo Gondim and contributors. Contributions come in under the [CLA](CLA.md), which licenses them
to Gustavo Gondim, the project's owner; contributors keep the copyright of their own work.

### Source code of a running server

The AGPL asks whoever runs a modified server for others to offer them its source. The server returns
`server.source_url` in `GET /v1/health` (`"source"`), and the web app links to it ("Source code", at the bottom of
the page). The default is this repository; if you run a modified server, point `source_url` at your modified source.
