# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The server follows
[SemVer](https://semver.org/) and is released by signed `server-vX.Y.Z` tags; the shared library (`common/`), the
reference client (`tools/refclient/`) and the call client (`callclient/`) carry their own versions in their package
files.

## [Unreleased]

## [1.0.0] - 2026-12-11

First public version of the repository: the server 1.0 line, protocol version 2.

### Added
- Server: a call gateway with no accounts, history or devices. It receives the caller's audio, transcribes it, asks the
  agent and speaks the answer back, or, for one-way agents, delivers the transcript to a webhook. Each stage is an
  OpenAI-compatible endpoint (an operator provider by name, or the caller's own endpoint).
- Access: fixed tokens in the config (by hash, `admin: true` for the ones that manage server agents), devices paired
  with `wristcall pair` (a one-time code, valid 10 minutes, single use), and single-use call tokens signed by a
  service the server is registered in (`cloud: {issuer, server_id}`, ES256 or ML-DSA, checked against the issuer's
  JWKS). `wristcall tokens` lists and revokes tokens.
- Agents travel whole in `session.start`, or are called by name from the server's own agents (`shared_agents` in the
  config, or saved by an admin token from the web app). Optional `callback` per agent.
- Address guard: callers' endpoints must be public https addresses; `network.allow_private` opens a private target
  to the callers it lists.
- Limits per caller and per server, rate limits on handshakes, pairing and result reads, body and frame size caps.
- Web call client (`callclient/`, PWA) served by the server from the same origin, with a strict CSP.
- Install from the clone with `docker compose` (public base images by digest, hashed lock, no image to build).
- Shared library `wristcall-common` (`common/`): protocol messages, the agent model, token audience, ML-DSA for JOSE,
  the OIDC/JWKS verifier and call token checks.
- Reference client (`tools/refclient/`) for protocol 2.
- Source code offer (AGPL-3.0, section 13): `server.source_url` (default: this repository) is returned by
  `GET /v1/health` as `source`, and the web app links to it ("Source code").
- Release signing: SSH-signed `server-v*` tags, verified with the keys in `SIGNERS`
  (`git config gpg.ssh.allowedSignersFile SIGNERS`).
- Contributor License Agreement (`CLA.md`, version 1.0), checked on each pull request by the `cla` CI job.
