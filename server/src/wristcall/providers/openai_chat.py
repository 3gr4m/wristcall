"""OpenAI-compatible responder: POST {base_url}/chat/completions with streaming (LiteLLM, OpenAI, Ollama, vLLM)."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from . import ProviderError, auth_headers, register

# Raw bytes of one answer's stream; a longer answer ends with an error after what was already said.
MAX_STREAM = 256 * 1024


async def _lines(r: httpx.Response) -> AsyncIterator[str]:
    """The stream's lines, with the whole stream capped at MAX_STREAM bytes (aiter_lines has no limit)."""
    seen = 0
    pending = b""
    async for chunk in r.aiter_bytes():
        seen += len(chunk)
        if seen > MAX_STREAM:
            raise ProviderError("responder answer too large")
        pending += chunk
        *complete, pending = pending.split(b"\n")
        for line in complete:
            yield line.rstrip(b"\r").decode("utf-8", errors="replace")
    if pending:
        yield pending.decode("utf-8", errors="replace")


@register("openai_chat", "responder")
class OpenAIChat:
    def __init__(self, options: dict[str, Any], http: httpx.AsyncClient) -> None:
        self._http = http
        self._url = str(options["base_url"]).rstrip("/") + "/chat/completions"
        self._model = str(options["model"])
        self._headers = auth_headers(options.get("api_key"))
        self._extra = dict(options.get("extra_body") or {})

    async def respond(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        body = {"model": self._model, "messages": messages, "stream": True, **self._extra}
        try:
            async with self._http.stream("POST", self._url, json=body, headers=self._headers) as r:
                if r.status_code >= 400:
                    raise ProviderError(f"responder returned HTTP {r.status_code}")
                async for line in _lines(r):
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    if chunk.get("error"):
                        raise ProviderError("responder sent an error in its stream")
                    for choice in chunk.get("choices") or []:
                        content = (choice.get("delta") or {}).get("content")
                        if content:
                            yield content
        except httpx.HTTPError as e:
            raise ProviderError(f"responder unreachable ({type(e).__name__})") from None
