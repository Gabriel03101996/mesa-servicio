"""Registry of the Administración sections and their home page (spec 3, 6.2, 7.3 rules 4-5).

The home page (/administracion/) shows one card per section, but the sections live in apps
that core may not import (accounts, catalog, mailintake). Each app registers its card from
``AppConfig.ready()``; registering touches no database. A card is shown only when
``can(user, section.action)`` allows it, so templates carry no role conditions; its status, if
any, is computed when the page is requested.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.urls import reverse
from django.utils.functional import Promise

from apps.core.permissions import Role, UserLike, can, has_role, register_rule

type StrOrPromise = str | Promise

VIEW_ADMIN_HOME = "core.view_admin_home"


@dataclass(frozen=True)
class SectionStatus:
    """What a card says about its section's state.

    ``items`` are (label, value) pairs. ``level`` is "ok", "alert" or "empty"; ``text``
    names the state in words, so it is never told only by color (spec 6.1.3).
    """

    items: tuple[tuple[StrOrPromise, str], ...] = ()
    level: str = "ok"
    text: StrOrPromise = ""


type StatusProvider = Callable[[], SectionStatus]


@dataclass(frozen=True)
class AdminSection:
    key: str
    order: int
    title: StrOrPromise
    description: StrOrPromise
    icon: str
    url_name: str
    action: str
    status: StatusProvider | None = None


@dataclass(frozen=True)
class VisibleSection:
    """A section as the page shows it: its resolved URL and current status."""

    key: str
    title: StrOrPromise
    description: StrOrPromise
    icon: str
    url: str
    status: SectionStatus | None


_sections: dict[str, AdminSection] = {}


def register_admin_section(section: AdminSection) -> None:
    """Register ``section``; registering the same key again replaces it."""
    _sections[section.key] = section


def registered_sections() -> list[AdminSection]:
    return sorted(_sections.values(), key=lambda section: (section.order, section.key))


def visible_sections(user: UserLike) -> list[VisibleSection]:
    """The sections ``user`` may use, in order, with their status computed now."""
    return [
        VisibleSection(
            key=section.key,
            title=section.title,
            description=section.description,
            icon=section.icon,
            url=reverse(section.url_name),
            status=section.status() if section.status is not None else None,
        )
        for section in registered_sections()
        if can(user, section.action)
    ]


def can_view_admin_home(user: UserLike, obj: Any = None) -> bool:
    """Spec 3 and 6.2: Administrador and Coordinador use Administración; others, 403."""
    return has_role(user, Role.ADMINISTRADOR, Role.COORDINADOR)


def register_rules() -> None:
    register_rule(VIEW_ADMIN_HOME, can_view_admin_home)
