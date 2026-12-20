"""PER-04: registry of pending-work providers (apps.core.pending_work; spec 7.3 rule 4)."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from apps.core import pending_work
from apps.core.pending_work import (
    PendingItem,
    PendingWork,
    collect_pending_work,
    register_pending_work,
)

USER = SimpleNamespace(pk=7)


@pytest.fixture
def providers() -> Iterator[None]:
    """An empty registry for the test; the apps' providers come back afterwards."""
    saved = dict(pending_work._PROVIDERS)
    pending_work._PROVIDERS.clear()
    try:
        yield
    finally:
        pending_work._PROVIDERS.clear()
        pending_work._PROVIDERS.update(saved)


def items(*ids: int) -> list[PendingItem]:
    return [PendingItem(id=i, label=f"Elemento {i}", url=f"/cosas/{i}/") for i in ids]


def test_per04_tickets_provider_is_registered_by_its_app() -> None:
    assert "tickets" in pending_work._PROVIDERS


def test_per04_collect_groups_items_by_provider_in_registration_order(providers: None) -> None:
    seen: list[Any] = []

    def first(user: Any) -> list[PendingItem]:
        seen.append(user)
        return items(1, 2)

    register_pending_work("first", first, label="Primero")
    register_pending_work("second", lambda user: items(3))
    assert collect_pending_work(USER) == [
        PendingWork(name="first", label="Primero", items=tuple(items(1, 2))),
        PendingWork(name="second", label="second", items=tuple(items(3))),
    ]
    assert seen == [USER]


def test_per04_nothing_pending_is_an_empty_list(providers: None) -> None:
    register_pending_work("empty", lambda user: [])
    assert collect_pending_work(USER) == []
    register_pending_work("some", lambda user: items(5))
    assert [work.name for work in collect_pending_work(USER)] == ["some"]


def test_per04_registering_the_same_provider_twice_is_a_no_op(providers: None) -> None:
    def provider(user: Any) -> list[PendingItem]:
        return items(1)

    register_pending_work("once", provider)
    register_pending_work("once", provider)
    assert len(collect_pending_work(USER)) == 1


def test_per04_another_provider_under_a_taken_name_is_rejected(providers: None) -> None:
    register_pending_work("taken", lambda user: [])
    with pytest.raises(ValueError, match="taken"):
        register_pending_work("taken", lambda user: [])
