import json

import httpx
import pytest
import respx

from oidc_fixtures import AUDIENCE, ISSUER, FakeIssuer, public_jwk, rsa_key
from wristcall_common.oidc import MAX_KEYS, OidcUnavailable, OidcVerifier


@pytest.fixture
def router():
    with respx.mock(assert_all_called=False) as r:
        yield r


def verifier() -> OidcVerifier:
    return OidcVerifier(ISSUER, [AUDIENCE], httpx.AsyncClient())


@pytest.mark.parametrize("jwks_uri", [
    "https://elsewhere.test/keys", "http://issuer.test/oauth/v2/keys", "https://issuer.test:8443/keys",
    "https://sub.issuer.test/keys",
])
async def test_jwks_must_live_on_the_issuers_origin(router, jwks_uri):
    issuer = FakeIssuer(router)
    issuer.discovery.mock(return_value=httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": jwks_uri}))
    other = router.get(url__regex=r".*keys").mock(return_value=httpx.Response(200, json={"keys": []}))
    with pytest.raises(OidcUnavailable, match="jwks_uri"):
        await verifier().verify(issuer.token())
    assert not other.called


async def test_jwks_on_the_same_origin_with_explicit_port_is_fine(router):
    issuer = FakeIssuer(router)
    issuer.discovery.mock(return_value=httpx.Response(
        200, json={"issuer": ISSUER, "jwks_uri": "https://issuer.test:443/oauth/v2/keys"}
    ))
    assert (await verifier().verify(issuer.token())).subject == "central-user-1"


async def test_responses_are_capped_at_64_kib(router):
    issuer = FakeIssuer(router)
    big = {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/oauth/v2/keys", "pad": "x" * (64 * 1024)}
    issuer.discovery.mock(return_value=httpx.Response(200, content=json.dumps(big).encode()))
    with pytest.raises(OidcUnavailable, match="too large"):
        await verifier().verify(issuer.token())


async def test_at_most_16_keys(router):
    issuer = FakeIssuer(router)
    key = rsa_key()
    issuer.jwks.mock(return_value=httpx.Response(
        200, json={"keys": [public_jwk(key, f"k{i}") for i in range(MAX_KEYS + 1)]}
    ))
    with pytest.raises(OidcUnavailable, match="too many"):
        await verifier().verify(issuer.token())


async def test_redirects_are_not_followed(router):
    issuer = FakeIssuer(router)
    issuer.discovery.mock(return_value=httpx.Response(302, headers={"Location": "https://elsewhere.test/x"}))
    elsewhere = router.get("https://elsewhere.test/x").mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(OidcUnavailable, match="302"):
        await verifier().verify(issuer.token())
    assert not elsewhere.called


async def test_algorithms_can_be_narrowed(router):
    issuer = FakeIssuer(router)
    narrow = OidcVerifier(ISSUER, [AUDIENCE], httpx.AsyncClient(), algorithms=frozenset({"ES256"}))
    from wristcall_common.oidc import OidcError

    with pytest.raises(OidcError, match="algorithm"):
        await narrow.verify(issuer.token())
    assert not issuer.discovery.called
