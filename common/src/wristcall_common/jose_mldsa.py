"""ML-DSA (FIPS 204) for JOSE (RFC 9964): the JWS algorithms `ML-DSA-44`, `ML-DSA-65` and `ML-DSA-87` for PyJWT, and
their public keys as JWK (`kty` `AKP`, `alg`, `pub` the raw public key in base64url).

PyJWT has no ML-DSA yet; pyca/cryptography has it since 48.0 (OpenSSL 3.5 or later, which its wheels carry). The
algorithms are registered with PyJWT on import when cryptography has them; without them `ALGORITHMS` is empty, ES256
and the rest keep working, and an ML-DSA key or token is refused like any unknown one. Signatures are pure ML-DSA over
the JWS signing input with an empty context, as RFC 9964 requires.
"""

import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.exceptions import InvalidSignature
from jwt.algorithms import Algorithm

KEY_TYPE = "AKP"

try:
    from cryptography.hazmat.primitives.asymmetric import mldsa
except ImportError:  # cryptography before 48.0
    ALGORITHMS: dict[str, tuple[type, type]] = {}
else:
    ALGORITHMS = {
        "ML-DSA-44": (mldsa.MLDSA44PrivateKey, mldsa.MLDSA44PublicKey),
        "ML-DSA-65": (mldsa.MLDSA65PrivateKey, mldsa.MLDSA65PublicKey),
        "ML-DSA-87": (mldsa.MLDSA87PrivateKey, mldsa.MLDSA87PublicKey),
    }


def algorithm_of(key: Any) -> str | None:
    """The JWS algorithm of an ML-DSA key (private or public), None for any other key."""
    for name, (private, public) in ALGORITHMS.items():
        if isinstance(key, (private, public)):
            return name
    return None


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def public_jwk(key: Any) -> dict[str, Any]:
    """The public JWK of an ML-DSA key: `kty`, `alg` and `pub` (never `priv`)."""
    alg = algorithm_of(key)
    if alg is None:
        raise ValueError("not an ML-DSA key")
    public = key if isinstance(key, ALGORITHMS[alg][1]) else key.public_key()
    return {"kty": KEY_TYPE, "alg": alg, "pub": _b64(public.public_bytes_raw())}


def public_key_from_jwk(jwk: Any) -> Any:
    """The ML-DSA public key of an `AKP` JWK. ValueError for anything else: another key type, an algorithm this
    cryptography lacks, a bad `pub`, or a private key (a JWKS publishes public keys only)."""
    if not isinstance(jwk, dict) or jwk.get("kty") != KEY_TYPE or "priv" in jwk:
        raise ValueError("not a public AKP key")
    alg, pub = jwk.get("alg"), jwk.get("pub")
    if alg not in ALGORITHMS or not isinstance(pub, str) or not pub.isascii():
        raise ValueError("unsupported AKP key")
    try:
        raw = base64.b64decode(pub + "=" * (-len(pub) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("bad AKP public key") from None
    return ALGORITHMS[alg][1].from_public_bytes(raw)  # ValueError for a wrong length


@dataclass(frozen=True)
class PublicJWK:
    """An `AKP` key of a JWKS, with the two attributes the verifiers read from a `jwt.PyJWK` (which knows no AKP)."""

    algorithm_name: str
    key: Any

    @classmethod
    def from_dict(cls, jwk: Any) -> "PublicJWK":
        key = public_key_from_jwk(jwk)
        return cls(algorithm_name=jwk["alg"], key=key)


class MLDSAAlgorithm(Algorithm):
    """One ML-DSA parameter set as a PyJWT algorithm. Keys are cryptography objects only, never bytes or PEM."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._private, self._public = ALGORITHMS[name]

    def prepare_key(self, key: Any) -> Any:
        if not isinstance(key, (self._private, self._public)):
            raise jwt.InvalidKeyError(f"expected an {self.name} key")
        return key

    def sign(self, msg: bytes, key: Any) -> bytes:
        if not isinstance(key, self._private):
            raise jwt.InvalidKeyError(f"expected an {self.name} private key")
        return key.sign(msg)  # empty context (RFC 9964)

    def verify(self, msg: bytes, key: Any, sig: bytes) -> bool:
        public = key.public_key() if isinstance(key, self._private) else key
        if not isinstance(public, self._public):
            return False
        try:
            public.verify(sig, msg)
        except InvalidSignature:
            return False
        return True

    @staticmethod
    def to_jwk(key_obj: Any, as_dict: bool = False) -> Any:
        jwk = public_jwk(key_obj)
        return jwk if as_dict else json.dumps(jwk)

    @staticmethod
    def from_jwk(jwk: Any) -> Any:
        return public_key_from_jwk(json.loads(jwk) if isinstance(jwk, str) else jwk)


def _register() -> None:
    for name in ALGORITHMS:
        try:
            jwt.register_algorithm(name, MLDSAAlgorithm(name))
        except ValueError:  # already registered: by an earlier import, or by a PyJWT that has it
            pass


_register()
