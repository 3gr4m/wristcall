# wristcall protocol, version 2

Between a client (a watch, phone or desktop app, the server's own web app, the reference client) and a wristcall server.
Version 2 is a clean cut from version 1 (servers up to 0.15.x): there are no accounts, devices or management API on
the server; the agent travels in the call's first message; one-way results are read with a per-call token. The
messages are defined in code in `common/src/wristcall_common/protocol.py`.

## Transport

- HTTPS and WSS. Plain `http`/`ws` only to a server on loopback (`localhost`): clients refuse anything else.
- REST bodies are JSON (`Content-Type: application/json`, at most 16 KiB; `POST /v1/pair` at most 1 KiB).
- Credentials travel only as `Authorization: Bearer <credential>`, or, on the call WebSocket, in the
  `wristcall.bearer.<credential>` subprotocol (browsers cannot set headers on a WebSocket). The server never sets or
  reads cookies.
- Every response carries `Content-Security-Policy`, `Cross-Origin-Opener-Policy: same-origin`,
  `Cross-Origin-Resource-Policy: same-origin`, `Referrer-Policy: no-referrer` and `X-Content-Type-Options: nosniff`.
  Answers about credentials and results carry `Cache-Control: no-store`.
- Browsers of another origin reach the REST API only when the server lists that origin in `server.cors_origins`.

## Credentials

| Credential | Format | Who has it | Caller identity |
|---|---|---|---|
| Fixed token | `wct_` + 43 base64url | written in the server's config by its SHA-256 (`wristcall token new`) | `fixed:<name>` |
| Paired token | `wct_` + 43 base64url | a client that exchanged a pairing code | `paired:<tk_id>` |
| Call token | a JWT (`typ: wc-call+jwt`) | a client the Wristcall Cloud authorized for one call | `cloud:<sub>` |

The identity is used in limits, the private allowlist and logs; nothing about a caller is written to disk. Fixed
tokens with `admin: true` may also edit the server's agents.

### Pairing

The operator runs `wristcall pair [--name "My watch"] [--ttl 10m]` on the server. It prints a code of 10 Crockford
base32 symbols (shown `K7M2Q-9XR4T`, valid at most 15 minutes, single use, at most 5 pending) and, when the server has
`public_urls`, a QR code of `https://<server>/#pair=K7M2Q9XR4T`. The code is in the fragment: browsers never send it,
so it stays out of server and proxy logs. Clients read it, drop it from the address (`history.replaceState` in a
browser) before anything else, never store it, and exchange it:

```
POST /v1/pair
{"code": "K7M2Q-9XR4T"}
```

The server ignores dashes and spaces, takes lower case, and reads `O` as `0` and `I`/`L` as `1`.

| Answer | When |
|---|---|
| `200 {"token":"wct_...","token_id":"tk_8h3k2m9q","server":{"protocol":2}}` | a valid code; it is spent |
| `401 {"error":"invalid_code"}` | unknown, expired or used (one answer for all three) |
| `429 {"error":"rate_limited","retry_after":60}` | 5 attempts per minute from one address, or 60 failed codes per minute on the whole server (pending codes are never dropped) |
| `403 {"error":"token_limit"}` | the server holds `access.max_paired_tokens` paired tokens |
| `404 {"error":"pairing_disabled"}` | `access.pairing: false` |
| `400`, `413`, `415` | no client address behind a trusted proxy, body too large, not JSON |

Paired tokens do not expire. The operator lists them with `wristcall tokens` and revokes one with
`wristcall tokens revoke tk_...`; the server sees it at once, and an open call of that token closes with 4401 within
15 s. A native app that reads a `#pair=` link asks before pairing with a server it does not know yet.

### Call tokens from the Wristcall Cloud

A server registered in a Wristcall Cloud has `cloud: {issuer, server_id}` in its config. The Cloud signs a call token
for an account that may call it; the server checks it against the issuer's keys
(`{issuer}/.well-known/openid-configuration` → `jwks_uri` on the issuer's own origin), with no secret and no call to
the Cloud API.

| Claim | Value | Server check |
|---|---|---|
| `iss` | the Cloud's issuer URL | equals `cloud.issuer` |
| `aud` | the server URL, canonical form, a single string | one of `server.public_urls` |
| `srv` | `srv_` + 16 base32 | equals `cloud.server_id` |
| `sub` | the account | identity `cloud:<sub>` |
| `call` | `c_` + 26 base32 | the call's id; single use |
| `agent` | `shared:<slug>`, or `inline` (the client sends its own agent) | `shared:<slug>` must call that server agent |
| `max_s` | most seconds the call may last | the call is cut at `min(max_s, the server's limit)` |
| `iat`, `exp` | at most 180 s apart (the Cloud uses 120) | 60 s clock leeway |

Header: `typ: wc-call+jwt`, `kid` required, `alg` `ES256` or `ML-DSA-44`/`-65`/`-87` and equal to the key's. The
Wristcall Cloud signs with ML-DSA-44 (a token is about 3.7 KB; larger signatures overflow proxies' header buffers in
`Sec-WebSocket-Protocol`), so a server needs `cryptography` with ML-DSA (OpenSSL 3.5, the `pq` extras). The call WebSocket spends the token (a second use closes with 4401); `GET /v1/agents` and
`GET /v1/providers` accept it without spending it. The list of spent call ids lives in memory: one server process,
one replica. Keys are cached for an hour; an unknown `kid` triggers at most one fetch per minute; with the Cloud
unreachable the cached keys are used, and with none the token is refused.

## REST

| Path | Method | Credential | Answer |
|---|---|---|---|
| `/v1/health` | GET | none | `200 {"status":"ok","protocol":2,"version":"1.0.0","source":"https://github.com/3gr4m/wristcall"}` (`source`: the operator's `server.source_url`) |
| `/v1/pair` | POST | a pairing code in the body | see [Pairing](#pairing) |
| `/v1/agents` | GET | any caller | `{"agents":[{"slug","display_name","icon","color","call_type","turn_end"}],"admin":bool}` |
| `/v1/providers` | GET | any caller | `{"providers":[{"name","kind"}]}` (`kind`: `stt`, `responder`, `tts`, `webhook`) |
| `/v1/agents/{slug}` | GET, PUT, DELETE | admin fixed token | see [Server agents](#server-agents) |
| `/v1/calls/{call_id}` | GET | the call's `result_token` | see [One-way results](#one-way-results) |
| `/v1/call` | WebSocket | any caller | the call |
| anything else | GET | none | the call client (PWA), when the server serves one |

Without a valid credential: `401 {"error":"unauthorized"}`. A caller that is not an admin on an admin path:
`403 {"error":"forbidden"}`.

## Agents

An agent is what a call reaches: speech to text (`stt`), the action (`action`: a chat model for a conversation, a
webhook for a one-way call) and the voice (`tts`, conversations only), plus how it behaves. Each endpoint is either an
operator provider by name, `{"provider": "speaches"}`, or the caller's own endpoint of a type the server allows
(`limits.custom_endpoint_types`):

```json
{"type": "openai_stt", "base_url": "https://api.example.com/v1", "model": "whisper-1", "api_key": "..."}
{"type": "openai_chat", "base_url": "https://api.example.com/v1", "model": "m", "api_key": "...", "extra_body": {}}
{"type": "openai_tts", "base_url": "https://api.example.com/v1", "model": "tts-1", "voice": "alloy", "api_key": "..."}
{"type": "webhook", "url": "https://hooks.example.com/in", "headers": {"Authorization": "Bearer ..."}}
```

The spec (`AgentSpec`, unknown fields refused):

| Field | Default | |
|---|---|---|
| `language` | `"en"` | for speech to text |
| `stt`, `action` | required | endpoints |
| `tts` | none | required for conversations |
| `system_prompt` | `""` | up to 20 000 characters |
| `fallback_message` | `"Sorry, I couldn't answer right now."` | spoken when the agent gives nothing |
| `turn_end` | `"auto"` | see [End of the user's turn](#end-of-the-users-turn) |
| `vad` | `{"type":"silero","threshold":0.5,"silence_ms":800,"min_speech_ms":300,"max_turn_ms":60000,"pre_roll_ms":300}` | |
| `timeouts` | `{"stt_s":10,"first_token_s":15,"tts_s":15}` | |
| `speech` | `{"prepare":true,"short_words":4,"idle_flush_ms":300}` | preparing the text for the voice |
| `filler` | none | `{"after_s","text"}`: said while a slow answer starts |
| `callback` | none | `{"url","headers"}`: see [Callback](#callback) |

How an agent shows in a list: `display_name` (up to 64 characters), `icon` (an SF Symbol name), `color` (`red`,
`orange`, `yellow`, `green`, `mint`, `teal`, `blue`, `indigo`, `purple`, `pink`, or none) and `call_type`
(`conversation`, `one-shot`, `monologue`). Clients render names, transcripts and errors as text only and map `icon` and
`color` through allowlists.

### Addresses

A caller's own endpoints (`stt`, `action`, `tts`, `callback`) must be `https` to a public address: every address the
name resolves to must be global unicast, checked when the call opens and again at every connection, which goes to the
address that was checked; redirects are not followed and proxy settings from the environment are ignored. The
operator may open private addresses with `network.allow_private`: each entry is an IP or CIDR with an optional port and
the identities that may use it (`callers`; without it, fixed tokens only). Plain `http` is accepted only when every
address of the host is in an entry open to the caller. A refused address ends the opening with `agent_unavailable`
and `reason: url_not_public` (or `url_unresolved` when the lookup failed). The operator's providers and the agents of
the config file are not filtered.

### Server agents

Agents of the server are called by slug by any authorized caller; their endpoints and keys never leave the server.
They come from the config file (`shared_agents`, read-only here) or are saved by an admin fixed token:

- `GET /v1/agents/{slug}` → `{"slug","display_name","icon","color","call_type","source":"config"|"data","spec"}`,
  with every secret (keys, header values) shown as `"***"`.
- `PUT /v1/agents/{slug}` with `{"display_name","icon","color","call_type","spec"}` → the same shape. `"***"` keeps the
  stored secret of the same endpoint (same type and address; a changed address needs the secret again). `${VAR}` is refused (environment references are read from the config file only). The agent's own
  endpoints follow the [address rules](#addresses) with the saving admin's allowlist, then and at every call.
  Errors: `400 {"error":"invalid","message",["reason"]}`, `403` (not admin, or an agent of the config file), `413`,
  `415`.
- `DELETE /v1/agents/{slug}` → `204`; `404` when there is none.

## Call (`WS /v1/call`)

### Opening

1. The client opens the WebSocket with its credential: `Authorization: Bearer <credential>`, or the subprotocols
   `["wristcall.v2", "wristcall.bearer.<credential>"]`, of which the server selects `wristcall.v2`.
2. The server checks the credential before reading any frame. Missing, invalid, revoked, spent or unverifiable: it
   closes with 4401. A browser page of an origin other than `public_urls` and `cors_origins` (or `Origin: null`)
   gets 4403; clients without `Origin` (native apps) pass. Too many handshakes from one address (30 per minute) or too
   many calls of this caller (2 at once, 60 per hour by default) get a fatal `rate_limited` or `busy`.
3. Within 10 s the client sends `session.start` (a text frame of at most 64 KiB):

```json
{"type":"session.start","protocol":2,
 "agent":{"call_type":"conversation","display_name":"My agent","spec":{"language":"en",
   "stt":{"provider":"speaches"},
   "action":{"type":"openai_chat","base_url":"https://api.example.com/v1","model":"m","api_key":"..."},
   "tts":{"provider":"xtts"}}},
 "audio_in":{"codec":"pcm16","sample_rate":16000,"channels":1},
 "turn_end":"auto"}
```

   `agent` is the caller's own agent (`call_type`, `display_name`, `icon`, `color`, `spec`), or a server agent:
   `{"shared": "notes"}`. `turn_end` is optional (absent: the agent's own).
4. The server checks, in this order: the protocol version, the audio format, the agent, whether inline agents are on
   (`limits.inline_agents`), the agent's providers and [addresses](#addresses), and a free slot (`limits.max_concurrent_calls`,
   less `reserved_for_fixed` for callers other than fixed tokens). A refusal is a fatal `error` and close 4400.
5. The server answers:

```json
{"type":"session.ready","session_id":"5f2c...","call_id":"c_k3j...","agent":{"slug":"notes","display_name":"Notes",
 "icon":"note.text","color":"teal","call_type":"one-shot","turn_end":"manual"},"turn_end":"manual",
 "audio_out":{"codec":"pcm16","sample_rate":24000,"channels":1},"result_token":"..."}
```

   `agent.slug` only for a server agent; `result_token` only for one-way calls. A Cloud call keeps the token's `call`
   as its `call_id`.

The agent, with its keys, lives only in the memory of the call and of the one-way processing after it; it is never
written or logged. The server's owner can see it: clients say so before calling an agent of their own on someone
else's server, and recommend a virtual key with a spending limit.

### Audio

- Client → server: binary frames of PCM16 little-endian, mono, 16 kHz. 20 ms frames (640 bytes) are recommended; any
  even size up to 16 KiB is accepted. Audio arriving at more than twice real time over 10 s ends the call
  (`audio_flood`). While muted, the client sends no audio.
- Server → client: PCM16 little-endian, mono, at `audio_out.sample_rate`, in 20 ms frames; the last frame of each answer
  is padded with silence.

### End of the user's turn

The turn starts with the first frame detected as speech (plus up to `vad.pre_roll_ms` of audio from just before).

| `turn_end` | The turn ends by | `turn.user_end` reasons |
|---|---|---|
| `"auto"` | `vad.silence_ms` of silence after speech (speech shorter than `vad.min_speech_ms` followed by silence is dropped as noise), mute, or the duration limit | `"vad"`, `"mute"`, `"limit"` |
| `"manual"` | mute or the duration limit only | `"mute"`, `"limit"` |

Mute before any speech ends nothing. The duration limit (`vad.max_turn_ms`, 60 s) counts from the start of speech.
In `"manual"`, a turn that reaches the limit with less than `min_speech_ms` of speech is dropped as noise.

### Client messages

| Message | When |
|---|---|
| `{"type":"mute","muted":true}` | the user muted: closes the turn right away if there is speech (the "over") |
| `{"type":"mute","muted":false}` | the user unmuted |
| `{"type":"session.end"}` | the user hung up; the client then closes the WebSocket |

### Server messages

| Message | Meaning |
|---|---|
| `{"type":"turn.user_end","reason":"vad"\|"mute"\|"limit"}` | the user's turn closed |
| `{"type":"transcript","role":"user"\|"assistant","text":"..."}` | text of the turn (see below) |
| `{"type":"turn.agent_start"}` | the answer's audio is about to start |
| `{"type":"turn.agent_end"}` | all of the answer's audio was sent |
| `{"type":"call.captured","call_id":"c_...","reason":"limit"}` | the server ended the call by its time limit and closes it (1000) |
| `{"type":"error","code":"...","message":"...","fatal":bool,"reason"?:"..."}` | a failure; fatal ones are followed by close 4400 |

While the agent answers, the client's audio is discarded; listening resumes after the estimated playback time plus
200 ms. The `user` transcript comes as soon as the turn is transcribed. The `assistant` transcript is one message per
turn with the whole answer, sent when its text is complete, usually while the audio is still arriving: clients must not
assume an order between it and the audio, only that it comes before `turn.agent_end`. When the agent stops midway, it
holds what was spoken.

### Error codes

| Code | Fatal | Cause |
|---|---|---|
| `bad_message` | at opening yes; later no (yes for a malformed audio frame, a text frame over 64 KiB, or more than 50 text frames in 10 s) | invalid JSON, unknown type or field |
| `not_started` | yes | the first message was not `session.start`, or it did not arrive within 10 s |
| `unsupported_protocol` | yes | `protocol` other than 2 |
| `unsupported_audio` | yes | `audio_in` other than pcm16 16 kHz mono |
| `invalid_agent` | yes | the agent does not validate (the message names the field, never a value), or a Cloud token for another server agent |
| `unknown_agent` | yes | no server agent with that slug |
| `inline_agents_disabled` | yes | the server only calls its own agents |
| `agent_unavailable` | yes | a provider the server does not offer, a type it does not allow, or a refused address (`reason`: `url_not_public`, `url_unresolved`) |
| `busy` | yes | no free slot on the server, or this caller has its calls open |
| `rate_limited` | yes | too many handshakes from this address, or calls of this caller this hour |
| `audio_flood` | yes | audio faster than twice real time |
| `idle` | yes | no frame at all for `limits.idle_s` (300 s) |
| `stt_failed` | no | transcription failed or timed out |
| `responder_failed` | no | the agent did not answer or stopped midway (the server speaks the fallback when nothing was said) |
| `tts_failed` | no | the voice failed; the `transcript` still arrives |
| `internal` | no | unexpected server error |

Error messages never carry a provider's response body, a URL or a key.

### Close codes

| Code | Reason |
|---|---|
| 1000 | normal end |
| 4400 | fatal protocol error (after an `error` message) |
| 4401 | missing, invalid, revoked, spent or unverifiable credential |
| 4403 | browser origin not allowed |

### Limits

| Limit | Default | Config |
|---|---|---|
| Calls open on the server | 4 conversations, 4 one-way | `limits.max_concurrent_calls` (`reserved_for_fixed`: slots only fixed tokens take) |
| Per caller | 2 at once, 60 per hour, from the authenticated handshake (no time quota: the Cloud caps its calls with `max_s`) | `limits.per_caller` |
| Duration | conversation 3600 s, one-way 1800 s, the Cloud token's `max_s` | `limits.max_conversation_s`, `limits.max_one_way_call_s` |
| Idle | 300 s without a frame | `limits.idle_s` |
| Provider answers | STT 1 MiB, chat stream 256 KiB per answer, TTS 10 MiB per sentence, webhook bodies never read | code |

## One-way calls (one-shot, monologue)

A one-way agent records and sends the transcript to its webhook; nothing comes back during the call
(`session.ready.turn_end` is `"manual"`). A one-shot is one recording: pauses never end it, hanging up does (or the time
limit). A monologue is cut at pauses into pieces transcribed in the background and joined in order. At hang-up (or
`call.captured`), the server transcribes what is left and delivers.

### Delivery to the webhook

```json
{"event":"call.completed","version":1,"call_id":"c_k3j...","call_type":"one-shot",
 "agent":{"slug":"notes","display_name":"Notes"},"language":"en","text":"buy milk",
 "started_at":"2026-12-08T05:40:00Z","ended_at":"2026-12-08T05:40:04Z"}
```

`agent.slug` is null for a caller's own agent. Headers set by the server: `Content-Type: application/json`,
`User-Agent: wristcall/<version>` and `Idempotency-Key: <call_id>` (the same on every attempt). Any `2xx` is delivered;
the body is never read and redirects are not followed. Up to three attempts (now, after 3 s, after 6 s), 15 s each.
Fields may be added within `version` 1; receivers ignore unknown ones.

### One-way results

The client keeps `call_id` and `result_token` from `session.ready` (in memory) and, after hanging up, polls
`GET /v1/calls/{call_id}` with `Authorization: Bearer <result_token>` (every 1.5 s, for up to 3 minutes):

```json
{"id":"c_k3j...","call_type":"one-shot","status":"delivered","error":null,"text":"buy milk","attempts":1,
 "last_http_status":204,"ended_at":1765172404.0,"finished_at":1765172406.5}
```

`status`: `recording`, `processing`, then `delivered`, `failed` (`error`: `stt_failed`, `delivery_failed`,
`interrupted`, `internal`) or `empty` (nothing was said). Results live only in the server's memory, for
`limits.result_ttl_s` (15 minutes) after they are final; an unknown call, a wrong token and an expired result all
answer `404 {"error":"not_found"}`. 120 reads per minute per address.

## Callback

An agent may name a `callback`: after any call with speech, the server posts one `call.completed` to it, like the
webhook (same headers, attempts and address rules), with `entries` for conversations
(`[{"role":"user"|"agent","text","at"}]`). It lets an agent go on with long work and tell the user through its own
channel; there is no way back into the server.

## Versioning

`protocol` in `session.start` and `GET /v1/health` is 2. A future incompatible change gets a new number; fields may be
added to messages within a version and clients ignore unknown ones.
