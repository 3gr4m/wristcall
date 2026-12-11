"""Identifier and secret formats shared by the server, the Cloud and the clients.

| Format | What | Randomness |
|---|---|---|
| `c_` + 26 base32 | a call (created by the server, or by the Cloud for an authorized call) | 130 bits |
| `srv_` + 16 base32 | a server registered in the Cloud | 80 bits |
| `tk_` + 8 base32 | a paired token's public id (shown and revoked by the operator) | 40 bits |
| `wct_` + 43 base64url | a server token (fixed or paired) | 256 bits |
| 43 base64url | a one-way call's result token | 256 bits |
"""

import base64
import re
import secrets

CALL_ID = re.compile(r"^c_[a-z2-7]{26}$")
SERVER_ID = re.compile(r"^srv_[a-z2-7]{16}$")
TOKEN_ID = re.compile(r"^tk_[a-z2-7]{8}$")
SERVER_TOKEN = re.compile(r"^wct_[A-Za-z0-9_-]{43}$")
RESULT_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
TOKEN_PREFIX = "wct_"


def _base32(chars: int) -> str:
    raw = secrets.token_bytes((chars * 5 + 7) // 8)
    return base64.b32encode(raw).decode("ascii").lower()[:chars]


def new_call_id() -> str:
    return "c_" + _base32(26)


def new_server_id() -> str:
    return "srv_" + _base32(16)


def new_token_id() -> str:
    return "tk_" + _base32(8)


def new_server_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def new_result_token() -> str:
    return secrets.token_urlsafe(32)


def is_call_id(value: object) -> bool:
    return isinstance(value, str) and CALL_ID.fullmatch(value) is not None


def is_server_id(value: object) -> bool:
    return isinstance(value, str) and SERVER_ID.fullmatch(value) is not None
