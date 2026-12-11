import json
import os
import stat
import threading

import pytest

from wristcall.store import (
    CROCKFORD, CodeLimit, PairedTokens, PairingCodes, TokenLimit, format_code, new_code, normalize_code, sha256_hex,
)


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def stores(tmp_path, clock):
    return PairingCodes(tmp_path, now=clock), PairedTokens(tmp_path, now=clock)


def test_codes_are_crockford_and_50_bits():
    codes = {new_code() for _ in range(500)}
    assert len(codes) == 500 and all(len(c) == 10 and set(c) <= set(CROCKFORD) for c in codes)
    assert format_code("K7M2Q9XR4T") == "K7M2Q-9XR4T"


@pytest.mark.parametrize("raw,expected", [
    ("K7M2Q-9XR4T", "K7M2Q9XR4T"), (" k7m2q 9xr4t ", "K7M2Q9XR4T"), ("O1IL0-AAAAA", "01110AAAAA"),
    ("K7M2Q9XR4", None), ("K7M2Q9XR4TT", None), ("K7M2Q-9XR4U", None), (12, None), ("x" * 100, None),
])
def test_normalize_code(raw, expected):
    assert normalize_code(raw) == expected


def test_a_code_pairs_once_and_only_hashes_are_written(tmp_path, stores):
    codes, tokens = stores
    issued = codes.issue("Watch", 600)
    raw = (tmp_path / "otp.json").read_text()
    assert issued.code not in raw and sha256_hex(issued.code) in raw
    token, record = codes.redeem(issued.code, tokens, max_tokens=50)
    assert token.startswith("wct_") and record.id.startswith("tk_") and record.name == "Watch"
    assert codes.redeem(issued.code, tokens, max_tokens=50) is None
    saved = (tmp_path / "tokens.json").read_text()
    assert token not in saved and sha256_hex(token) in saved
    assert "last_used" not in saved
    assert tokens.by_hash(sha256_hex(token)) == record
    for name in ("otp.json", "tokens.json"):
        assert stat.S_IMODE(os.stat(tmp_path / name).st_mode) == 0o600


def test_expired_codes_do_not_pair_and_are_cleaned(tmp_path, stores, clock):
    codes, tokens = stores
    issued = codes.issue("Watch", 60)
    clock.t += 61
    assert codes.redeem(issued.code, tokens, max_tokens=50) is None
    assert json.loads((tmp_path / "otp.json").read_text()) == {"pending": []}
    codes.issue("Other", 60)
    clock.t += 61
    codes.purge()
    assert json.loads((tmp_path / "otp.json").read_text()) == {"pending": []}


def test_ttl_is_clamped_to_15_minutes(stores, clock):
    codes, _ = stores
    assert codes.issue("x", 3600).expires_at == clock.t + 900


def test_at_most_five_pending_codes(stores):
    codes, _ = stores
    for _ in range(5):
        codes.issue("x", 600)
    with pytest.raises(CodeLimit):
        codes.issue("x", 600)


def test_failed_attempts_never_drop_pending_codes(stores):
    codes, tokens = stores
    issued = codes.issue("Watch", 600)
    for _ in range(50):
        assert codes.redeem(new_code(), tokens, max_tokens=50) is None
    assert codes.redeem(issued.code, tokens, max_tokens=50) is not None


def test_token_limit_keeps_the_code(stores):
    codes, tokens = stores
    tokens.add("a", max_tokens=1)
    issued = codes.issue("b", 600)
    with pytest.raises(TokenLimit):
        codes.redeem(issued.code, tokens, max_tokens=1)
    assert codes.redeem(issued.code, tokens, max_tokens=2) is not None


def test_revocation_is_seen_without_a_restart(tmp_path, clock):
    server_side = PairedTokens(tmp_path, now=clock)
    cli_side = PairedTokens(tmp_path, now=clock)
    token, record = cli_side.add("Watch", max_tokens=50)
    assert server_side.by_hash(sha256_hex(token)) == record
    assert cli_side.revoke(record.id) and not cli_side.revoke(record.id)
    assert server_side.by_hash(sha256_hex(token)) is None


def test_a_broken_tokens_file_keeps_the_last_good_read(tmp_path, clock):
    tokens = PairedTokens(tmp_path, now=clock)
    token, record = tokens.add("Watch", max_tokens=50)
    assert tokens.by_hash(sha256_hex(token)) == record
    (tmp_path / "tokens.json").write_text("{ half")
    assert tokens.by_hash(sha256_hex(token)) == record


def test_concurrent_writers_do_not_lose_tokens(tmp_path):
    tokens = PairedTokens(tmp_path)

    def add_many():
        for _ in range(20):
            tokens.add("t", max_tokens=1000)

    threads = [threading.Thread(target=add_many) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(PairedTokens(tmp_path).list()) == 80


def test_a_rewrite_with_the_same_size_and_time_is_still_seen(tmp_path, clock):
    tokens = PairedTokens(tmp_path, now=clock)
    token, record = tokens.add("Watch", max_tokens=50)
    assert tokens.by_hash(sha256_hex(token)) == record
    st = os.stat(tmp_path / "tokens.json")
    tokens.revoke(record.id)
    tokens.add("Watcx", max_tokens=50)   # same size again
    os.utime(tmp_path / "tokens.json", ns=(st.st_atime_ns, st.st_mtime_ns))
    assert tokens.by_hash(sha256_hex(token)) is None
