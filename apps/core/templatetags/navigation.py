"""Template tags for the main navigation (apps.core.navigation)."""

from __future__ import annotations

from typing import Any

from django import template

from apps.core import navigation

register = template.Library()


@register.simple_tag(takes_context=True)
def nav_items(context: dict[str, Any]) -> list[navigation.NavItem]:
    return navigation.visible_items(context.get("user"))


@register.simple_tag(takes_context=True)
def admin_tabs(context: dict[str, Any]) -> list[navigation.NavItem]:
    return navigation.visible_admin_tabs(context.get("user"))


@register.simple_tag(takes_context=True)
def can_create_ticket(context: dict[str, Any]) -> bool:
    return navigation.can_create_ticket(context.get("user"))
