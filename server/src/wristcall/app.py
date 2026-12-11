"""HTTP app: calls (WebSocket /v1/call), the agents and providers a caller may use, and one-way results.

Protocol in docs/protocol.md (version 2). One process serves the API and, when `server.web_dir` is set, the call
client (PWA) on the same origin.
"""

import asyncio
import json
import logging
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from wristcall_common import protocol
from wristcall_common.agent_spec import SLUG
from wristcall_common.call_token import CallTokenVerifier
from wristcall_common.ids import new_call_id, new_result_token
from wristcall_common.protocol import InlineAgent, SharedAgentRef

from . import __version__
from .admission import BUSY, CallerLimits, CallSlots, Slot, call_kind
from .agents import (
    AddressRefused, CallAgent, OneWayProviders, build_providers, check_addresses, resolve_endpoint, stage_kinds,
)
from .auth import Authenticator, Caller, bearer, websocket_credential
from .bodylimit import BodyLimit
from .clientip import ClientIp, MissingClientIp
from .config import AppConfig
from .delivery import DeliveryPolicy, deliver
from .headers import SecurityHeaders
from .origins import origin_allowed
from .netguard import NONE, Allowlist, Resolver, public_http_client, system_resolver
from .oneway import Background, OneWayCall
from .config import ProviderConfig
from .providers import ProviderError, ProviderSet, build_provider, check_providers, provider_kind
from .ratelimit import RateLimiter
from .results import CallLog, CallResult, ResultStore
from .server_agents import AgentInputError, ServerAgentStore, agent_detail
from .session import CallSession
from .store import PairedTokens, PairingCodes, TokenLimit, normalize_code
from .vad import build_vad
from .warmup import run_background, warm_all, warmup_targets

log = logging.getLogger("wristcall.app")

UNAUTHORIZED = {"error": "unauthorized"}
NO_STORE = {"Cache-Control": "no-store"}
# Open calls of a revoked paired token are closed within this many seconds.
REVOCATION_CHECK_S = 15.0
# Audio in: a frame is at most 16 KiB of whole samples; over 10 s the average may not pass 2x real time (64 KB/s).
MAX_AUDIO_FRAME = protocol.MAX_AUDIO_FRAME
FLOOD_WINDOW_S = 10.0
FLOOD_BYTES = 2 * 32_000 * 10
# Control messages (mute, hang up) in the same window: far more than a person toggles mute.
MAX_TEXT_FRAMES = 50


def _json_body(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    return content_type.split(";", 1)[0].strip().lower() == "application/json"


class _WsTransport:
    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._lock = asyncio.Lock()

    async def send_json(self, msg: dict[str, Any]) -> None:
        async with self._lock:
            await self._ws.send_text(json.dumps(msg, ensure_ascii=False))

    async def send_bytes(self, data: bytes) -> None:
        async with self._lock:
            await self._ws.send_bytes(data)


def _unauthorized() -> JSONResponse:
    return JSONResponse(UNAUTHORIZED, status_code=401, headers={"WWW-Authenticate": "Bearer", **NO_STORE})


def create_app(
    config: AppConfig,
    *,
    http: httpx.AsyncClient | None = None,
    resolver: Resolver | None = None,
    start_timeout_s: float = 10.0,
    delivery_policy: DeliveryPolicy = DeliveryPolicy(),
    background_grace_s: float = 90.0,
    now: Callable[[], float] = time.time,
) -> FastAPI:
    own_http = http is None
    # The operator's providers. Never takes proxies from the environment nor follows redirects.
    http_client = http or httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=5.0), trust_env=False, follow_redirects=False
    )
    check_providers(config, http_client)
    resolver = resolver or system_resolver
    # Callers' own endpoints: https and public addresses only, checked at every connection; one client per allowlist
    # (callers with private entries open to them get a client of their own, bound to those entries).
    user_clients: dict[Allowlist, httpx.AsyncClient] = {}

    def user_http_for(allow: Allowlist) -> httpx.AsyncClient:
        client = user_clients.get(allow)
        if client is None:
            client = user_clients[allow] = public_http_client(
                resolver, timeout=httpx.Timeout(30.0, connect=5.0), allow=allow
            )
        return client

    user_http_for(NONE)
    slots = CallSlots(config.limits.max_concurrent_calls)
    caller_limits = CallerLimits(config.limits.per_caller, now)
    server_agents = ServerAgentStore(config.server.data_dir, now=now)
    for entry in config.network.allow_private:
        if entry.is_wide():
            log.warning("network.allow_private: %s is a wide range; prefer single addresses", entry.target)
    results = ResultStore(ttl_s=config.limits.result_ttl_s, now=now)
    paired = PairedTokens(config.server.data_dir, now=now)
    codes = PairingCodes(config.server.data_dir, now=now)
    # The Cloud's keys are fetched by a client of their own: no proxy from the environment, no redirect.
    cloud_http = (
        httpx.AsyncClient(timeout=httpx.Timeout(10.0), trust_env=False, follow_redirects=False)
        if config.cloud is not None else None
    )
    cloud = (
        CallTokenVerifier(
            config.cloud.issuer, config.cloud.server_id, config.server.public_urls, cloud_http, now=now,
            user_agent=f"wristcall/{__version__}",
        )
        if config.cloud is not None and cloud_http is not None else None
    )
    auth = Authenticator(config, paired, cloud, now=now)
    client_ip = ClientIp(config.server)
    # Per client address, sliding windows; plus a ceiling on failed pairings for the whole server (answers 429 and
    # never drops a pending code, so nobody can lock the owner out).
    handshake_limit = RateLimiter(limit=30, window_s=60)
    pair_limit = RateLimiter(limit=5, window_s=60)
    pair_failures = RateLimiter(limit=60, window_s=60)
    result_limit = RateLimiter(limit=120, window_s=60)
    targets = warmup_targets(config, http_client)
    call_targets = [t for t in targets if t.config.on_call]
    after_calls = Background(grace_s=background_grace_s)
    allowed = frozenset(config.server.origins())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if config.access.pairing:
            try:
                codes.purge()
            except OSError as e:
                log.warning("pairing codes could not be cleaned: %s", type(e).__name__)
        background = asyncio.create_task(run_background(targets)) if targets else None
        yield
        await after_calls.close()
        if background is not None:
            background.cancel()
            with suppress(asyncio.CancelledError):
                await background
        for client in user_clients.values():
            await client.aclose()
        if cloud_http is not None:
            await cloud_http.aclose()
        if own_http:
            await http_client.aclose()

    app = FastAPI(title="wristcall", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = config
    app.state.call_slots = slots
    app.state.results = results
    app.state.auth = auth
    app.state.cloud = cloud
    app.state.paired = paired
    app.state.codes = codes
    app.state.server_agents = server_agents
    app.state.caller_limits = caller_limits

    def too_many(retry_after: int = 60) -> JSONResponse:
        return JSONResponse(
            {"error": "rate_limited", "retry_after": retry_after}, status_code=429,
            headers={"Retry-After": str(retry_after), **NO_STORE},
        )

    async def caller_of(request: Request) -> Caller | None:
        return await auth.authenticate(bearer(request.headers.get("authorization")))

    @app.get("/v1/health")
    async def health() -> Any:
        return JSONResponse(
            {
                "status": "ok",
                "protocol": protocol.PROTOCOL_VERSION,
                "version": __version__,
                "source": config.server.source_url,
            },
            headers=NO_STORE,
        )

    @app.get("/v1/agents")
    async def list_agents(request: Request) -> Any:
        caller = await caller_of(request)
        if caller is None:
            return _unauthorized()
        agents = [agent.summary() for agent in all_agents().values()]
        return JSONResponse({"agents": agents, "admin": caller.admin}, headers=NO_STORE)

    def all_agents() -> dict[str, CallAgent]:
        """The server's agents: the config file's, then the web app's (a config slug always wins)."""
        out = {slug: CallAgent.shared(slug, a, trusted=True) for slug, a in config.shared_agents.items()}
        for slug, stored in server_agents.all().items():
            if slug not in out:
                out[slug] = CallAgent.shared(slug, stored.agent, trusted=False, editor=stored.editor)
        return out

    async def admin_of(request: Request) -> Caller | JSONResponse:
        caller = await caller_of(request)
        if caller is None:
            return _unauthorized()
        if not caller.admin:
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=NO_STORE)
        return caller

    @app.get("/v1/agents/{slug}")
    async def get_agent(slug: str, request: Request) -> Any:
        admin = await admin_of(request)
        if isinstance(admin, JSONResponse):
            return admin
        if slug in config.shared_agents:
            return JSONResponse(agent_detail(slug, config.shared_agents[slug], "config"), headers=NO_STORE)
        stored = server_agents.get(slug)
        if stored is None:
            return JSONResponse({"error": "not_found"}, status_code=404, headers=NO_STORE)
        return JSONResponse(agent_detail(slug, stored.agent, "data"), headers=NO_STORE)

    def invalid(message: str) -> JSONResponse:
        return JSONResponse({"error": "invalid", "message": message}, status_code=400, headers=NO_STORE)

    @app.put("/v1/agents/{slug}")
    async def put_agent(slug: str, request: Request) -> Any:
        admin = await admin_of(request)
        if isinstance(admin, JSONResponse):
            return admin
        if slug in config.shared_agents:
            return JSONResponse(
                {"error": "forbidden", "message": "this agent is defined in the config file"}, status_code=403,
                headers=NO_STORE,
            )
        if not SLUG.fullmatch(slug):
            return invalid("slug: 1 to 32 lowercase letters, digits or hyphens")
        if not _json_body(request):
            return JSONResponse({"error": "unsupported_media_type"}, status_code=415, headers=NO_STORE)
        try:
            body = json.loads(await request.body())
        except ValueError:
            return invalid("the body must be JSON")
        try:
            agent = server_agents.parse_input(body, server_agents.get(slug))
        except AgentInputError as e:
            return invalid(str(e))
        candidate = CallAgent.shared(slug, agent, trusted=False, editor=admin.identity)
        try:
            for field, kind in stage_kinds(agent.call_type).items():
                resolve_endpoint(config, getattr(agent.spec, field), kind)
        except ProviderError as e:
            return invalid(str(e))
        try:
            await check_addresses(candidate, resolver, config.network.allowlist_for(admin.identity))
        except AddressRefused as e:
            reason = "url_unresolved" if e.unresolved else "url_not_public"
            return JSONResponse(
                {"error": "invalid", "reason": reason, "message": str(e)}, status_code=400, headers=NO_STORE,
            )
        await asyncio.to_thread(server_agents.put, slug, agent, admin.identity)
        log.info("server agent %s saved by %s", slug, admin.identity)
        return JSONResponse(agent_detail(slug, agent, "data"), headers=NO_STORE)

    @app.delete("/v1/agents/{slug}")
    async def delete_agent(slug: str, request: Request) -> Any:
        admin = await admin_of(request)
        if isinstance(admin, JSONResponse):
            return admin
        if slug in config.shared_agents:
            return JSONResponse(
                {"error": "forbidden", "message": "this agent is defined in the config file"}, status_code=403,
                headers=NO_STORE,
            )
        if not await asyncio.to_thread(server_agents.delete, slug):
            return JSONResponse({"error": "not_found"}, status_code=404, headers=NO_STORE)
        log.info("server agent %s deleted by %s", slug, admin.identity)
        return Response(status_code=204, headers=NO_STORE)

    @app.get("/v1/providers")
    async def list_providers(request: Request) -> Any:
        if await caller_of(request) is None:
            return _unauthorized()
        providers = [{"name": name, "kind": provider_kind(p.type)} for name, p in config.providers.items()]
        return JSONResponse({"providers": providers}, headers=NO_STORE)

    @app.post("/v1/pair")
    async def pair(request: Request) -> Any:
        if not config.access.pairing:
            return JSONResponse({"error": "pairing_disabled"}, status_code=404, headers=NO_STORE)
        try:
            ip = client_ip.of(request.client.host if request.client else None, request.headers)
        except MissingClientIp:
            return JSONResponse({"error": "bad_request"}, status_code=400, headers=NO_STORE)
        if not pair_limit.allow(ip) or not pair_failures.peek():
            return too_many()
        if not _json_body(request):
            return JSONResponse({"error": "unsupported_media_type"}, status_code=415, headers=NO_STORE)
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        code = normalize_code(body.get("code")) if isinstance(body, dict) and len(body) == 1 else None
        found = None
        if code is not None:
            try:
                # File lock and fsync: off the event loop, so a CLI holding the lock never stalls the calls.
                found = await asyncio.to_thread(
                    codes.redeem, code, paired, max_tokens=config.access.max_paired_tokens
                )
            except TokenLimit:
                log.warning("pairing refused: access.max_paired_tokens reached")
                return JSONResponse({"error": "token_limit"}, status_code=403, headers=NO_STORE)
        if found is None:
            if not pair_failures.allow("all"):
                log.warning("pairing: too many failed codes on this server; answering 429 for a minute")
            return JSONResponse({"error": "invalid_code"}, status_code=401, headers=NO_STORE)
        token, record = found
        log.info("paired: %s (%s)", record.id, record.name)
        return JSONResponse(
            {"token": token, "token_id": record.id, "server": {"protocol": protocol.PROTOCOL_VERSION}},
            headers=NO_STORE,
        )

    @app.get("/v1/calls/{call_id}")
    async def call_result(call_id: str, request: Request) -> Any:
        try:
            ip = client_ip.of(request.client.host if request.client else None, request.headers)
        except MissingClientIp:
            return JSONResponse({"error": "bad_request"}, status_code=400, headers=NO_STORE)
        if not result_limit.allow(ip):
            return too_many()
        token = bearer(request.headers.get("authorization"))
        found = results.get(call_id, token) if token else None
        if found is None:
            return JSONResponse({"error": "not_found"}, status_code=404, headers=NO_STORE)
        return JSONResponse(found.public(), headers=NO_STORE)

    # ---------- the call ----------

    async def fatal(ws: WebSocket, err: protocol.ProtocolError) -> None:
        with suppress(Exception):
            await ws.send_text(json.dumps(protocol.error(err.code, err.message, True, err.reason), ensure_ascii=False))
            await ws.close(code=protocol.CLOSE_PROTOCOL_ERROR)

    async def pump(
        ws: WebSocket,
        transport: _WsTransport,
        on_audio: Callable[[bytes], Awaitable[bool]],
        on_mute: Callable[[bool], Awaitable[None]],
    ) -> None:
        """Feeds the client's messages to the call until hang-up, disconnect, or on_audio returns True. Ends the call
        (fatal error) on a malformed audio frame, audio faster than twice real time, a text frame over 64 KiB, or
        no frame at all for `limits.idle_s`."""
        window: deque[tuple[float, int]] = deque()
        texts: deque[float] = deque()
        in_window = 0
        loop = asyncio.get_running_loop()
        while True:
            try:
                message = await asyncio.wait_for(ws.receive(), config.limits.idle_s)
            except TimeoutError:
                await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.IDLE, "Nothing arrived for too long."))
                return
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is not None:
                if len(data) > MAX_AUDIO_FRAME or len(data) % 2:
                    await fatal(ws, protocol.ProtocolError(
                        protocol.ErrorCode.BAD_MESSAGE, "audio frames are whole 16-bit samples, up to 16 KiB",
                    ))
                    return
                t = loop.time()
                window.append((t, len(data)))
                in_window += len(data)
                while window and window[0][0] < t - FLOOD_WINDOW_S:
                    in_window -= window.popleft()[1]
                if in_window > FLOOD_BYTES:
                    await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.AUDIO_FLOOD, "Audio is arriving too fast."))
                    return
                if await on_audio(data):
                    return
                continue
            text = message.get("text")
            if text is None:
                continue
            if len(text) > protocol.MAX_TEXT_FRAME:
                await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.BAD_MESSAGE, "message too large"))
                return
            t = loop.time()
            texts.append(t)
            while texts and texts[0] < t - FLOOD_WINDOW_S:
                texts.popleft()
            if len(texts) > MAX_TEXT_FRAMES:
                await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.BAD_MESSAGE, "too many messages"))
                return
            try:
                msg = protocol.parse_client_message(text)
            except protocol.ProtocolError as e:
                await transport.send_json(protocol.error(e.code, e.message, False))
                continue
            if isinstance(msg, protocol.Mute):
                await on_mute(msg.muted)
            elif isinstance(msg, protocol.SessionEnd):
                return
            else:
                await transport.send_json(protocol.error(protocol.ErrorCode.BAD_MESSAGE, "session already started", False))

    async def pump_until(
        ws: WebSocket,
        transport: _WsTransport,
        on_audio: Callable[[bytes], Awaitable[bool]],
        on_mute: Callable[[bool], Awaitable[None]],
        seconds: float,
    ) -> bool:
        """`pump`, ended by the wall clock after `seconds`; True when the clock ended it."""
        try:
            async with asyncio.timeout(seconds) as cm:
                await pump(ws, transport, on_audio, on_mute)
        except TimeoutError:
            if not cm.expired():  # a timeout from inside the call, not the cut
                raise
            return True
        return False

    async def receive_start(ws: WebSocket) -> protocol.SessionStart | None:
        """The call's first message, checked; None when the client left or was refused (told here)."""
        try:
            first = await asyncio.wait_for(ws.receive(), start_timeout_s)
        except TimeoutError:
            await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.NOT_STARTED, "session.start did not arrive in time"))
            return None
        if first["type"] == "websocket.disconnect":
            return None
        try:
            text = first.get("text")
            if text is None:
                raise protocol.ProtocolError(protocol.ErrorCode.NOT_STARTED, "the first message must be session.start")
            start = protocol.parse_client_message(text)
            if not isinstance(start, protocol.SessionStart):
                raise protocol.ProtocolError(protocol.ErrorCode.NOT_STARTED, "the first message must be session.start")
            protocol.check_session_start(start)
        except protocol.ProtocolError as e:
            await fatal(ws, e)
            return None
        return start

    def resolve_agent(start: protocol.SessionStart) -> CallAgent:
        """The agent the call asks for. Raises ProtocolError."""
        ref = protocol.parse_agent(start.agent)
        if isinstance(ref, SharedAgentRef):
            found = all_agents().get(ref.shared)
            if found is None:
                raise protocol.ProtocolError(protocol.ErrorCode.UNKNOWN_AGENT, "unknown agent")
            return found
        assert isinstance(ref, InlineAgent)
        if not config.limits.inline_agents:
            raise protocol.ProtocolError(
                protocol.ErrorCode.INLINE_AGENTS_DISABLED, "this server only calls its own agents"
            )
        return CallAgent.inline(ref)

    def allowlist_of(agent: CallAgent, caller: Caller) -> Allowlist:
        """The private entries an agent's own endpoints may reach: the caller's for an inline agent, the saving
        admin's for a web app agent. Agents of the config file skip the rules altogether."""
        if agent.editor is not None:
            # The saving admin's reach, as the config grants it now: an agent saved by a token since removed or no
            # longer admin reaches public addresses only.
            return config.network.allowlist_for(agent.editor) if config.access.is_admin(agent.editor) else NONE
        return config.network.allowlist_for(caller.identity)

    def own_http(agent: CallAgent, caller: Caller) -> httpx.AsyncClient:
        return http_client if agent.trusted else user_http_for(allowlist_of(agent, caller))

    async def admit(agent: CallAgent, caller: Caller) -> tuple[OneWayProviders | ProviderSet, Slot]:
        """The agent's providers, its own addresses checked, and a slot. Raises ProtocolError."""
        try:
            providers = build_providers(config, agent, http_client, own_http(agent, caller))
        except ProviderError as e:
            raise protocol.ProtocolError(
                protocol.ErrorCode.AGENT_UNAVAILABLE, f"this agent is not available: {e}"
            ) from None
        try:
            await check_addresses(agent, resolver, allowlist_of(agent, caller))
        except AddressRefused as e:
            if e.unresolved:  # a DNS failure may pass later: not the same as an address the server never calls
                raise protocol.ProtocolError(
                    protocol.ErrorCode.AGENT_UNAVAILABLE, "Can't look up this agent's address right now; try again.",
                    reason="url_unresolved",
                ) from None
            raise protocol.ProtocolError(
                protocol.ErrorCode.AGENT_UNAVAILABLE, f"This agent uses an address this server cannot call ({e}).",
                reason="url_not_public",
            ) from None
        kind = call_kind(agent.call_type)
        slot = slots.try_acquire(kind, fixed=caller.kind == "fixed")
        if slot is None:
            log.warning("call refused: %s calls at the limit", kind)
            raise protocol.ProtocolError(protocol.ErrorCode.BUSY, BUSY)
        return providers, slot

    async def send_callback(
        agent: CallAgent, caller: Caller, call_id: str, started: float, ended: float, entries: list[dict[str, Any]],
        text: str | None,
    ) -> None:
        """One `call.completed` to the agent's callback, after any call with speech (no body read, 3 attempts)."""
        callback = agent.spec.callback
        if callback is None or not any(e.get("text") for e in entries):
            return
        try:
            hook = build_provider(
                "callback", ProviderConfig(type="webhook", url=callback.url, headers=callback.headers), "webhook",
                own_http(agent, caller),
            )
        except ProviderError:
            log.warning("call %s: callback not usable", call_id)
            return
        body = protocol.call_completed(
            call_id=call_id, call_type=agent.call_type, agent=agent.event_agent(), language=agent.spec.language,
            text=text, started_at=started, ended_at=ended,
            entries=[{"role": e["role"], "text": e["text"], "at": protocol.iso(e["at"])} for e in entries if e["text"]],
        )
        result = await deliver(hook, body, idempotency_key=call_id, policy=delivery_policy)
        log.info("call %s: callback %s", call_id, "delivered" if result.delivered else f"failed ({result.error})")

    async def finish_one_way(call: OneWayCall, slot: Slot, caller: Caller, release: Callable[[], None]) -> None:
        try:
            result = await call.finish()
            log.info("call %s finished: %s", result.id, result.status)
        except BaseException:
            # Final either way, so the result expires like any other.
            results.update(call.record.id, status="failed", error="internal", finished_at=now())
            raise
        finally:
            slot.release()
            release()
        await send_callback(
            call.agent, caller, result.id, result.created_at, result.ended_at or now(), call_log_entries(call), result.text,
        )

    def call_log_entries(call: OneWayCall) -> list[dict[str, Any]]:
        return list(call._log.entries)

    async def one_way_call(
        ws: WebSocket, caller: Caller, agent: CallAgent, providers: OneWayProviders, slot: Slot,
        call_id: str, max_s: int, release: Callable[[], None],
    ) -> bool:
        """Records until hang-up (or the limit); transcription and delivery go on after the WebSocket closes, holding
        the call's slot and the caller's. True once they are handed over."""
        handed_over = False
        try:
            token = new_result_token()
            started = now()
            result = CallResult(id=call_id, call_type=agent.call_type, status="recording", created_at=started)
            results.open(result, token)
            call_log = CallLog(result, store=results, now=now)
            call = OneWayCall(
                agent, providers, build_vad(agent.spec.vad), call_log,
                max_call_ms=max_s * 1000, policy=delivery_policy, now=now,
            )
            transport = _WsTransport(ws)
            warming: asyncio.Task[None] | None = None

            async def on_audio(data: bytes) -> bool:
                call.on_audio(data)
                if call.captured:
                    await transport.send_json(protocol.call_captured(call_id, "limit"))
                return call.captured

            async def on_mute(muted: bool) -> None:
                call.on_mute(muted)

            try:
                await transport.send_json(protocol.session_ready(
                    secrets.token_hex(8), call_id, agent.summary(), "manual",
                    protocol.AudioFormat(sample_rate=protocol.INPUT_SAMPLE_RATE), result_token=token,
                ))
                log.info("call %s started: caller=%s type=%s", call_id, caller.identity, agent.call_type)
                warming = asyncio.create_task(warm_all(call_targets)) if call_targets else None
                # The heard audio is capped by the call itself; the wall clock gives it a minute more.
                if await pump_until(ws, transport, on_audio, on_mute, max_s + 60):
                    with suppress(Exception):
                        await transport.send_json(protocol.call_captured(call_id, "limit"))
            finally:
                if warming is not None and not warming.done():
                    warming.cancel()
                after_calls.spawn(finish_one_way(call, slot, caller, release))
                handed_over = True
                with suppress(Exception):
                    await ws.close(code=protocol.CLOSE_NORMAL)
                log.info("call %s recorded (%.0f s)", call_id, now() - started)
        finally:
            if not handed_over:
                slot.release()
                release()
        return handed_over

    async def conversation_call(
        ws: WebSocket, caller: Caller, agent: CallAgent, providers: ProviderSet, slot: Slot,
        turn_end: protocol.TurnEnd, call_id: str, max_s: int,
    ) -> None:
        transport = _WsTransport(ws)
        try:
            started = now()
            call_log = CallLog(CallResult(id=call_id, call_type=agent.call_type, status="recording", created_at=started),
                               now=now)
            session = CallSession(
                agent.spec, providers, build_vad(agent.spec.vad), transport, turn_end=turn_end, record=call_log.add,
            )
            warming: asyncio.Task[None] | None = None

            async def on_audio(data: bytes) -> bool:
                await session.on_audio(data)
                return False

            try:
                await transport.send_json(protocol.session_ready(
                    secrets.token_hex(8), call_id, agent.summary(), turn_end,
                    protocol.AudioFormat(sample_rate=providers.tts.sample_rate),
                ))
                log.info("call %s started: caller=%s type=conversation turn_end=%s", call_id, caller.identity, turn_end)
                warming = asyncio.create_task(warm_all(call_targets)) if call_targets else None
                if await pump_until(ws, transport, on_audio, session.on_mute, max_s):
                    log.info("call %s cut at the limit", call_id)
                    with suppress(Exception):
                        await transport.send_json(protocol.call_captured(call_id, "limit"))
            finally:
                if warming is not None and not warming.done():
                    warming.cancel()
                await session.close()
                slot.release()
                ended = now()
                with suppress(Exception):
                    await ws.close(code=protocol.CLOSE_NORMAL)
                log.info("call %s ended (%.0f s)", call_id, ended - started)
                if agent.spec.callback is not None:
                    after_calls.spawn(send_callback(agent, caller, call_id, started, ended, call_log.entries, None))
        finally:
            slot.release()

    @app.websocket("/v1/call")
    async def call(ws: WebSocket) -> None:
        offered = ws.scope.get("subprotocols") or []
        await ws.accept(subprotocol=protocol.SUBPROTOCOL if protocol.SUBPROTOCOL in offered else None)
        # Browsers always send Origin, native apps never do: a page of another site cannot open a call.
        if not origin_allowed(ws.headers.get("origin"), ws.headers.get("host"), allowed):
            with suppress(Exception):
                await ws.close(code=protocol.CLOSE_FORBIDDEN_ORIGIN)
            return
        try:
            ip = client_ip.of(ws.client.host if ws.client else None, ws.headers)
        except MissingClientIp:
            # As in REST (400): a trusted proxy that leaves out the client's address gets no call, and the call is
            # never let through without the per-address limit.
            log.warning("call refused: a trusted proxy sent no %s header", config.server.client_ip_header)
            await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.BAD_MESSAGE, "The client address is missing."))
            return
        if not handshake_limit.allow(ip):
            await fatal(ws, protocol.ProtocolError(protocol.ErrorCode.RATE_LIMITED, "Too many calls; try again later."))
            return
        # The credential is checked before any frame is read: a caller that cannot be verified never gets to send an
        # agent (with its keys) to this server.
        credential = websocket_credential(ws.headers.get("authorization"), offered)
        caller = await auth.authenticate(credential, consume=True)
        if caller is None:
            with suppress(Exception):
                await ws.close(code=protocol.CLOSE_UNAUTHORIZED)
            return
        # A caller's call counts from here, before its first frame.
        refused, release = caller_limits.try_open(caller.identity)
        if refused is not None:
            log.info("call refused: caller=%s %s", caller.identity, refused)
            message = BUSY if refused == "busy" else "Too many calls for now; try again later."
            await fatal(ws, protocol.ProtocolError(refused, message))
            return
        handed_over = False
        try:
            handed_over = await opened_call(ws, caller, credential, release)
        finally:
            if not handed_over:
                release()

    async def opened_call(ws: WebSocket, caller: Caller, credential: str | None, release: Callable[[], None]) -> bool:
        """Runs the call; True when a one-way call's processing took over the caller's slot (released when done)."""
        start = await receive_start(ws)
        if start is None:
            return False
        try:
            agent = resolve_agent(start)
            grant = caller.grant
            # A token for a server agent calls that agent; a token for an account's agent calls it inline only.
            if grant is not None and grant.shared_slug != agent.slug:
                raise protocol.ProtocolError(
                    protocol.ErrorCode.INVALID_AGENT, "this call was authorized for another agent"
                )
            providers, slot = await admit(agent, caller)
        except protocol.ProtocolError as e:
            log.info("call refused: caller=%s code=%s", caller.identity, e.code)
            await fatal(ws, e)
            return False
        # A Cloud call keeps the id the Cloud gave it, and its time is the plan's (max_s) within the server's limit.
        call_id = grant.call_id if grant is not None else new_call_id()
        limit = config.limits.max_one_way_call_s if agent.one_way else config.limits.max_conversation_s
        max_s = min(limit, grant.max_s) if grant is not None else limit
        watcher = asyncio.create_task(watch_revocation(ws, credential)) if caller.kind == "paired" else None
        try:
            if agent.one_way:
                assert isinstance(providers, OneWayProviders)
                return await one_way_call(ws, caller, agent, providers, slot, call_id, max_s, release)
            else:
                assert isinstance(providers, ProviderSet)
                await conversation_call(
                    ws, caller, agent, providers, slot, start.turn_end or agent.spec.turn_end, call_id, max_s
                )
        finally:
            if watcher is not None:
                watcher.cancel()
        return False

    async def watch_revocation(ws: WebSocket, credential: str | None) -> None:
        """Closes the call (4401) once its paired token is revoked."""
        while True:
            await asyncio.sleep(REVOCATION_CHECK_S)
            if await auth.authenticate(credential) is None:
                log.info("call closed: its token was revoked")
                with suppress(Exception):
                    await ws.close(code=protocol.CLOSE_UNAUTHORIZED)
                return

    if config.server.web_dir is not None:
        # Last: the API routes above always win over the client's files.
        from .web import install

        install(app, config.server.web_dir)

    if config.server.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=config.server.cors_origins,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
            allow_credentials=False,
            max_age=600,
        )
    app.add_middleware(BodyLimit)
    app.add_middleware(SecurityHeaders)
    return app
