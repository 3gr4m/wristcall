# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately, through GitHub's private vulnerability reporting: the **Security** tab of
this repository, **Report a vulnerability**. Do not open a public issue or pull request, and do not include exploit
details anywhere public until a fix is released.

Include what you found, how to reproduce it, the version (tag or commit) and the impact you expect. We aim to answer
within 7 days and to agree on a disclosure date with you. Reporters are credited in the advisory unless they prefer
not to be.

## Supported versions

Only the latest server release (`server-v*` tag) gets security fixes. Run tagged releases, not `main`.

## Scope

In scope: the server (`server/`), the web call client (`callclient/`), the shared library (`common/`), the reference
client (`tools/refclient/`), the install path in `docker-compose.example.yml`, and the protocol (`docs/`).

Out of scope: servers you do not run (report to their operator), the Wristcall apps and the Wristcall Cloud (report
those through the same private channel; they are handled separately), and findings that need an already compromised
host or operator.

## Release signing

Release tags are signed. Verify a tag before running it:

```sh
git fetch --tags && git verify-tag server-vX.Y.Z
```

The maintainers' signing key is published here with the first release.
