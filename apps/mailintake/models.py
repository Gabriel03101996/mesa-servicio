"""Support mailbox and inbound emails (MAIL-01, MAIL-06, MAIL-09; spec 8.2, 9.1, 9.2).

``Mailbox`` holds the IMAP connection data, its application password encrypted at rest
(``credentials``, spec 8.1) and the state of the last readings shown in Administración.
At most one mailbox is active.

``InboundEmail`` is one downloaded message: ``poll_mailbox`` registers it as pending with its
original ``.eml`` in the private storage; ``process_inbound_email`` turns it into a ticket
(MAIL-02). ``message_id`` is unique in the database, so the same message is never registered
twice (MAIL-06), and the trigger of migration 0003 never lets its ``ticket`` change once set,
so one email never generates two tickets.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

from django.core.files.storage import Storage, storages
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.fields import EncryptedTextField
from apps.core.models import BaseModel

IMAPS_PORT = 993
DEFAULT_FOLDER = "INBOX"
DEFAULT_PROCESSED_FOLDER = "Procesados"
LAST_ERROR_MAX_LENGTH = 500
# RFC 5322: a header line has at most 998 characters.
HEADER_MAX_LENGTH = 998


class Mailbox(BaseModel):
    """The IMAP support mailbox (MAIL-01; spec 8.2, 9.1)."""

    address = models.EmailField(_("dirección del buzón"), max_length=254)
    host = models.CharField(_("servidor IMAP"), max_length=255)
    port = models.PositiveIntegerField(_("puerto"), default=IMAPS_PORT)
    username = models.CharField(_("usuario"), max_length=255)
    credentials = EncryptedTextField(_("contraseña de aplicación"))
    folder = models.CharField(_("carpeta de entrada"), max_length=200, default=DEFAULT_FOLDER)
    processed_folder = models.CharField(
        _("carpeta de procesados"), max_length=200, default=DEFAULT_PROCESSED_FOLDER
    )
    use_tls = models.BooleanField(_("usar TLS"), default=True)
    default_ticket_type = models.ForeignKey(
        "catalog.TicketType",
        verbose_name=_("tipo de ticket por defecto"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    is_active = models.BooleanField(_("activo"), default=True)
    last_polled_at = models.DateTimeField(_("última lectura"), null=True, blank=True)
    last_success_at = models.DateTimeField(_("último éxito"), null=True, blank=True)
    last_error = models.CharField(_("último error"), max_length=LAST_ERROR_MAX_LENGTH, blank=True)
    consecutive_failures = models.PositiveIntegerField(_("fallos seguidos"), default=0)
    alert_sent_at = models.DateTimeField(_("aviso de fallos enviado el"), null=True, blank=True)

    class Meta:
        verbose_name = _("buzón")
        verbose_name_plural = _("buzones")
        ordering = ("id",)
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(Lower("address"), name="mailintake_mailbox_address_uniq"),
            models.UniqueConstraint(
                fields=["is_active"],
                condition=Q(is_active=True),
                name="mailintake_mailbox_single_active",
            ),
            models.CheckConstraint(
                condition=Q(port__gte=1) & Q(port__lte=65535),
                name="mailintake_mailbox_port_range",
            ),
            models.CheckConstraint(
                condition=~Q(folder=F("processed_folder")),
                name="mailintake_mailbox_folders_differ",
            ),
        ]

    def __str__(self) -> str:
        return self.address

    def get_absolute_url(self) -> str:
        return reverse("mailintake:mailbox")


class InboundStatus(models.TextChoices):
    """State of an inbound email (spec 8.2, 9.2): registered as pending by ``poll_mailbox``."""

    PENDING = "pending", _("Pendiente")
    PROCESSED = "processed", _("Procesado")
    REJECTED = "rejected", _("Rechazado")
    ERROR = "error", _("Error")


def eml_storage() -> Storage:
    """The private storage of T49 (``STORAGES["attachments"]``): no URL, never public."""
    return storages["attachments"]


def eml_upload_to(instance: Any, filename: str) -> str:
    """``eml/AAAA/MM/<uuid>.eml``: the name never comes from the message."""
    now = timezone.now()
    return f"eml/{now:%Y}/{now:%m}/{uuid.uuid4().hex}.eml"


class InboundEmail(BaseModel):
    """One message downloaded from the mailbox (MAIL-01, MAIL-06, MAIL-09; spec 8.2, 9.2)."""

    mailbox = models.ForeignKey(
        Mailbox,
        verbose_name=_("buzón"),
        on_delete=models.PROTECT,
        related_name="inbound_emails",
    )
    message_id = models.CharField(_("Message-ID"), max_length=HEADER_MAX_LENGTH, unique=True)
    in_reply_to = models.CharField(_("In-Reply-To"), max_length=HEADER_MAX_LENGTH, blank=True)
    references = models.TextField(_("References"), blank=True)
    from_address = models.CharField(_("remitente"), max_length=320, blank=True)
    subject = models.CharField(_("asunto"), max_length=HEADER_MAX_LENGTH, blank=True)
    received_at = models.DateTimeField(_("recibido el"))
    status = models.CharField(
        _("estado"),
        max_length=10,
        choices=InboundStatus.choices,
        default=InboundStatus.PENDING,
    )
    reason = models.TextField(_("motivo"), blank=True)
    ticket = models.ForeignKey(
        "tickets.Ticket",
        verbose_name=_("ticket"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="inbound_emails",
    )
    eml_file = models.FileField(
        _("correo original (.eml)"), storage=eml_storage, upload_to=eml_upload_to, max_length=255
    )
    uid = models.PositiveBigIntegerField(_("UID IMAP"))
    uidvalidity = models.PositiveBigIntegerField(_("UIDVALIDITY IMAP"))
    # MAIL-02: an answer to an existing ticket stays pending with this mark for MAIL-03.
    is_reply = models.BooleanField(_("respuesta por procesar (MAIL-03)"), default=False)
    # Spec 9.2: attempts already started, and when the next one may start.
    attempts = models.PositiveSmallIntegerField(_("intentos"), default=0)
    next_attempt_at = models.DateTimeField(_("próximo intento"), null=True, blank=True)

    class Meta:
        verbose_name = _("correo entrante")
        verbose_name_plural = _("correos entrantes")
        ordering = ("created_at", "id")
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.CheckConstraint(
                condition=Q(status__in=InboundStatus.values),
                name="mailintake_inbound_status_valid",
            ),
            models.CheckConstraint(
                condition=~Q(message_id=""), name="mailintake_inbound_message_id_not_empty"
            ),
            models.CheckConstraint(
                condition=~Q(status=InboundStatus.PROCESSED) | Q(ticket__isnull=False),
                name="mailintake_inbound_processed_has_ticket",
            ),
            models.CheckConstraint(
                condition=~Q(status=InboundStatus.PENDING) | Q(ticket__isnull=True),
                name="mailintake_inbound_pending_no_ticket",
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            # The queue that MAIL-02 processes.
            models.Index(fields=["status", "created_at"], name="mailintake_inbound_status_idx"),
        ]

    def __str__(self) -> str:
        return self.message_id
