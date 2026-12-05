"""Project-wide pytest hooks.

``pytest -m e2e`` runs only the end-to-end tests (tests/e2e). They cover a small slice of
``apps``, so the coverage that addopts turns on (``--cov=apps`` with ``fail_under = 75``)
would fail that run even when every test passes. Coverage is measured by the normal
``pytest`` run, so for an e2e-only run it is switched off here, as ``--no-cov`` would do.

This file lives at the repository root because it must load for every run; a ``-p`` plugin
would be imported before ``pythonpath`` puts the repository on ``sys.path``.
"""

from __future__ import annotations

import pytest

E2E_ONLY = "e2e"


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("markexpr", "").strip() != E2E_ONLY:
        return
    config.option.no_cov = True
    cov_plugin = config.pluginmanager.get_plugin("_cov")
    if cov_plugin is None:  # coverage not requested (e.g. --no-cov on the command line)
        return
    # pytest-cov 7 reads options.no_cov in pytest_sessionstart: no measurement, no report,
    # no fail_under. Its tracer is already running from plugin start-up, so stop it too.
    try:
        cov_plugin.options.no_cov = True
        controller = cov_plugin.cov_controller
        if controller is not None:
            controller.cov.stop()
    except AttributeError as exc:
        raise pytest.UsageError(
            "pytest-cov changed and conftest.py can no longer turn coverage off for "
            "'pytest -m e2e'. Run the e2e tests with: pytest -m e2e --no-cov"
        ) from exc
