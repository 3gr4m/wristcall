# wristcall-common

Code the wristcall server (`server/`) shares with other services that issue or check its tokens (such as the
Wristcall Cloud), so both sides agree byte for byte on what one signs and the other checks:

| Module | Contents |
|---|---|
| `wristcall_common.audience` | the canonical form of a server URL as a token audience |
| `wristcall_common.jose_mldsa` | ML-DSA (FIPS 204, RFC 9964) for PyJWT, and its public keys as JWK |
| `wristcall_common.oidc` | `OidcVerifier`: validates tokens against an issuer's JWKS, with a key cache |

Licensed under Apache-2.0 (`LICENSE`). The server installs it from this directory (never from a package index). To
work on it, from the repository root: third-party packages (its own, `cryptography` for ML-DSA and the test tools)
from the server's hashed development lock, then this package from the clone:

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r server/requirements-dev.lock
.venv/bin/pip install --no-index --no-deps --no-build-isolation -e ./common
(cd common && ../.venv/bin/python -m pytest -q)
```

The `pq` extra names `cryptography>=48` (ML-DSA); the lock already has it.
