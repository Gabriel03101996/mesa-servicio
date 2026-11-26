"""Redis lock with expiry to avoid overlapping runs of periodic tasks (spec 10.1, 9.2).

Usage::

    with redis_lock("poll_mailbox:42", timeout=300) as acquired:
        if not acquired:
            return  # another run is still going; skip this tick
        ...

The lock never waits: if someone else holds it, ``acquired`` is False. The expiry covers a
worker that dies while holding the lock.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Protocol

import redis
from django.conf import settings

LOCK_KEY_PREFIX = "servicedesk:lock:"

# Delete the key only if it still holds our token, so a run whose lock expired never frees
# the lock that another run took afterwards.
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


class RedisLike(Protocol):
    """The subset of the Redis client used here (lets tests inject a fake)."""

    def set(self, name: str, value: str, *, nx: bool, ex: int) -> Any: ...

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> Any: ...


@lru_cache(maxsize=1)
def _default_client() -> RedisLike:
    # Same Redis as the broker (REDIS_URL, spec 14.2).
    client: RedisLike = redis.Redis.from_url(settings.CELERY_BROKER_URL)
    return client


@contextmanager
def redis_lock(name: str, timeout: int, *, client: RedisLike | None = None) -> Iterator[bool]:
    """Try to take the lock ``name`` for at most ``timeout`` seconds.

    Yields True if acquired (and releases it on exit, even on error), False otherwise.
    """
    if timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds")
    redis_client = client if client is not None else _default_client()
    key = f"{LOCK_KEY_PREFIX}{name}"
    token = uuid.uuid4().hex
    acquired = bool(redis_client.set(key, token, nx=True, ex=timeout))
    try:
        yield acquired
    finally:
        if acquired:
            redis_client.eval(_RELEASE_SCRIPT, 1, key, token)
