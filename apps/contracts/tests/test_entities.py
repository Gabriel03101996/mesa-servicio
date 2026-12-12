"""CON-01: client entities, NIT check digit and email domains (spec 4.5, 8.2, MAIL-04)."""

from __future__ import annotations

from io import StringIO
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from apps.accounts.tests.mfa import login_verified
from apps.contracts.models import Entity, EntityDomain
from apps.contracts.services import PLACEHOLDER_ENTITY_NAME, ensure_placeholder_entity
from apps.contracts.tests.factories import EntityDomainFactory, EntityFactory
from apps.contracts.validators import (
    compute_nit_check_digit,
    format_nit,
    normalize_nit_query,
    validate_email_domain,
)


# --- Check digit (pure, no database) -------------------------------------------------------
@pytest.mark.parametrize(
    ("nit", "expected"),
    [
        ("800197268", 4),
        ("899999001", 7),
        ("890399011", 3),
        ("900000009", 0),
        ("900000002", 1),
        ("900000005", 1),
    ],
)
def test_con01_check_digit_oracle(nit: str, expected: int) -> None:
    assert compute_nit_check_digit(nit) == expected


@pytest.mark.parametrize(
    "nit", ["", "12345", "12345678901", "80019726A", "800.197.268", " 800197268"]
)
def test_con01_invalid_nit_is_rejected(nit: str) -> None:
    with pytest.raises(ValidationError):
        compute_nit_check_digit(nit)


def test_con01_format_nit() -> None:
    assert format_nit("800197268", 4) == "800.197.268-4"
    assert format_nit("8001972", 0) == "8.001.972-0"
    assert format_nit("", None) == ""


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("800.197.268-4", "800197268"),
        ("800197268", "800197268"),
        ("800.197", "800197"),
        ("Alcaldía de Cúcuta", "Alcaldía de Cúcuta"),
    ],
)
def test_con01_nit_search_query_is_normalized(query: str, expected: str) -> None:
    assert normalize_nit_query(query) == expected


@pytest.mark.parametrize(
    "domain", ["gmail.com", "Hotmail.com", "outlook.com", "yahoo.com", "live.com", "icloud.com"]
)
def test_con01_public_domain_rejected(domain: str) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_email_domain(domain)
    assert exc.value.code == "public_domain"


@pytest.mark.parametrize(
    "domain",
    [
        "",
        "localhost",
        "alcaldia",
        "-alcaldia.gov.co",
        "alcaldia-.gov.co",
        "alcaldia..gov.co",
        "alcaldía.gov.co",
        "alcaldia.gov.c0",
        "a b.gov.co",
        "x@alcaldia.gov.co",
        f"{'a' * 64}.co",
    ],
)
def test_con01_invalid_domain_format_rejected(domain: str) -> None:
    with pytest.raises(ValidationError) as exc:
        validate_email_domain(domain)
    assert exc.value.code == "invalid_domain"


@pytest.mark.parametrize(
    "domain", ["alcaldia.gov.co", "@Cucuta-NorteDeSantander.gov.co", "mi.empresa.com.co"]
)
def test_con01_valid_domain_accepted(domain: str) -> None:
    validate_email_domain(domain)


# --- Entity (database) ---------------------------------------------------------------------
@pytest.mark.django_db
def test_con01_valid_entity_passes_full_clean() -> None:
    entity = Entity(name="DIAN", nit="800197268", dv=4)
    entity.full_clean()
    entity.save()
    assert entity.formatted_nit == "800.197.268-4"
    assert entity.history.count() == 1


@pytest.mark.django_db
def test_con01_wrong_check_digit_is_rejected() -> None:
    entity = Entity(name="DIAN", nit="800197268", dv=5)
    with pytest.raises(ValidationError) as exc:
        entity.full_clean()
    assert "dv" in exc.value.message_dict


@pytest.mark.django_db
def test_con01_missing_check_digit_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Entity(name="DIAN", nit="800197268", dv=None).full_clean()


@pytest.mark.django_db
def test_con01_duplicate_nit_rejected_by_database() -> None:
    EntityFactory.create(nit="800197268", dv=4)
    with pytest.raises(IntegrityError), transaction.atomic():
        Entity.objects.create(name="Otra", nit="800197268", dv=4)


@pytest.mark.django_db
def test_con01_duplicate_nit_rejected_by_full_clean() -> None:
    EntityFactory.create(nit="800197268", dv=4)
    with pytest.raises(ValidationError, match="Ya existe una entidad con ese NIT"):
        Entity(name="Otra", nit="800197268", dv=4).full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("nit", "dv"),
    [("", None), ("800197268", None), ("12345", 1), ("80019726A", 1), ("800197268", 10)],
)
def test_con01_nit_required_unless_placeholder(nit: str, dv: int | None) -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Entity.objects.create(name="Sin NIT", nit=nit, dv=dv)


@pytest.mark.django_db
def test_con01_placeholder_has_no_nit() -> None:
    with pytest.raises(IntegrityError), transaction.atomic():
        Entity.objects.create(name="Por identificar", is_placeholder=True, nit="800197268", dv=4)


@pytest.mark.django_db
def test_con01_only_one_placeholder() -> None:
    Entity.objects.create(name="Por identificar", is_placeholder=True)
    with pytest.raises(IntegrityError), transaction.atomic():
        Entity.objects.create(name="Otra por identificar", is_placeholder=True)
    assert Entity.objects.filter(is_placeholder=True).count() == 1


@pytest.mark.django_db
def test_con01_placeholder_passes_full_clean_without_nit() -> None:
    Entity(name="Por identificar", is_placeholder=True).full_clean()


# --- EntityDomain (database) ---------------------------------------------------------------
@pytest.mark.django_db
def test_con01_domain_uppercase_is_normalized() -> None:
    domain = EntityDomainFactory.create(domain="  @Alcaldia.GOV.co ")
    domain.refresh_from_db()
    assert domain.domain == "alcaldia.gov.co"


@pytest.mark.django_db
def test_con01_domain_normalized_before_validation() -> None:
    entity = EntityFactory.create()
    domain = EntityDomain(entity=entity, domain="Alcaldia.GOV.CO")
    domain.full_clean()
    assert domain.domain == "alcaldia.gov.co"


@pytest.mark.django_db
def test_con01_duplicate_domain_across_entities_rejected() -> None:
    EntityDomainFactory.create(domain="alcaldia.gov.co")
    other = EntityFactory.create()
    with pytest.raises(IntegrityError), transaction.atomic():
        EntityDomain.objects.create(entity=other, domain="ALCALDIA.gov.co")
    with pytest.raises(ValidationError, match="Ese dominio ya pertenece a una entidad"):
        EntityDomain(entity=other, domain="Alcaldia.gov.co").full_clean()


@pytest.mark.django_db
def test_con01_lowercase_enforced_by_database() -> None:
    domain = EntityDomainFactory.create(domain="alcaldia.gov.co")
    with pytest.raises(IntegrityError), transaction.atomic():
        EntityDomain.objects.filter(pk=domain.pk).update(domain="Alcaldia.gov.co")


@pytest.mark.django_db
def test_con01_public_domain_rejected_on_model() -> None:
    entity = EntityFactory.create()
    with pytest.raises(ValidationError) as exc:
        EntityDomain(entity=entity, domain="Gmail.com").full_clean()
    assert "domain" in exc.value.message_dict


@pytest.mark.django_db
def test_con01_placeholder_cannot_have_domains() -> None:
    placeholder = Entity.objects.create(name="Por identificar", is_placeholder=True)
    with pytest.raises(ValidationError, match="no puede tener dominios"):
        EntityDomain(entity=placeholder, domain="alcaldia.gov.co").full_clean()


# --- Bootstrap (MAIL-04 placeholder) -------------------------------------------------------
@pytest.mark.django_db
def test_con01_ensure_placeholder_is_idempotent_and_conservative() -> None:
    first = ensure_placeholder_entity()
    assert (first.created, first.existing) == (1, 0)
    Entity.objects.filter(is_placeholder=True).update(name="Renombrada", is_active=False)
    second = ensure_placeholder_entity()
    assert (second.created, second.existing) == (0, 1)
    placeholder = Entity.objects.get(is_placeholder=True)
    assert (placeholder.name, placeholder.is_active) == ("Renombrada", False)


@pytest.mark.django_db
def test_con01_bootstrap_creates_placeholder_once() -> None:
    outputs = []
    for _run in range(2):
        out = StringIO()
        call_command("bootstrap", stdout=out, stderr=StringIO())
        outputs.append(out.getvalue())
    assert "Entidad por identificar: 1 creados, 0 ya existían" in outputs[0]
    assert "Entidad por identificar: 0 creados, 1 ya existían" in outputs[1]
    placeholder = Entity.objects.get(is_placeholder=True)
    assert placeholder.name == PLACEHOLDER_ENTITY_NAME
    assert placeholder.nit == ""
    assert placeholder.dv is None


@pytest.mark.django_db
def test_con01_bootstrap_dry_run_creates_nothing() -> None:
    out = StringIO()
    call_command("bootstrap", "--dry-run", stdout=out, stderr=StringIO())
    assert "Entidad por identificar: 1 se crearían, 0 ya existían" in out.getvalue()
    assert not Entity.objects.exists()


# --- Admin ---------------------------------------------------------------------------------
@pytest.fixture
def admin_client() -> tuple[Client, Any]:
    user = get_user_model().objects.create_superuser(
        "root@example.co", "pass-12345-xyz", full_name="Root"
    )
    client = Client()
    login_verified(client, user)
    return client, user


@pytest.mark.django_db
def test_con01_admin_shows_formatted_nit_and_searches_it(admin_client: tuple[Client, Any]) -> None:
    client, _user = admin_client
    EntityFactory.create(name="DIAN", nit="800197268", dv=4)
    EntityFactory.create(name="Otra", nit="899999001", dv=7)
    url = reverse("admin:contracts_entity_changelist")
    response = client.get(url, {"q": "800.197.268-4"})
    assert response.status_code == 200
    content = response.content.decode()
    assert "800.197.268-4" in content
    assert "899.999.001-7" not in content
    by_name = client.get(url, {"q": "dian"}).content.decode()
    assert "800.197.268-4" in by_name


@pytest.mark.django_db
def test_con01_admin_pages_render_and_delete_is_forbidden(admin_client: tuple[Client, Any]) -> None:
    client, _user = admin_client
    entity = EntityDomainFactory.create().entity
    for view in ("change", "history"):
        response = client.get(reverse(f"admin:contracts_entity_{view}", args=[entity.pk]))
        assert response.status_code == 200
    response = client.get(reverse("admin:contracts_entity_delete", args=[entity.pk]))
    assert response.status_code == 403


def _entity_form(**overrides: str) -> dict[str, str]:
    data = {
        "name": "DIAN",
        "nit": "800197268",
        "dv": "4",
        "main_contact_name": "",
        "main_contact_email": "",
        "main_contact_phone": "",
        "is_active": "on",
        "domains-TOTAL_FORMS": "1",
        "domains-INITIAL_FORMS": "0",
        "domains-MIN_NUM_FORMS": "0",
        "domains-MAX_NUM_FORMS": "1000",
        "domains-0-domain": "DIAN.gov.co",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
def test_con01_admin_creates_entity_with_domain_and_author(
    admin_client: tuple[Client, Any],
) -> None:
    client, user = admin_client
    response = client.post(reverse("admin:contracts_entity_add"), _entity_form())
    assert response.status_code == 302
    entity = Entity.objects.get(nit="800197268")
    domain = entity.domains.get()
    assert domain.domain == "dian.gov.co"
    assert entity.created_by == user
    assert domain.created_by == user


@pytest.mark.django_db
def test_con01_admin_rejects_wrong_check_digit(admin_client: tuple[Client, Any]) -> None:
    client, _user = admin_client
    response = client.post(reverse("admin:contracts_entity_add"), _entity_form(dv="5"))
    assert response.status_code == 200
    assert "El dígito de verificación no corresponde al NIT." in response.content.decode()
    assert not Entity.objects.exists()


@pytest.mark.django_db
def test_con01_admin_removes_domain_and_keeps_history(admin_client: tuple[Client, Any]) -> None:
    client, _user = admin_client
    domain = EntityDomainFactory.create(domain="alcaldia.gov.co")
    entity = domain.entity
    data = _entity_form(
        name=entity.name,
        nit=entity.nit,
        dv=str(entity.dv),
        **{
            "domains-INITIAL_FORMS": "1",
            "domains-0-id": str(domain.pk),
            "domains-0-entity": str(entity.pk),
            "domains-0-domain": "alcaldia.gov.co",
            "domains-0-DELETE": "on",
        },
    )
    response = client.post(reverse("admin:contracts_entity_change", args=[entity.pk]), data)
    assert response.status_code == 302
    assert not EntityDomain.objects.exists()
    assert EntityDomain.history.filter(domain="alcaldia.gov.co", history_type="-").exists()
