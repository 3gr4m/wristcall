# Contributing

Thanks for helping. Before you start:

1. **Contributor License Agreement.** Every pull request needs the CLA statement of the pull request template, ticked
   by its author ([CLA.md](CLA.md)); the `cla` CI check looks for it, and pull requests without it are not merged.
   The CLA licenses your contribution to Gustavo Gondim, the project's owner, so he can ship it under the
   repository's licenses and others; you keep your copyright and may use your contribution as you like.
2. **Security issues** never go to public issues or pull requests: see [SECURITY.md](SECURITY.md).
3. **Big changes** (protocol, config schema, new dependencies): open an issue first, so we agree on the direction.

## Development

Python 3.12 or later, Node 24, Docker Engine 28 or later for the compose check. The local packages are installed from
the clone, never from a package index (see the security notes in the [README](README.md#security-notes)):

```sh
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary :all: -r server/requirements-dev.lock
.venv/bin/pip install --no-index --no-deps --no-build-isolation -e ./common -e ./server -e ./tools/refclient
(cd common && ../.venv/bin/python -m pytest -q)
(cd server && ../.venv/bin/python -m pytest -q)
.venv/bin/python -m pytest -q tools/refclient/tests
(cd callclient && npm ci --ignore-scripts && npm run typecheck && npm test)
```

CI runs the same suites on GitHub-hosted runners ([.github/workflows/ci.yml](.github/workflows/ci.yml)), plus the
compose install from [docker-compose.example.yml](docker-compose.example.yml).

Changing a dependency: edit `server/requirements.in` (or `requirements-dev.in`) and regenerate the lock with hashes
(`uv pip compile --generate-hashes`); a test fails when a lock does not satisfy its input.

## Pull requests

1. One topic per pull request, with tests for what changes.
2. Everything in English: code, comments, docs, commit messages.
3. Note user-visible changes in [CHANGELOG.md](CHANGELOG.md), under `[Unreleased]`.
4. No secrets, real addresses or host names in code, tests or docs: use reserved examples (`example.com`,
   `192.0.2.0/24`, `100.64.0.0/10` for a tailnet).

## Releases (maintainers)

The server is released by a signed tag, `server-vX.Y.Z`, made with `git tag -s` on a commit of `main` whose CI
passed, after the version in `server/pyproject.toml` and the changelog are updated. Operators run tags, not `main`,
and check them with `git verify-tag` against the keys in [SIGNERS](SIGNERS) (see [SECURITY.md](SECURITY.md)). A new
signing key goes into `SIGNERS` in a commit signed by a key already there, and its fingerprint on the project site.
