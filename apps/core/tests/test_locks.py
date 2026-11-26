"""Tests for the Redis lock (spec 10.1: periodic tasks must not overlap).

There is no requirement ID for this utility. Tests never touch Redis (see config.settings.test),
so a minimal in-memory fake stands in for the client.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
import time_machine

from apps.core.locks import LOCK_KEY_PREFIX, redis_lock


class FakeRedis:
    """Implements SET NX EX and the compare-and-delete script, with expiry on time.time()."""

    def __init__(self) -> None:
        self.data: dict[str, tuple[str, float]] = {}

    def _alive(self, key: str) -> bool:
        entry = self.data.get(key)
        if entry is None:
            return False
        if entry[1] <= time.time():
            del self.data[key]
            return False
        return True

    def set(self, name: str, value: str, *, nx: bool, ex: int) -> Any:
        if nx and self._alive(name):
            return None
        self.data[name] = (value, time.time() + ex)
        return True

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> Any:
        key, token = keys_and_args
        if self._alive(key) and self.data[key][0] == token:
            del self.data[key]
            return 1
        return 0


def test_lock_is_acquired_and_released_on_exit() -> None:
    fake = FakeRedis()
    with redis_lock("job", 60, client=fake) as acquired:
        assert acquired is True
        assert f"{LOCK_KEY_PREFIX}job" in fake.data
    assert fake.data == {}


def test_second_acquisition_while_held_is_refused() -> None:
    fake = FakeRedis()
    with redis_lock("job", 60, client=fake) as first:
        with redis_lock("job", 60, client=fake) as second:
            assert (first, second) == (True, False)
        # The refused run must not release the lock it never held.
        assert f"{LOCK_KEY_PREFIX}job" in fake.data
    with redis_lock("job", 60, client=fake) as third:
        assert third is True


def test_different_names_do_not_block_each_other() -> None:
    fake = FakeRedis()
    with redis_lock("a", 60, client=fake) as a, redis_lock("b", 60, client=fake) as b:
        assert (a, b) == (True, True)


def test_lock_is_released_when_the_body_raises() -> None:
    fake = FakeRedis()
    with pytest.raises(RuntimeError), redis_lock("job", 60, client=fake):
        raise RuntimeError("boom")
    assert fake.data == {}


def test_lock_expires_so_a_dead_worker_does_not_block_forever() -> None:
    fake = FakeRedis()
    with (
        time_machine.travel("2026-01-01 00:00:00+00:00", tick=False) as traveller,
        redis_lock("job", 60, client=fake) as first,
    ):
        assert first is True
        traveller.shift(61)
        with redis_lock("job", 60, client=fake) as second:
            assert second is True


def test_expired_owner_does_not_release_the_new_owners_lock() -> None:
    fake = FakeRedis()
    with time_machine.travel("2026-01-01 00:00:00+00:00", tick=False) as traveller:
        with redis_lock("job", 60, client=fake) as old:
            assert old is True
            traveller.shift(61)
            with redis_lock("job", 60, client=fake) as new:
                assert new is True
            # `new` released its own lock; take it again and let `old` exit while it is held.
            new_holder = redis_lock("job", 60, client=fake)
            assert new_holder.__enter__() is True
        assert f"{LOCK_KEY_PREFIX}job" in fake.data  # `old` exited but did not delete it
        new_holder.__exit__(None, None, None)
    assert fake.data == {}


@pytest.mark.parametrize("timeout", [0, -5])
def test_non_positive_timeout_is_rejected(timeout: int) -> None:
    with pytest.raises(ValueError), redis_lock("job", timeout, client=FakeRedis()):
        pass
