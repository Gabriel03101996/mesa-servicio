"""MAIL-02: reading the .eml into safe plain text (spec 9.2 steps 2 and 6)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.mailintake.parsing import (
    BODY_MAX_LENGTH,
    SUBJECT_MAX_LENGTH,
    MalformedEmail,
    html_to_text,
    parse_email,
)
from apps.mailintake.tests.fakes import make_raw

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> bytes:
    return (FIXTURES / f"{name}.eml").read_bytes()


def test_mail02_plain_text() -> None:
    parsed = parse_email(load("plain_text"))
    assert (parsed.from_name, parsed.from_address) == ("Ana Pérez", "ana@alcaldia.gov.co")
    assert parsed.subject == "No funciona la impresora"
    assert parsed.body == ("Buenos días:\n\nLa impresora del segundo piso no enciende.\nGracias.")


def test_mail02_html_only_becomes_text_without_script() -> None:
    body = parse_email(load("html_only")).body
    assert body == (
        "Buenos días:\n\nEl portal muestra error 500.\n"
        "Ver el portal (https://alcaldia.gov.co/portal) y esto.\n\nValor < 5 & mayor"
    )


@pytest.mark.parametrize(
    "html",
    [
        "<scr<script>ipt>alert(1)</script>Hola",
        "<svg><script>alert(1)</script></svg>Hola",
        "<style><!--</style><script>alert(1)//--></script>Hola",
        '<p title="</p><script>alert(1)</script>">Hola</p>',
        "<noscript><p>alert(1)</p></noscript>Hola",
    ],
)
def test_mail02_broken_html_never_leaves_tags(html: str) -> None:
    text = html_to_text(html)
    assert "Hola" in text and "<script" not in text


def test_mail02_plain_text_is_preferred() -> None:
    assert parse_email(load("alternative")).body == "Version en texto."


def test_mail02_encoded_subjects() -> None:
    assert parse_email(load("subject_utf8")).subject == "Nómina: liquidación errónea"
    latin = parse_email(load("subject_latin1"))
    assert latin.subject == "Contraseña vencida y sesión cerrada"
    assert latin.from_name == "José Muñoz" and latin.body == "No puedo iniciar sesión."


@pytest.mark.parametrize("charset", ["x-inventado", "utf-8", "us-ascii"])
def test_mail02_unknown_or_wrong_charset_is_readable(charset: str) -> None:
    raw = (
        f"From: a@b.co\nSubject: s\nContent-Type: text/plain; charset={charset}\n"
        "Content-Transfer-Encoding: 8bit\n\n"
    ).encode() + "sesión".encode("cp1252")
    assert parse_email(raw).body == "sesión"


def test_mail02_body_is_truncated_with_a_notice() -> None:
    exact = parse_email(make_raw(body="a" * BODY_MAX_LENGTH)).body
    assert exact == "a" * BODY_MAX_LENGTH
    body = parse_email(make_raw(body="a" * (BODY_MAX_LENGTH + 1))).body
    assert len(body) == BODY_MAX_LENGTH and body.endswith("límite de caracteres.]")


def test_mail02_control_characters_are_removed() -> None:
    raw = b"From: a@b.co\nSubject: s\n\nuno\x00dos\x07\r\ntres"
    assert parse_email(raw).body == "unodos\ntres"


def test_mail02_missing_subject_and_body_have_a_text() -> None:
    parsed = parse_email(b"From: a@b.co\n\n")
    assert parsed.subject == "(Sin asunto)" and parsed.body == "(El correo no trae texto.)"
    long = parse_email(make_raw(subject="x" * 400))
    assert len(long.subject) == SUBJECT_MAX_LENGTH


@pytest.mark.parametrize("raw", [b"", b"\r\n", b"Subject: sin remitente\n\nhola"])
def test_mail02_without_sender_is_malformed(raw: bytes) -> None:
    with pytest.raises(MalformedEmail):
        parse_email(raw)
    with pytest.raises(MalformedEmail):
        parse_email(load("malformed"))
