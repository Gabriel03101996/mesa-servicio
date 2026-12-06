"""Registry of bootstrap steps contributed by higher-layer apps (CFG-02, spec 7.3 rule 4).

The ``bootstrap`` command lives in catalog, which may not import apps above it. Those
apps register their steps from ``AppConfig.ready()`` and the command runs them after its
own, inside the same transaction.
"""

from __future__ import annotations

from collections.abc import Callable

from django.utils.functional import Promise

from apps.core.services import BootstrapResult

BootstrapStep = Callable[[], BootstrapResult]

_steps: dict[str, tuple[str | Promise, BootstrapStep]] = {}


def register_bootstrap_step(key: str, label: str | Promise, step: BootstrapStep) -> None:
    """Register ``step`` under ``key``; registering the same key again replaces it."""
    _steps[key] = (label, step)


def get_bootstrap_steps() -> list[tuple[str | Promise, BootstrapStep]]:
    """Registered steps in registration order."""
    return list(_steps.values())
