import time

import httpx
import jwt
import pytest
import respx

from oidc_fixtures import FakeIssuer, ec_key, rsa_key
from wristcall_common.call_token import TYP, CallTokenVerifier, call_claims, check_claims
from wristcall_common.ids import new_call_id
from wristcall_common.oidc import OidcError

CLOUD = "https://cloud.test"
SERVER = "https://wc.example.com"
SRV = "srv_abcdefghijklmnop"


@pytest.fixture
def cloud():
    with respx.mock(assert_all_called=False) as router:
        issuer = FakeIssuer(router, CLOUD, typ=TYP)
        issuer.keys = {"e1": (ec_key(), "ES256")}
        yield issuer


def claims(**over):
    base = call_claims(issuer=CLOUD, audience=SERVER, server_id=SRV, subject="acct_1", call_id=new_call_id(),
                       agent="ag_1", max_s=600)
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def sign(cloud, body, kid="e1", alg=None, headers=None) -> str:
    key, key_alg = cloud.keys[kid]
    return jwt.encode(body, key, algorithm=alg or key_alg, headers={"kid": kid, "typ": TYP, **(headers or {})})


def verifier() -> CallTokenVerifier:
    return CallTokenVerifier(CLOUD, SRV, [SERVER + "/"], httpx.AsyncClient())


async def test_valid_token_gives_a_grant(cloud):
    body = claims(agent="shared:notes")
    grant = await verifier().verify(sign(cloud, body))
    assert (grant.subject, grant.call_id, grant.agent, grant.max_s) == ("acct_1", body["call"], "shared:notes", 600)
    assert grant.shared_slug == "notes"
    assert body["exp"] - body["iat"] == 120


@pytest.mark.parametrize("over", [
    {"aud": [SERVER]},                       # a list, even with the right URL
    {"aud": "https://other.example.com"},
    {"srv": "srv_bbbbbbbbbbbbbbbb"},
    {"srv": None},
    {"call": "c_short"}, {"call": None},
    {"agent": "bad agent"}, {"agent": None},
    {"max_s": 0}, {"max_s": "60"}, {"max_s": True},
    {"exp": int(time.time()) + 300},         # lifetime above 180 s
    {"sub": None},
])
async def test_bad_claims_are_refused(cloud, over):
    with pytest.raises(OidcError):
        await verifier().verify(sign(cloud, claims(**over)))


async def test_type_must_be_exact(cloud):
    with pytest.raises(OidcError, match="type"):
        await verifier().verify(sign(cloud, claims(), headers={"typ": "wc-server+jwt"}))


async def test_only_es256_and_ml_dsa(cloud):
    cloud.keys["r1"] = (rsa_key(), "RS256")
    with pytest.raises(OidcError, match="algorithm"):
        await verifier().verify(sign(cloud, claims(), kid="r1"))


async def test_es256_header_with_an_ml_dsa_key_is_refused(cloud):
    from cryptography.hazmat.primitives.asymmetric import mldsa

    cloud.keys["p1"] = (mldsa.MLDSA44PrivateKey.generate(), "ML-DSA-44")
    token = sign(cloud, claims(), kid="e1")
    header_kid_swapped = jwt.api_jws.PyJWS().encode(
        token.split(".")[1].encode(), cloud.keys["e1"][0], algorithm="ES256", headers={"kid": "p1", "typ": TYP},
        is_payload_detached=False,
    )
    with pytest.raises(OidcError):
        await verifier().verify(header_kid_swapped)


async def test_ml_dsa_44_tokens_pass(cloud):
    from cryptography.hazmat.primitives.asymmetric import mldsa

    from wristcall_common import jose_mldsa  # noqa: F401 (registers ML-DSA with PyJWT)

    cloud.keys = {"p1": (mldsa.MLDSA44PrivateKey.generate(), "ML-DSA-44")}
    grant = await verifier().verify(sign(cloud, claims(), kid="p1"))
    assert grant.subject == "acct_1"


async def test_key_id_is_required(cloud):
    key, _ = cloud.keys["e1"]
    token = jwt.encode(claims(), key, algorithm="ES256", headers={"typ": TYP})
    with pytest.raises(OidcError, match="key id"):
        await verifier().verify(token)


def test_claims_builder_refuses_what_the_verifier_would():
    with pytest.raises(OidcError):
        call_claims(issuer=CLOUD, audience=SERVER, server_id=SRV, subject="a", call_id="c_x", agent="a", max_s=1)
    with pytest.raises(OidcError):
        call_claims(issuer=CLOUD, audience=SERVER, server_id=SRV, subject="a", call_id=new_call_id(), agent="a",
                    max_s=1, lifetime_s=600)
    with pytest.raises(OidcError):
        check_claims(claims(), server_id="srv_x", audiences=[SERVER])


def test_verifier_needs_a_server_id_and_urls():
    with pytest.raises(ValueError):
        CallTokenVerifier(CLOUD, "srv_x", [SERVER], httpx.AsyncClient())
    with pytest.raises(ValueError):
        CallTokenVerifier(CLOUD, SRV, [], httpx.AsyncClient())


async def test_fetch_key_ids(cloud):
    v = verifier()
    assert v.cached_key_ids == []
    assert await v.fetch_key_ids() == ["e1"]
