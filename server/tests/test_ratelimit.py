from wristcall.ratelimit import RateLimiter, bucket


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_bucket_groups_an_ipv6_64_and_keeps_ipv4_and_other_keys():
    assert bucket("2001:db8:1:2:aaaa::1") == bucket("2001:db8:1:2:ffff:1:2:3") == "2001:db8:1:2::/64"
    assert bucket("2001:db8:1:3::1") != bucket("2001:db8:1:2::1")
    assert bucket("203.0.113.9") == "203.0.113.9"
    assert bucket("::ffff:203.0.113.9") == "203.0.113.9"
    assert bucket("fe80::1%eth0") == "fe80::/64"
    assert bucket("all") == "all" and bucket("unknown") == "unknown"


def test_addresses_of_one_ipv6_64_share_a_limit():
    limiter = RateLimiter(5, 60, Clock())
    allowed = [limiter.allow(f"2001:db8:0:1::{i:x}") for i in range(50)]
    assert allowed.count(True) == 5
    assert limiter.allow("2001:db8:0:2::1")
    assert not limiter.peek("2001:db8:0:1::ffff")


def test_the_window_slides():
    clock = Clock()
    limiter = RateLimiter(2, 60, clock)
    assert limiter.allow("203.0.113.9") and limiter.allow("203.0.113.9")
    assert not limiter.allow("203.0.113.9")
    clock.t += 61
    assert limiter.allow("203.0.113.9")


def test_idle_keys_are_pruned_once_per_window():
    clock = Clock()
    limiter = RateLimiter(5, 60, clock)
    for i in range(1000):
        limiter.allow(f"198.51.100.{i % 250}-{i}")
    assert len(limiter) == 1000  # not pruned on every call
    clock.t += 61
    limiter.allow("203.0.113.9")
    assert len(limiter) == 1
