"""In-process event bus (apps.core.events; spec 7.3 rule 4, used by USR-03)."""

from __future__ import annotations

from typing import Any

from apps.core.events import _SUBSCRIBERS, publish, subscribe


def test_usr03_publish_calls_subscribers_in_order_with_data() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def first(**data: Any) -> None:
        calls.append(("first", data))

    def second(**data: Any) -> None:
        calls.append(("second", data))

    subscribe("test.order", first)
    subscribe("test.order", second)
    try:
        publish("test.order", user_id=7, by_id=1)
    finally:
        _SUBSCRIBERS.pop("test.order", None)
    assert calls == [("first", {"user_id": 7, "by_id": 1}), ("second", {"user_id": 7, "by_id": 1})]


def test_usr03_subscribing_twice_registers_once() -> None:
    calls: list[int] = []

    def handler(**data: Any) -> None:
        calls.append(data["n"])

    subscribe("test.twice", handler)
    subscribe("test.twice", handler)
    try:
        publish("test.twice", n=1)
    finally:
        _SUBSCRIBERS.pop("test.twice", None)
    assert calls == [1]


def test_usr03_event_without_subscribers_is_a_no_op() -> None:
    publish("test.nobody", anything=True)
