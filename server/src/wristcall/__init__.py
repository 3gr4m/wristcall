# SPDX-License-Identifier: AGPL-3.0-only
"""wristcall: a voice call server for your agents."""

__version__ = "1.0.0"

# The shared library is installed from this repository's common/, never from a package index, so it is not a
# dependency by name in pyproject.toml: say how to install it rather than fail somewhere deeper.
try:
    import wristcall_common  # noqa: F401
except ModuleNotFoundError as e:
    if e.name != "wristcall_common":
        raise
    raise ImportError(
        "wristcall needs wristcall-common from this repository's common/ directory; install it from the clone with "
        "`pip install --no-index --no-deps --no-build-isolation ./common` (see README.md), never from a package index"
    ) from None
