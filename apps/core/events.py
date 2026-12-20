"""In-process event bus (spec 7.3 rule 4).

Lets an app react to what happens in an app to its left without that app importing it:
``accounts`` publishes ``user_deactivated`` and ``tickets`` subscribes in its
``AppConfig.ready``. Subscribers run synchronously, inside the publisher's transaction, so
a failing subscriber rolls the whole operation back. Data are IDs, never model objects.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

type Subscriber = Callable[..., Any]

# USR-03: data ``user_id`` (the deactivated user) and ``by_id`` (who deactivated them).
USER_DEACTIVATED = "user_deactivated"
# PER-04: data ``staff_member_id`` (the retired record), ``user_id`` (its linked user or
# ``None``) and ``by_id`` (the Administrador who confirmed the retirement).
STAFF_RETIRED = "staff_retired"

_SUBSCRIBERS: dict[str, list[Subscriber]] = {}


def subscribe(event: str, func: Subscriber) -> None:
    """Register ``func(**data)`` for ``event``; registering the same function again is a no-op."""
    subscribers = _SUBSCRIBERS.setdefault(event, [])
    if func not in subscribers:
        subscribers.append(func)


def publish(event: str, **data: Any) -> None:
    """Call every subscriber of ``event`` with ``data``, in subscription order."""
    for func in list(_SUBSCRIBERS.get(event, ())):
        func(**data)
