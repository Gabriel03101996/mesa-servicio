"""Core views."""

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render


def component_catalog(request: HttpRequest) -> HttpResponse:
    """Catalog of UI components (FND-06). Registered only when DEBUG=True (config/urls.py)."""
    return render(request, "core/component_catalog.html")
