"""Project templates: rules every template file must follow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings

TEMPLATE_SUFFIXES = (".html", ".txt")


def _template_dirs() -> list[Path]:
    base = Path(settings.BASE_DIR)
    configs: list[dict[str, Any]] = settings.TEMPLATES
    dirs = [Path(d) for config in configs for d in config.get("DIRS", [])]
    dirs += sorted(base.glob("apps/*/templates"))
    return [d for d in dirs if d.is_dir()]


def _template_files() -> list[Path]:
    return sorted(
        path
        for directory in _template_dirs()
        for path in directory.rglob("*")
        if path.is_file() and path.suffix in TEMPLATE_SUFFIXES
    )


def _unclosed_comments(text: str) -> list[int]:
    """Line numbers (from 1) with a ``{#`` that has no ``#}`` after it on the same line."""
    lines = []
    for number, line in enumerate(text.splitlines(), start=1):
        start = line.find("{#")
        while start != -1:
            end = line.find("#}", start + 2)
            if end == -1:
                lines.append(number)
                break
            start = line.find("{#", end + 2)
    return lines


def test_unclosed_comments_detects_multiline_comment() -> None:
    assert _unclosed_comments("{# one #} ok\n{# two\n  lines #}\n{# a #}{# b") == [2, 4]


def test_fnd_multiline_template_comments_are_not_used() -> None:
    """Django's ``{# #}`` only works on one line; a multi-line one is rendered as text
    (spec 6.2: it showed in the top bar and in every ticket row). Use
    ``{% comment %}...{% endcomment %}`` instead."""
    files = _template_files()
    assert files, "no template files found"
    base = Path(settings.BASE_DIR)
    offenders = [
        f"{path.relative_to(base)}:{line}"
        for path in files
        for line in _unclosed_comments(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "Multi-line {# #} comments; use {% comment %}: " + ", ".join(offenders)
