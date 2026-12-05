"""Outgoing mail for the Auth_Service (task 7.13; Req 5.5, 6.1, 6.4, 6.10, 17.6).

* :class:`Mailer` is the one interface the mail jobs (:mod:`luim.workers.auth_mail`)
  use. :class:`SmtpMailer` sends through ``email.smtp_host`` / ``email.smtp_port``
  as ``email.from_address`` with optional server-side ``SMTP_USERNAME`` /
  ``SMTP_PASSWORD`` secrets (implicit TLS on port 465, otherwise STARTTLS).
  :class:`FakeMailer` keeps messages in memory for tests. :class:`ConsoleMailer`
  reports only masked metadata in local development, and :class:`NoMailMailer`
  is available only for an explicitly approved no-mail plan.
* Templates are plain text files under ``luim/templates/email/``: the first line
  is ``Subject: ...``, then a blank line, then the body. Placeholders use
  :class:`string.Template` syntax (``$app_name``, ``$link`` ...); a missing value is
  an error, so a mail is never sent with a raw placeholder. Values come from
  config (``app.name``, ``app.public_base_url``), never from invented details.

Nothing here logs a recipient address in full (only :func:`mask_email`), a
message body or a link: bodies carry single-use tokens (Req 6.2).
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
import string
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from importlib import resources
from typing import TYPE_CHECKING, Any, Protocol, TextIO, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from luim.config.schema import AppConfig

__all__ = [
    "TEMPLATE_NAMES",
    "ConsoleMailer",
    "FakeMailer",
    "MailMessage",
    "Mailer",
    "MailerUnavailable",
    "NoMailMailer",
    "SmtpMailer",
    "build_mailer",
    "mask_address",
    "render_message",
    "render_template",
]

logger = logging.getLogger(__name__)

TEMPLATE_PACKAGE = "luim.templates"
TEMPLATE_DIR = "email"
TEMPLATE_NAMES: tuple[str, ...] = (
    "verification",
    "registration_attempt",
    "password_reset",
    "password_changed",
    "lockout",
    "export_ready",  # Privacy_Service export notice (luim.privacy.export, Req 21.7)
)
DEFAULT_TIMEOUT_S = 10.0
IMPLICIT_TLS_PORT = 465
MAX_SUBJECT_LENGTH = 200


class MailerUnavailable(RuntimeError):
    """Mail could not be sent (not configured, TLS refused, server error). Safe to retry."""


@dataclass(frozen=True)
class MailMessage:
    """One plain-text mail. ``to`` and ``body`` stay out of ``repr`` (address, token links)."""

    to: str = field(repr=False)
    subject: str
    body: str = field(repr=False)


@runtime_checkable
class Mailer(Protocol):
    async def send(self, message: MailMessage) -> None: ...


def mask_address(address: str) -> str:
    """``alice@example.com`` -> ``a***@example.com`` (same rule as the Log_Redactor)."""
    from luim.security.redactor import mask_email

    return mask_email(address)


# ------------------------------------------------------------------ templates


def _template_text(name: str) -> str:
    if name not in TEMPLATE_NAMES:
        raise ValueError(f"unknown email template {name!r}")
    return (
        resources.files(TEMPLATE_PACKAGE).joinpath(TEMPLATE_DIR).joinpath(f"{name}.txt").read_text("utf-8")
    )


def render_template(name: str, context: Mapping[str, object]) -> tuple[str, str]:
    """``(subject, body)`` of template ``name`` with ``context`` substituted.

    Raises ``ValueError`` for an unknown template, a malformed file or a missing value.
    """
    text = _template_text(name).replace("\r\n", "\n")
    first, sep, body = text.partition("\n")
    if not first.startswith("Subject:") or not sep:
        raise ValueError(f"email template {name!r} must start with a 'Subject:' line")
    values = {key: str(value) for key, value in context.items()}
    try:
        subject = string.Template(first[len("Subject:"):].strip()).substitute(values)
        rendered = string.Template(body.lstrip("\n")).substitute(values)
    except (KeyError, ValueError) as exc:
        raise ValueError(f"email template {name!r} is missing a value or has a bad placeholder") from exc
    # Header safety: a subject never spans lines, whatever the config holds.
    subject = " ".join(subject.split())[:MAX_SUBJECT_LENGTH]
    return subject, rendered


def render_message(name: str, to: str, context: Mapping[str, object]) -> MailMessage:
    subject, body = render_template(name, context)
    return MailMessage(to=to, subject=subject, body=body)


# ------------------------------------------------------------------ mailers


class FakeMailer:
    """In-memory outbox (tests). Set ``fail = True`` to simulate an unreachable server."""

    def __init__(self) -> None:
        self.outbox: list[MailMessage] = []
        self.fail = False
        self._lock = threading.Lock()

    async def send(self, message: MailMessage) -> None:
        if self.fail:
            raise MailerUnavailable("fake mailer set to fail")
        with self._lock:
            self.outbox.append(message)

    def to(self, address: str) -> list[MailMessage]:
        with self._lock:
            return [m for m in self.outbox if m.to == address]


class NoMailMailer:
    """Explicit local/no-mail sink that never emits a body, link, or token."""

    async def send(self, _message: MailMessage) -> None:
        # Deliberately do not log the message. Its body may contain a one-time token.
        return None


class ConsoleMailer:
    """Safe development sink that reports mail metadata without message bodies.

    Authentication messages contain single-use links. The old console behavior
    printed those links, which made local logs a credential transport. This sink
    therefore keeps only a masked recipient and a static subject.
    """

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream
        self._lock = threading.Lock()

    async def send(self, message: MailMessage) -> None:
        out = self.stream if self.stream is not None else sys.stderr
        text = (
            "----- email metadata (development only; body suppressed) -----\n"
            f"To: {mask_address(message.to)}\nSubject: {message.subject}\n"
            "----- end email metadata -----\n"
        )
        with self._lock:
            out.write(text)
            out.flush()


class SmtpMailer:
    """SMTP delivery (``smtplib`` in a worker thread)."""

    def __init__(
        self,
        host: str,
        port: int,
        from_address: str,
        *,
        username: str | None = None,
        password: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_S,
        require_tls: bool = True,
    ) -> None:
        if not host or not port or not from_address:
            raise ValueError("host, port and from_address are required")
        self.host = host
        self.port = int(port)
        self.from_address = from_address
        self._username = username
        self._password = password
        self.timeout = timeout
        self.require_tls = require_tls

    def __repr__(self) -> str:  # never show credentials
        return f"SmtpMailer(host={self.host!r}, port={self.port})"

    @classmethod
    def from_config(cls, config: AppConfig, **kwargs: Any) -> SmtpMailer:
        section = config.email
        if not (section.smtp_host and section.smtp_port and section.from_address):
            raise MailerUnavailable("email.smtp_host, email.smtp_port and email.from_address must be set")
        username = config.secrets.smtp_username
        password = config.secrets.smtp_password
        if (username is None) != (password is None):
            raise MailerUnavailable("SMTP_USERNAME and SMTP_PASSWORD must be supplied together")
        if section.smtp_auth_required and (username is None or password is None):
            raise MailerUnavailable("SMTP credentials are required by email.smtp_auth_required")
        return cls(
            section.smtp_host,
            section.smtp_port,
            section.from_address,
            username=username.get_secret_value() if username is not None else None,
            password=password.get_secret_value() if password is not None else None,
            require_tls=section.require_tls,
            **kwargs,
        )

    def _mime(self, message: MailMessage) -> EmailMessage:
        mime = EmailMessage()
        mime["From"] = self.from_address
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime["Date"] = formatdate(localtime=False, usegmt=True)
        domain = self.from_address.rpartition("@")[2] or None
        mime["Message-ID"] = make_msgid(domain=domain)
        mime.set_content(message.body)
        return mime

    def _send_sync(self, message: MailMessage) -> None:
        mime = self._mime(message)
        context = ssl.create_default_context()
        try:
            if self.port == IMPLICIT_TLS_PORT:
                client: smtplib.SMTP = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context)
            else:
                client = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
            with client:
                if self.port != IMPLICIT_TLS_PORT:
                    client.ehlo()
                    if client.has_extn("starttls"):
                        client.starttls(context=context)
                        client.ehlo()
                    elif self.require_tls:
                        raise MailerUnavailable("SMTP server does not offer STARTTLS")
                if self._username:
                    client.login(self._username, self._password or "")
                client.send_message(mime)
        except MailerUnavailable:
            raise
        except (smtplib.SMTPException, OSError) as exc:
            # Class name only: SMTP replies can echo the recipient address.
            raise MailerUnavailable(f"SMTP delivery failed ({type(exc).__name__})") from exc

    async def send(self, message: MailMessage) -> None:
        await asyncio.to_thread(self._send_sync, message)
        logger.info("mail sent to %s subject=%r", mask_address(message.to), message.subject)


def build_mailer(config: AppConfig, *, stream: TextIO | None = None) -> Mailer:
    """Build the configured SMTP mailer or an explicitly approved no-mail sink.

    Production never falls back to a console sink. The no-mail path requires
    both the approval flag and written plan text in ``email`` configuration.
    """
    section = config.email
    any_smtp_setting = any((section.smtp_host, section.smtp_port, section.from_address))
    complete_smtp = all((section.smtp_host, section.smtp_port, section.from_address))
    if section.no_mail_plan_approved:
        if any_smtp_setting:
            raise MailerUnavailable("email.no_mail_plan_* cannot be combined with SMTP settings")
        if not section.no_mail_plan_documentation:
            raise MailerUnavailable("email.no_mail_plan_documentation is required for the no-mail plan")
        return NoMailMailer()
    if section.no_mail_plan_documentation:
        raise MailerUnavailable("email.no_mail_plan_documentation requires email.no_mail_plan_approved")
    if any_smtp_setting and not complete_smtp:
        raise MailerUnavailable("email.smtp_host, email.smtp_port and email.from_address must be set together")
    if complete_smtp:
        return SmtpMailer.from_config(config)
    if config.profile == "prod":
        raise MailerUnavailable(
            "production auth mail is not ready; configure SMTP or an approved no-mail plan"
        )
    logger.warning("email.* is not configured: auth mail metadata is written to the console (development only)")
    return ConsoleMailer(stream)
