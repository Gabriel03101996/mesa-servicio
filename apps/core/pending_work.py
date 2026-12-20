"""Registry of pending-work providers (PER-04; spec 7.3 rule 4).

Retiring a person needs to know their open work, which lives in apps to the right of staff
(tickets today, tasks later). Those apps register a provider here in their
``AppConfig.ready``; staff asks ``collect_pending_work`` without importing them.

Each item links to the action that resolves it (spec 12.1), so the retirement wizard can
offer that action without knowing the provider's routes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from django.utils.functional import Promise

from apps.core.permissions import UserLike

type StrOrPromise = str | Promise


@dataclass(frozen=True)
class PendingItem:
    """One open piece of work: its id in the provider, a readable label and the URL of the
    action that resolves it."""

    id: int
    label: str
    url: str


@dataclass(frozen=True)
class PendingWork:
    """The open items of one provider; ``label`` is the visible title (gettext)."""

    name: str
    label: StrOrPromise
    items: tuple[PendingItem, ...]


type PendingWorkProvider = Callable[[UserLike], Sequence[PendingItem]]


@dataclass(frozen=True)
class _Registration:
    func: PendingWorkProvider
    label: StrOrPromise


_PROVIDERS: dict[str, _Registration] = {}


def register_pending_work(
    name: str, func: PendingWorkProvider, *, label: StrOrPromise | None = None
) -> None:
    """Register ``func(user) -> [PendingItem, ...]`` under ``name``.

    Registering the same function again is a no-op (``ready`` may run twice in tests); a
    different function under a taken name is a programming error.
    """
    current = _PROVIDERS.get(name)
    if current is not None:
        if current.func is not func:
            raise ValueError(f"Pending-work provider {name!r} is already registered.")
        return
    _PROVIDERS[name] = _Registration(func=func, label=label if label is not None else name)


def collect_pending_work(user: UserLike) -> list[PendingWork]:
    """Open work of ``user`` per provider, in registration order; providers without items
    are left out, so "nothing pending" is an empty list."""
    collected: list[PendingWork] = []
    for name, registration in list(_PROVIDERS.items()):
        items = tuple(registration.func(user))
        if items:
            collected.append(PendingWork(name=name, label=registration.label, items=items))
    return collected
