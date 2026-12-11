"""wristcall CLI: serve, check the config, make tokens. In a container: `docker compose exec server wristcall ...`."""

import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn

from .config import AppConfig, ConfigError, load_config
from .providers import ProviderError

app = typer.Typer(help="wristcall: a voice call server for your agents.", no_args_is_help=True)
token_app = typer.Typer(help="Fixed tokens (written in the config by their hash).", no_args_is_help=True)
tokens_app = typer.Typer(help="The tokens that may call this server: list, revoke a paired one.")
app.add_typer(token_app, name="token")
app.add_typer(tokens_app, name="tokens")

DEFAULT_CONFIG = Path("/config/wristcall.yaml")
ConfigOpt = Annotated[
    Path, typer.Option("--config", "-c", envvar="WRISTCALL_CONFIG", help="wristcall.yaml file.")
]


def _load(path: Path) -> AppConfig:
    try:
        return load_config(path)
    except ConfigError as e:
        typer.echo(f"config error: {e}", err=True)
        raise typer.Exit(2) from None


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )


def _loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


def warnings_for(cfg: AppConfig, host: str) -> list[str]:
    """What an operator should hear at every start (not errors: the server still starts)."""
    out: list[str] = []
    if not _loopback(host) and not any(u.startswith("https://") for u in cfg.server.public_urls):
        out.append(
            f"listening on {host} with no https URL in server.public_urls: anyone who reaches this port can try to "
            "pair or call; put TLS in front (tailscale serve or a reverse proxy) and list its URL"
        )
    return out


@app.command()
def serve(
    config: ConfigOpt = DEFAULT_CONFIG,
    host: Annotated[str | None, typer.Option(help="Address to listen on (default: server.host, 127.0.0.1).")] = None,
    port: Annotated[int | None, typer.Option(help="Port (default: server.port, 8080).")] = None,
    web_dir: Annotated[Path | None, typer.Option("--web-dir", help="The built call client to serve.")] = None,
) -> None:
    """Starts the HTTP/WebSocket server."""
    from .app import create_app

    cfg = _load(config)
    if web_dir is not None:
        cfg = cfg.model_copy(update={"server": cfg.server.model_copy(update={"web_dir": web_dir})})
    configure_logging()
    listen = host or cfg.server.host
    for warning in warnings_for(cfg, listen):
        logging.getLogger("wristcall").warning("%s", warning)
    try:
        application = create_app(cfg)
    except ProviderError as e:
        typer.echo(f"config error: {e}", err=True)
        raise typer.Exit(2) from None
    options: dict[str, Any] = dict(
        host=listen,
        port=port or cfg.server.port,
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
        # The client's address comes from server.trusted_proxies, never from uvicorn's own proxy handling.
        proxy_headers=False,
        server_header=False,
        # No access log: it would carry addresses and paths; the server logs calls itself, without secrets.
        access_log=False,
        log_level="info",
        ws_max_size=64 * 1024,
        timeout_keep_alive=5,
        # On SIGTERM open calls get 30 s; one-way processing then has its own grace (90 s) before the process ends.
        timeout_graceful_shutdown=30,
    )
    uvicorn.run(application, **options)


def orphaned_agents(cfg: AppConfig) -> list[str]:
    """Web app agents whose saving token is no longer an admin token of the config (they lose its private reach)."""
    from .server_agents import ServerAgentStore

    try:
        stored = ServerAgentStore(cfg.server.data_dir).all()
    except OSError:
        return []
    return sorted(slug for slug, agent in stored.items() if not cfg.access.is_admin(agent.editor))


@app.command()
def check(config: ConfigOpt = DEFAULT_CONFIG) -> None:
    """Validates the config and shows what the server would warn about."""
    cfg = _load(config)
    for warning in warnings_for(cfg, cfg.server.host):
        typer.echo(f"warning: {warning}")
    for slug in orphaned_agents(cfg):
        typer.echo(f"warning: web app agent {slug!r} was saved by a token that is no longer an admin token; "
                   "it reaches public addresses only until an admin saves it again")
    typer.echo(
        f"config ok: {len(cfg.access.tokens)} fixed token(s), {len(cfg.providers)} provider(s), "
        f"{len(cfg.shared_agents)} server agent(s)"
    )
    from . import __version__

    typer.echo(f"wristcall {__version__}")
    if cfg.cloud is not None:
        import asyncio

        import httpx
        from wristcall_common.call_token import CallTokenVerifier
        from wristcall_common.oidc import OidcUnavailable

        async def keys() -> list[str]:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
                verifier = CallTokenVerifier(cfg.cloud.issuer, cfg.cloud.server_id, cfg.server.public_urls, http)
                return await verifier.fetch_key_ids()

        try:
            typer.echo(f"cloud {cfg.cloud.issuer} ({cfg.cloud.server_id}): key ids {', '.join(asyncio.run(keys())) or 'none'}")
        except OidcUnavailable as e:
            typer.echo(f"warning: cloud keys unavailable: {e}")


@token_app.command("new")
def token_new(
    name: Annotated[str, typer.Option("--name", "-n", help="Who the token is for (letters, digits, . _ -).")],
    admin: Annotated[bool, typer.Option(help="May edit the server agents from the web app.")] = False,
) -> None:
    """Prints a new fixed token and the line to add under access.tokens. The server keeps only its hash."""
    from .auth import hash_token, new_token
    from .config import FixedToken

    try:
        FixedToken(name=name, sha256="0" * 64)
    except Exception:
        typer.echo("error: the name must be 1 to 32 lowercase letters, digits, '.', '_' or '-'", err=True)
        raise typer.Exit(2) from None
    token, digest = new_token()
    assert hash_token(token) == digest
    typer.echo(f"Token (shown once; give it to the client): {token}")
    typer.echo("Add to wristcall.yaml under access.tokens, then restart the server:")
    typer.echo(f'  - {{name: {name}, sha256: "{digest}"' + (", admin: true}" if admin else "}"))


def _ttl(value: str) -> float:
    m = re.fullmatch(r"\s*(\d+)\s*(s|m|min)?\s*", value)
    if not m:
        raise typer.BadParameter("use seconds or minutes, e.g. 600 or 10m")
    seconds = int(m.group(1)) * (60 if m.group(2) in ("m", "min") else 1)
    if not 60 <= seconds <= 15 * 60:
        raise typer.BadParameter("between 1 and 15 minutes")
    return float(seconds)


@app.command()
def pair(
    config: ConfigOpt = DEFAULT_CONFIG,
    name: Annotated[str, typer.Option("--name", "-n", help="Whose device this is (shown by `wristcall tokens`).")] = "paired",
    ttl: Annotated[str, typer.Option(help="How long the code is valid: 1 to 15 minutes.")] = "10m",
) -> None:
    """Prints a one-time pairing code (and a QR code with a link) that a client exchanges for a token of its own."""
    from .store import CodeLimit, PairingCodes, format_code

    cfg = _load(config)
    if not cfg.access.pairing:
        typer.echo("error: pairing is off on this server (access.pairing: false)", err=True)
        raise typer.Exit(1)
    clean = " ".join(name.split())[:64]
    if not clean or not clean.isprintable():
        typer.echo("error: the name must be printable text", err=True)
        raise typer.Exit(2)
    try:
        issued = PairingCodes(cfg.server.data_dir).issue(clean, _ttl(ttl))
    except CodeLimit as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from None
    except typer.BadParameter as e:
        typer.echo(f"error: --ttl: {e}", err=True)
        raise typer.Exit(2) from None
    until = datetime.fromtimestamp(issued.expires_at).strftime("%H:%M")
    # "Pairing code:" starts the line: scripts and the apps' integration tests read it.
    typer.echo(f"Pairing code: {format_code(issued.code)}")
    typer.echo(f"For: {clean}. Valid until {until} ({round((issued.expires_at - time.time()) / 60)} min), once.")
    if cfg.server.public_urls:
        import segno

        # The code goes in the fragment: browsers never send it to the server, so it stays out of proxy logs.
        link = f"{cfg.server.public_urls[0]}/#pair={issued.code}"
        typer.echo(f"Link: {link}")
        qr = segno.make(link, error="m")
        qr.terminal(compact=True)
    else:
        typer.echo("No server.public_urls: type the code in the app, with this server's address.")


@tokens_app.callback(invoke_without_command=True)
def tokens_list(ctx: typer.Context, config: ConfigOpt = DEFAULT_CONFIG) -> None:
    """Lists fixed and paired tokens (never their hashes)."""
    if ctx.invoked_subcommand is not None:
        return
    from .store import PairedTokens

    cfg = _load(config)
    for t in cfg.access.tokens:
        typer.echo(f"fixed   {t.name}" + ("  (admin)" if t.admin else ""))
    for p in PairedTokens(cfg.server.data_dir).list():
        created = datetime.fromtimestamp(p.created_at).strftime("%Y-%m-%d %H:%M")
        typer.echo(f"paired  {p.id}  {p.name}  (since {created})")


@tokens_app.command("revoke")
def tokens_revoke(token_id: str, config: ConfigOpt = DEFAULT_CONFIG) -> None:
    """Revokes a paired token (tk_...). Its open calls end within 15 s. Fixed tokens: remove the line and restart."""
    from .store import PairedTokens

    cfg = _load(config)
    if not PairedTokens(cfg.server.data_dir).revoke(token_id):
        typer.echo(f"error: no paired token {token_id}", err=True)
        raise typer.Exit(1)
    typer.echo(f"revoked {token_id}")
