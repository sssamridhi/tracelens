"""API-key helpers and the token-bucket limiter, without any I/O."""

from __future__ import annotations

import pytest

from tracelens.core.ratelimit import IDLE_SECONDS, SWEEP_EVERY, TokenBucketLimiter
from tracelens.core.security import (
    KEY_LENGTH,
    PREFIX_LENGTH,
    generate_api_key,
    hash_api_key,
    looks_like_api_key,
    tokens_match,
)


def test_generated_keys_are_unique_prefixed_and_hashed() -> None:
    first, second = generate_api_key(), generate_api_key()
    assert first.plaintext != second.plaintext
    assert first.plaintext.startswith("tl_") and len(first.plaintext) == KEY_LENGTH
    assert first.prefix == first.plaintext[:PREFIX_LENGTH]
    assert first.key_hash == hash_api_key(first.plaintext)
    assert len(first.key_hash) == 64 and first.plaintext not in first.key_hash


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (generate_api_key().plaintext, True),
        ("tl_short", False),
        ("x" * KEY_LENGTH, False),  # wrong prefix
        ("tl_" + "é" * 43, False),  # non-ASCII
        ("", False),
    ],
)
def test_looks_like_api_key(value: str, expected: bool) -> None:
    assert looks_like_api_key(value) is expected


def test_tokens_match_is_exact() -> None:
    assert tokens_match("secret-token-value", "secret-token-value")
    assert not tokens_match("secret-token-value", "secret-token-valuE")
    assert not tokens_match("secret-token-value", "")


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_limiter_disabled_when_zero() -> None:
    limiter = TokenBucketLimiter(0)
    assert not limiter.enabled
    assert limiter.try_acquire("k", 10**9).allowed


def test_limiter_bursts_then_refills() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(600, clock=clock)  # 10 tokens/second

    assert limiter.try_acquire("a", 600).allowed  # whole bucket at once
    denied = limiter.try_acquire("a", 50)
    assert not denied.allowed
    assert denied.retry_after == pytest.approx(5.0)  # 50 tokens at 10/s

    clock.now += 2.5  # 25 tokens back
    assert not limiter.try_acquire("a", 50).allowed
    assert limiter.try_acquire("a", 25).allowed
    assert limiter.try_acquire("b", 600).allowed  # independent bucket


def test_limiter_never_exceeds_capacity_after_long_idle() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(60, clock=clock)
    assert limiter.try_acquire("a", 60).allowed
    clock.now += 3600
    assert limiter.try_acquire("a", 60).allowed
    assert not limiter.try_acquire("a", 1).allowed


def test_batch_larger_than_capacity_is_rejected_with_full_refill_hint() -> None:
    limiter = TokenBucketLimiter(100, clock=FakeClock())
    decision = limiter.try_acquire("a", 101)
    assert not decision.allowed and decision.retry_after == 60.0


def test_idle_buckets_are_swept() -> None:
    clock = FakeClock()
    limiter = TokenBucketLimiter(1000, clock=clock)
    limiter.try_acquire("old", 1)
    clock.now += IDLE_SECONDS + 1
    for i in range(SWEEP_EVERY):
        limiter.try_acquire(f"k{i % 8}", 1)
    assert len(limiter) == 8  # "old" is gone


def test_limiter_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError):
        TokenBucketLimiter(-1)
    with pytest.raises(ValueError):
        TokenBucketLimiter(10).try_acquire("a", 0)
