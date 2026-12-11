"""STT OpenAI-compatible: POST {base_url}/audio/transcriptions (Speaches, OpenAI, Groq)."""

import json
from typing import Any

import httpx

from . import ProviderError, auth_headers, register

# The transcription is read whole, up to this size.
MAX_RESPONSE = 1024 * 1024


def _form_value(v: Any) -> str:
    return str(v).lower() if isinstance(v, bool) else str(v)


@register("openai_stt", "stt")
class OpenAIStt:
    def __init__(self, options: dict[str, Any], http: httpx.AsyncClient) -> None:
        self._http = http
        self._url = str(options["base_url"]).rstrip("/") + "/audio/transcriptions"
        self._model = str(options["model"])
        self._headers = auth_headers(options.get("api_key"))
        self._extra = {k: _form_value(v) for k, v in (options.get("extra_form") or {}).items()}

    async def transcribe(self, wav: bytes, language: str) -> str:
        data = {"model": self._model, "language": language, "response_format": "json", **self._extra}
        try:
            async with self._http.stream(
                "POST", self._url, data=data, files={"file": ("turn.wav", wav, "audio/wav")}, headers=self._headers
            ) as r:
                if r.status_code >= 400:
                    raise ProviderError(f"STT returned HTTP {r.status_code}")
                raw = bytearray()
                async for chunk in r.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE:
                        raise ProviderError("STT response too large")
        except httpx.HTTPError as e:
            raise ProviderError(f"STT unreachable ({type(e).__name__})") from None
        try:
            payload = json.loads(bytes(raw))
        except ValueError:
            raise ProviderError("STT returned an invalid response") from None
        if not isinstance(payload, dict):
            raise ProviderError("STT returned an invalid response")
        return str(payload.get("text") or "").strip()
