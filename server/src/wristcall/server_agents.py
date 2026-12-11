"""Server agents edited from the web app by an admin token, kept in `data_dir/agents.json` (mode 0600).

They differ from the agents in the config file on purpose: they are the owner's input through a browser, so they are
treated like a caller's own agent. Their endpoints follow the address rules with the allowlist of the token that
saved them (`editor`), `${VAR}` is never expanded (refused), and their secrets are stored here and shown as `***`.
An agent of the config file with the same slug always wins and cannot be edited here.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from wristcall_common.agent_spec import has_placeholder, pydantic_message, redact, restore_redacted

from .config import SharedAgent, has_env_reference
from .store import JsonFile


class AgentInputError(ValueError):
    """An agent the web app sent that cannot be saved; the message never quotes a value."""


@dataclass(frozen=True)
class StoredAgent:
    slug: str
    agent: SharedAgent
    editor: str
    updated_at: float


class ServerAgentStore:
    def __init__(self, data_dir: Path, *, now: Callable[[], float] = time.time) -> None:
        self._file = JsonFile(Path(data_dir) / "agents.json", lambda: {"agents": {}})
        self._now = now
        self._raw: bytes | None = None
        self._cache: dict[str, StoredAgent] = {}

    def all(self) -> dict[str, StoredAgent]:
        """Every stored agent; the file is parsed again when its bytes changed. A broken entry is skipped."""
        try:
            raw = self._file.path.read_bytes()
        except FileNotFoundError:
            raw = b""
        except OSError:
            return dict(self._cache)
        if raw != self._raw:
            try:
                data = json.loads(raw) if raw else {"agents": {}}
            except ValueError:
                return dict(self._cache)
            self._cache = self._parse(data) if isinstance(data, dict) else {}
            self._raw = raw
        return dict(self._cache)

    def get(self, slug: str) -> StoredAgent | None:
        return self.all().get(slug)

    @staticmethod
    def _parse(data: dict[str, Any]) -> dict[str, StoredAgent]:
        out: dict[str, StoredAgent] = {}
        agents = data.get("agents")
        for slug, raw in (agents.items() if isinstance(agents, dict) else []):
            if not isinstance(raw, dict):
                continue
            try:
                agent = SharedAgent.model_validate(raw.get("agent"))
                out[slug] = StoredAgent(slug, agent, str(raw["editor"]), float(raw.get("updated_at", 0)))
            except (ValidationError, KeyError, TypeError, ValueError):
                continue
        return out

    def parse_input(self, body: Any, current: StoredAgent | None) -> SharedAgent:
        """The agent a PUT body describes. `***` keeps the stored secret; `${VAR}` is refused. Raises AgentInputError."""
        if not isinstance(body, dict):
            raise AgentInputError("the body must be a JSON object")
        if has_env_reference(body):
            raise AgentInputError("${VAR} references are only read from the config file")
        if current is not None:
            body = restore_redacted(body, _same_endpoints(body, current.agent.model_dump(mode="json")))
        if has_placeholder(body):
            raise AgentInputError("'***' only keeps a secret already stored for this agent")
        try:
            return SharedAgent.model_validate(body)
        except ValidationError as e:
            raise AgentInputError(pydantic_message(e)) from None
        except ValueError as e:
            raise AgentInputError(str(e)) from None

    def put(self, slug: str, agent: SharedAgent, editor: str) -> StoredAgent:
        stored = StoredAgent(slug, agent, editor, self._now())
        with self._file.locked():
            data = self._file.read()
            agents = data.get("agents") if isinstance(data.get("agents"), dict) else {}
            agents[slug] = {"agent": agent.model_dump(mode="json"), "editor": editor, "updated_at": stored.updated_at}
            self._file.write({"agents": agents})
        return stored

    def delete(self, slug: str) -> bool:
        with self._file.locked():
            data = self._file.read()
            agents = data.get("agents") if isinstance(data.get("agents"), dict) else {}
            if slug not in agents:
                return False
            del agents[slug]
            self._file.write({"agents": agents})
        return True


_ENDPOINT_FIELDS = ("stt", "action", "tts", "callback")
_IDENTITY = ("type", "provider", "url", "base_url")


def _same_endpoints(body: dict[str, Any], stored: dict[str, Any]) -> dict[str, Any]:
    """The stored agent, without the endpoints the body points somewhere else: `***` keeps a secret only for the same
    type and address, so a stored key is never sent to a new URL."""
    new_spec = body.get("spec") if isinstance(body.get("spec"), dict) else {}
    old_spec = dict(stored.get("spec") or {})
    for field in _ENDPOINT_FIELDS:
        new, old = new_spec.get(field), old_spec.get(field)
        if not isinstance(new, dict) or not isinstance(old, dict) or any(new.get(k) != old.get(k) for k in _IDENTITY):
            old_spec.pop(field, None)
    return {**stored, "spec": old_spec}


def agent_detail(slug: str, agent: SharedAgent, source: str) -> dict[str, Any]:
    """What an admin sees: everything, secrets as `***`."""
    return {
        "slug": slug,
        "display_name": agent.display_name,
        "icon": agent.icon,
        "color": agent.color,
        "call_type": agent.call_type,
        "source": source,
        "spec": redact(agent.spec.model_dump(mode="json")),
    }
