"""ML-DSA (RFC 9964) tokens: the JWK format, and the OIDC verifier with a JWKS of several algorithms (ES256 next to
ML-DSA, as the Cloud publishes while it moves to post-quantum signatures)."""

import base64
import hashlib
import json
import time

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import ec

from oidc_fixtures import AUDIENCE, ISSUER, SERVER_TOKEN_TYPE, FakeIssuer, ec_key
from wristcall_common import jose_mldsa
from wristcall_common.oidc import ALGORITHMS, OidcError, OidcVerifier

if not jose_mldsa.ALGORITHMS:
    pytest.skip("this cryptography has no ML-DSA (48.0 or later)", allow_module_level=True)

from cryptography.hazmat.primitives.asymmetric import mldsa  # noqa: E402


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@pytest.fixture
def router():
    with respx.mock(assert_all_called=False) as r:
        yield r


@pytest.fixture
def issuer(router):
    """A Cloud-like issuer while rotating: the ES256 key `es` and the ML-DSA-65 key `pq`."""
    fake = FakeIssuer(router, typ=SERVER_TOKEN_TYPE)
    fake.keys = {"es": (ec_key(), "ES256"), "pq": (mldsa.MLDSA65PrivateKey.generate(), "ML-DSA-65")}
    return fake


def verifier() -> OidcVerifier:
    return OidcVerifier(ISSUER, [AUDIENCE], httpx.AsyncClient(), typ=SERVER_TOKEN_TYPE)


def forge(header: dict, claims: dict, signature: bytes) -> str:
    part = lambda value: b64(json.dumps(value).encode())  # noqa: E731
    return f"{part(header)}.{part(claims)}.{b64(signature)}"


def claims() -> dict:
    now = int(time.time())
    return {"iss": ISSUER, "sub": "acc_1", "aud": AUDIENCE, "iat": now, "exp": now + 300, "client_id": AUDIENCE}


# --- the JWK -------------------------------------------------------------------------------------------------------


def test_jwk_matches_the_rfc_example():
    """RFC 9964's ML-DSA-44 example key (seed of 32 zero bytes): same `pub` and the same RFC 7638 thumbprint."""
    jwk = jose_mldsa.public_jwk(mldsa.MLDSA44PrivateKey.from_seed_bytes(bytes(32)))
    assert set(jwk) == {"kty", "alg", "pub"} and jwk["kty"] == "AKP" and jwk["alg"] == "ML-DSA-44"
    assert jwk["pub"].startswith("unH59k4RuutY-pxvu24U")
    members = json.dumps({k: jwk[k] for k in ("alg", "kty", "pub")}, separators=(",", ":"), sort_keys=True)
    assert b64(hashlib.sha256(members.encode()).digest()) == "T4xl70S7MT6Zeq6r9V9fPJGVn76wfnXJ21-gyo0Gu6o"


@pytest.mark.parametrize("alg", ["ML-DSA-44", "ML-DSA-65", "ML-DSA-87"])
def test_jwk_round_trip(alg):
    private = jose_mldsa.ALGORITHMS[alg][0].generate()
    jwk = jose_mldsa.public_jwk(private)
    public = jose_mldsa.public_key_from_jwk(jwk)
    assert public.public_bytes_raw() == private.public_key().public_bytes_raw()
    assert jose_mldsa.algorithm_of(public) == alg


@pytest.mark.parametrize(
    "change",
    [
        {"priv": "AAAA"},  # a private key never belongs in a JWKS
        {"kty": "EC"},
        {"alg": "ML-DSA-99"},
        {"alg": "ML-DSA-44"},  # a 65 key named 44: wrong length
        {"pub": "not base64url!"},
        {"pub": 42},
        {"pub": b64(b"short")},
    ],
)
def test_jwk_refuses(change):
    jwk = {**jose_mldsa.public_jwk(mldsa.MLDSA65PrivateKey.generate()), **change}
    with pytest.raises(ValueError):
        jose_mldsa.public_key_from_jwk(jwk)


def test_pyjwk_knows_no_akp_so_older_servers_skip_the_key():
    """A server before ML-DSA support builds every JWKS entry with `jwt.PyJWK` and skips the ones that raise a
    PyJWTError: an AKP key in the Cloud's JWKS leaves its ES256 keys usable."""
    jwk = {**jose_mldsa.public_jwk(mldsa.MLDSA65PrivateKey.generate()), "kid": "pq", "use": "sig"}
    with pytest.raises(jwt.PyJWTError):
        jwt.PyJWK(jwk)


def test_allowlist():
    assert {"ML-DSA-44", "ML-DSA-65", "ML-DSA-87", "ES256"} <= ALGORITHMS
    assert not {"none", "HS256", "HS384", "HS512"} & ALGORITHMS


# --- the verifier with a JWKS of two algorithms --------------------------------------------------------------------


async def test_both_algorithms_verify_by_kid(issuer):
    v = verifier()
    pq_token, es_token = issuer.token("pq", aud=AUDIENCE), issuer.token("es", aud=AUDIENCE)
    assert jwt.get_unverified_header(pq_token)["alg"] == "ML-DSA-65"
    assert (await v.verify(pq_token)).subject == "central-user-1"
    assert (await v.verify(es_token)).subject == "central-user-1"
    assert issuer.jwks.call_count == 1  # one JWKS holds both


async def test_rotation_keeps_the_old_es256_tokens(router):
    """ES256 alone, then the ML-DSA key is published and signs: a token of each verifies, the old one still does."""
    fake = FakeIssuer(router, typ=SERVER_TOKEN_TYPE)
    fake.keys = {"es": (ec_key(), "ES256")}
    v = OidcVerifier(ISSUER, [AUDIENCE], httpx.AsyncClient(), typ=SERVER_TOKEN_TYPE, refetch_min_s=0)
    old = fake.token("es", aud=AUDIENCE)
    assert (await v.verify(old)).subject == "central-user-1"
    fake.keys["pq"] = (mldsa.MLDSA65PrivateKey.generate(), "ML-DSA-65")
    assert (await v.verify(fake.token("pq", aud=AUDIENCE))).subject == "central-user-1"  # unknown kid: one refetch
    assert (await v.verify(old)).subject == "central-user-1"
    assert fake.jwks.call_count == 2


async def test_alg_must_be_the_keys(issuer):
    v = verifier()
    # An ES256 signature under the ML-DSA key's kid, and an ML-DSA one under the ES256 key's kid.
    with pytest.raises(OidcError, match="does not match"):
        await v.verify(jwt.encode(claims(), issuer.keys["es"][0], algorithm="ES256", headers={"kid": "pq", "typ": SERVER_TOKEN_TYPE}))
    with pytest.raises(OidcError, match="does not match"):
        await v.verify(
            jwt.encode(claims(), issuer.keys["pq"][0], algorithm="ML-DSA-65", headers={"kid": "es", "typ": SERVER_TOKEN_TYPE})
        )
    # The other ML-DSA parameter set under the ML-DSA-65 key.
    other = mldsa.MLDSA44PrivateKey.generate()
    with pytest.raises(OidcError, match="does not match"):
        await v.verify(jwt.encode(claims(), other, algorithm="ML-DSA-44", headers={"kid": "pq", "typ": SERVER_TOKEN_TYPE}))


async def test_symmetric_and_none_are_refused(issuer):
    v = verifier()
    pub = base64.urlsafe_b64decode(jose_mldsa.public_jwk(issuer.keys["pq"][0])["pub"] + "==")
    hs = jwt.encode(claims(), pub, algorithm="HS256", headers={"kid": "pq", "typ": SERVER_TOKEN_TYPE})
    none = forge({"alg": "none", "kid": "pq", "typ": SERVER_TOKEN_TYPE}, claims(), b"")
    for token in (hs, none):
        with pytest.raises(OidcError, match="unsupported signing algorithm"):
            await v.verify(token)


async def test_bad_ml_dsa_signatures_are_refused(issuer):
    v = verifier()
    token = issuer.token("pq", aud=AUDIENCE)
    head, body, sig = token.split(".")
    raw = bytearray(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)))
    raw[10] ^= 1
    stranger = mldsa.MLDSA65PrivateKey.generate()
    for bad in (
        f"{head}.{body}.{b64(bytes(raw))}",
        f"{head}.{body}.{b64(bytes(raw[:-1]))}",
        jwt.encode(claims(), stranger, algorithm="ML-DSA-65", headers={"kid": "pq", "typ": SERVER_TOKEN_TYPE}),
    ):
        with pytest.raises(OidcError, match="invalid token"):
            await v.verify(bad)


async def test_a_bad_akp_entry_is_skipped(router):
    fake = FakeIssuer(router, typ=SERVER_TOKEN_TYPE)
    fake.keys = {"es": (ec_key(), "ES256")}
    good = fake.jwks.side_effect

    def with_junk(request):
        body = json.loads(good(request).content)
        body["keys"].append({"kty": "AKP", "alg": "ML-DSA-65", "pub": "AAAA", "kid": "junk", "use": "sig"})
        return httpx.Response(200, json=body)

    fake.jwks.side_effect = with_junk
    assert (await verifier().verify(fake.token("es", aud=AUDIENCE))).subject == "central-user-1"


def test_ml_dsa_87_token_fits_the_length_limit():
    from wristcall_common.oidc import MAX_TOKEN_LENGTH

    token = jwt.encode(
        {**claims(), "jti": "x" * 32, "did": "dev_0123456789abcdef", "plt": "watchos"},
        mldsa.MLDSA87PrivateKey.generate(),
        algorithm="ML-DSA-87",
        headers={"kid": "k" * 16, "typ": SERVER_TOKEN_TYPE},
    )
    assert len(token) < MAX_TOKEN_LENGTH


def test_ec_is_untouched():
    """ES256 still goes through PyJWT's own algorithm, not ours."""
    key = ec.generate_private_key(ec.SECP256R1())
    token = jwt.encode({"a": 1}, key, algorithm="ES256")
    assert jwt.decode(token, key.public_key(), algorithms=["ES256"]) == {"a": 1}
