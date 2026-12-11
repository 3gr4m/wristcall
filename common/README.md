# wristcall-common

Code the wristcall server (`server/`) shares with other services that issue or check its tokens (such as the
Wristcall Cloud), so both sides agree byte for byte on what one signs and the other checks:

| Module | Contents |
|---|---|
| `wristcall_common.audience` | the canonical form of a server URL as a token audience |
| `wristcall_common.jose_mldsa` | ML-DSA (FIPS 204, RFC 9964) for PyJWT, and its public keys as JWK |
| `wristcall_common.oidc` | `OidcVerifier`: validates tokens against an issuer's JWKS, with a key cache |

Licensed under Apache-2.0 (`LICENSE`). The server installs it from this directory (never from a package index):

```sh
pip install -e 'common[dev]'
pytest -q common/tests
```

The `pq` extra adds `cryptography>=48` for ML-DSA.
