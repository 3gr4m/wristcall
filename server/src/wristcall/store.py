"""The two small files the server and the CLI share in the data directory: paired tokens and pending pairing codes.

The CLI runs in another process (`docker compose exec server wristcall pair`), so the files are the channel between
the two. Every change happens under an exclusive `fcntl` lock on a sibling `.lock` file, reading the file again
under the lock, and is written by `rename` of a complete temporary file (mode 0600): a reader never sees half a file,
and two writers never lose each other's change. Only hashes are written, never a token or a code.

| File | Contents |
|---|---|
| `tokens.json` | `{"tokens": [{"id": "tk_...", "name", "sha256", "created_at"}]}` |
| `otp.json` | `{"pending": [{"sha256", "name", "expires_at"}]}` |
"""

import fcntl
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from wristcall_common.ids import new_server_token, new_token_id

log = logging.getLogger("wristcall.store")

# Crockford base32: no I, L, O or U. A code is 10 symbols (50 bits), shown as two groups of five.
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 10
MAX_PENDING_CODES = 5
MAX_CODE_TTL_S = 15 * 60
_CONFUSABLE = str.maketrans({"O": "0", "I": "1", "L": "1"})


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def new_code() -> str:
    return "".join(secrets.choice(CROCKFORD) for _ in range(CODE_LENGTH))


def format_code(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def normalize_code(raw: str) -> str | None:
    """A typed code in canonical form (dashes and spaces dropped, upper case, O→0, I/L→1); None when it cannot be one."""
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    code = "".join(raw.split()).replace("-", "").upper().translate(_CONFUSABLE)
    if len(code) != CODE_LENGTH or any(c not in CROCKFORD for c in code):
        return None
    return code


def _loads(raw: bytes) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


class JsonFile:
    def __init__(self, path: Path, empty: Callable[[], dict[str, Any]]) -> None:
        self.path = Path(path)
        self._empty = empty

    def read(self) -> dict[str, Any]:
        """The file's contents; empty when absent. Raises ValueError when it is not valid JSON of the right shape."""
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty()
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f"{self.path.name} is not a JSON object")
        return data

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def write(self, data: dict[str, Any]) -> None:
        """Replaces the file at once (call under `locked`)."""
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o600)
                json.dump(data, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with _ignore(OSError):
                os.unlink(tmp)
            raise


@contextmanager
def _ignore(*errors: type[BaseException]) -> Iterator[None]:
    try:
        yield
    except errors:
        pass


@dataclass(frozen=True)
class PairedToken:
    id: str
    name: str
    sha256: str
    created_at: float


class TokenLimit(Exception):
    pass


class PairedTokens:
    """`tokens.json`. Every check reads the file (a few KB) and parses it again only when its bytes changed, so a
    revocation by the CLI is seen at once, without a restart (file stamps alone can miss two writes in one clock tick).
    """

    def __init__(self, data_dir: Path, *, now: Callable[[], float] = time.time) -> None:
        self._file = JsonFile(Path(data_dir) / "tokens.json", lambda: {"tokens": []})
        self._now = now
        self._raw: bytes | None = None
        self._by_hash: dict[str, PairedToken] = {}

    def _parse(self, data: dict[str, Any]) -> list[PairedToken]:
        out = []
        for t in data.get("tokens", []):
            if isinstance(t, dict):
                try:
                    out.append(PairedToken(str(t["id"]), str(t["name"]), str(t["sha256"]), float(t["created_at"])))
                except (KeyError, TypeError, ValueError):
                    continue
        return out

    def list(self) -> list[PairedToken]:
        return self._parse(self._file.read())

    def by_hash(self, digest: str) -> PairedToken | None:
        try:
            raw = self._file.path.read_bytes()
        except FileNotFoundError:
            raw = b""
        except OSError:
            raw = self._raw or b""
        if raw != self._raw:
            try:
                tokens = self._parse(_loads(raw)) if raw else []
            except ValueError:
                # Broken (writes are atomic, so this is rare): keep what was read before.
                log.warning("tokens.json could not be read; keeping the tokens read before")
                tokens = list(self._by_hash.values())
            else:
                self._raw = raw
            self._by_hash = {t.sha256: t for t in tokens}
        for known, token in self._by_hash.items():
            if hmac.compare_digest(known, digest):
                return token
        return None

    def add(self, name: str, *, max_tokens: int) -> tuple[str, PairedToken]:
        """A new paired token (returned once) and its record. Raises TokenLimit."""
        with self._file.locked():
            data = self._file.read()
            tokens = data.setdefault("tokens", [])
            if len(tokens) >= max_tokens:
                raise TokenLimit(f"this server already has {len(tokens)} paired tokens (access.max_paired_tokens)")
            token = new_server_token()
            record = PairedToken(new_token_id(), name, sha256_hex(token), self._now())
            tokens.append(record.__dict__)
            self._file.write(data)
        return token, record

    def revoke(self, token_id: str) -> bool:
        with self._file.locked():
            data = self._file.read()
            before = data.get("tokens", [])
            after = [t for t in before if not (isinstance(t, dict) and t.get("id") == token_id)]
            if len(after) == len(before):
                return False
            data["tokens"] = after
            self._file.write(data)
        return True


class CodeLimit(Exception):
    pass


@dataclass(frozen=True)
class IssuedCode:
    code: str
    name: str
    expires_at: float


class PairingCodes:
    """`otp.json`: pending codes by hash. A code is single use: it is found and removed under the same lock."""

    def __init__(self, data_dir: Path, *, now: Callable[[], float] = time.time) -> None:
        self._file = JsonFile(Path(data_dir) / "otp.json", lambda: {"pending": []})
        self._now = now

    def _live(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        now = self._now()
        return [
            p for p in data.get("pending", [])
            if isinstance(p, dict) and isinstance(p.get("expires_at"), (int, float)) and p["expires_at"] > now
            and isinstance(p.get("sha256"), str)
        ]

    def issue(self, name: str, ttl_s: float) -> IssuedCode:
        """A new code (returned once; only its hash is kept). Raises CodeLimit with 5 codes pending."""
        ttl_s = min(max(ttl_s, 60.0), MAX_CODE_TTL_S)
        with self._file.locked():
            pending = self._live(self._file.read())
            if len(pending) >= MAX_PENDING_CODES:
                raise CodeLimit(f"{MAX_PENDING_CODES} pairing codes are already pending; wait for one to expire")
            code = new_code()
            issued = IssuedCode(code, name, self._now() + ttl_s)
            pending.append({"sha256": sha256_hex(code), "name": name, "expires_at": issued.expires_at})
            self._file.write({"pending": pending})
        return issued

    def purge(self) -> None:
        """Drops expired codes (at start)."""
        with self._file.locked():
            try:
                data = self._file.read()
            except ValueError:
                data = {"pending": []}
            self._file.write({"pending": self._live(data)})

    def redeem(self, code: str, tokens: PairedTokens, *, max_tokens: int) -> tuple[str, PairedToken] | None:
        """Exchanges a code for a new paired token, once. None for an unknown, expired or used code.
        Raises TokenLimit (the code then stays pending)."""
        digest = sha256_hex(code)
        with self._file.locked():
            data = self._file.read()
            pending = self._live(data)
            match = next((p for p in pending if hmac.compare_digest(p["sha256"], digest)), None)
            if match is None:
                if len(pending) != len(data.get("pending", [])):
                    self._file.write({"pending": pending})  # expired codes go at every look
                return None
            token, record = tokens.add(str(match.get("name") or "paired"), max_tokens=max_tokens)
            self._file.write({"pending": [p for p in pending if p is not match]})
        return token, record
