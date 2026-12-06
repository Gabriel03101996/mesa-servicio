"""Core write services (spec 7.3 rule 2)."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from apps.core.permissions import ROLE_MODEL_PERMISSIONS, Role


@dataclass
class BootstrapResult:
    """What one bootstrap section created and found (CFG-02)."""

    created: int = 0
    existing: int = 0
    notes: list[str] = field(default_factory=list)
    extra: dict[str, int] = field(default_factory=dict)


def _table_permissions(role: Role) -> list[Permission]:
    wanted = {
        (label.split(".")[0], f"{action}_{label.split('.')[1]}")
        for label, actions in ROLE_MODEL_PERMISSIONS[role].items()
        for action in actions
    }
    found = [
        perm
        for perm in Permission.objects.select_related("content_type").filter(
            codename__in={codename for _app, codename in wanted}
        )
        if (perm.content_type.app_label, perm.codename) in wanted
    ]
    missing = wanted - {(perm.content_type.app_label, perm.codename) for perm in found}
    if missing:
        names = ", ".join(sorted(f"{app}.{codename}" for app, codename in missing))
        raise ImproperlyConfigured(f"ROLE_MODEL_PERMISSIONS names unknown permissions: {names}")
    return found


@transaction.atomic
def ensure_role_groups() -> BootstrapResult:
    """Create the five role groups and add the permissions of the table they lack.

    Permissions are only added, never removed: an administrator may have granted more.
    """
    result = BootstrapResult(extra={"permissions": 0})
    for role in Role:
        group, created = Group.objects.get_or_create(name=role.value)
        if created:
            result.created += 1
        else:
            result.existing += 1
        current = set(group.permissions.values_list("pk", flat=True))
        to_add = [perm for perm in _table_permissions(role) if perm.pk not in current]
        group.permissions.add(*to_add)
        result.extra["permissions"] += len(to_add)
    return result
