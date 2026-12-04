"""Dashboard views (spec 6.2: "Inicio" is the first navigation entry)."""

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Provisional home page: a welcome message until the dashboard (DSH) exists."""
    return render(request, "dashboard/home.html")
