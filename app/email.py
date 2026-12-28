"""Sending emails: sign-in links (app spec §9) and member links (``app.members``).

- ``console`` (development and demos): prints each link to standard output. Refused in production (``app.settings``).
- ``smtp``: sends through the SMTP server in ``.env`` (``FAIRTAKE_SMTP_*``),
  always over STARTTLS.

A send that fails is logged by error type only and never raised to the page:
the sign-in page answers the same whatever happens (no account discovery).

Member emails go out in batches over one connection (``make_open_mail``). There
a failure is raised, so the worker can try again: ``NotDelivered`` for one
email, ``MailServerDown`` when nothing can be sent.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parseaddr

from app.settings import AppSettings, SmtpSettings

log = logging.getLogger(__name__)

Mailer = Callable[[str, str], None]  # (to address, sign-in link)
Deliver = Callable[[str, str, str], None]  # (to address, subject, text)
OpenMail = Callable[[], AbstractContextManager[Deliver]]

SUBJECT = "Your Fairtake sign-in link"


class NotDelivered(Exception):
    """The server refused this email. Carries an error type only."""

    def __init__(self, error: str, *, permanent: bool):
        super().__init__(error)
        self.permanent = permanent


class MailServerDown(Exception):
    """No email can be sent now. Carries an error type only."""


def body(link: str, minutes: int) -> str:
    return (f"Use this link to sign in to Fairtake:\n\n{link}\n\n"
            f"It works once, for {minutes} minutes. If you didn't ask to sign in, ignore this email.\n")


def console_mailer(to: str, link: str) -> None:
    print(f"[fairtake] sign-in link for {to}: {link}", flush=True)


def _message(sender: str, to: str, subject: str, text: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Date"] = format_datetime(datetime.now(UTC))
    # The sender's domain, because the default is this computer's own name.
    msg["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rpartition("@")[2] or "localhost")
    msg.set_content(text)
    return msg


@contextmanager
def _connect(smtp: SmtpSettings) -> Iterator[smtplib.SMTP]:
    with smtplib.SMTP(smtp.host, smtp.port, timeout=15) as server:
        server.starttls(context=ssl.create_default_context())
        if smtp.username:
            server.login(smtp.username, smtp.password or "")
        yield server


def smtp_mailer(smtp: SmtpSettings, minutes: int) -> Mailer:
    def send(to: str, link: str) -> None:
        try:
            msg = _message(smtp.sender, to, SUBJECT, body(link, minutes))
            with _connect(smtp) as server:
                server.send_message(msg)
        except (OSError, smtplib.SMTPException, ValueError) as e:  # ValueError: a setting that can't be encoded
            log.warning("sign-in email not sent: %s", type(e).__name__)

    return send


def make_mailer(settings: AppSettings) -> Mailer:
    cfg = settings.config.app
    if cfg.email_backend == "smtp":
        if settings.smtp is None:  # build_settings always fills it for smtp
            raise RuntimeError("email_backend is smtp but no SMTP settings were loaded")
        return smtp_mailer(settings.smtp, cfg.login_token_minutes)
    return console_mailer


@contextmanager
def _console_batch() -> Iterator[Deliver]:
    def deliver(to: str, subject: str, text: str) -> None:
        print(f"[fairtake] email to {to}: {subject}\n{text}", flush=True)

    yield deliver


def smtp_batch(smtp: SmtpSettings) -> OpenMail:
    @contextmanager
    def open_mail() -> Iterator[Deliver]:
        def deliver(to: str, subject: str, text: str) -> None:
            try:
                server.send_message(_message(smtp.sender, to, subject, text))
            except smtplib.SMTPRecipientsRefused as e:
                code = next(iter(e.recipients.values()))[0]
                raise NotDelivered(type(e).__name__, permanent=code >= 500) from None
            except smtplib.SMTPResponseException as e:
                raise NotDelivered(type(e).__name__, permanent=e.smtp_code >= 500) from None

        try:
            with _connect(smtp) as server:
                yield deliver
        except (OSError, smtplib.SMTPException, ValueError) as e:
            raise MailServerDown(type(e).__name__) from None

    return open_mail


def make_open_mail(settings: AppSettings) -> OpenMail:
    if settings.config.app.email_backend == "smtp":
        if settings.smtp is None:
            raise RuntimeError("email_backend is smtp but no SMTP settings were loaded")
        return smtp_batch(settings.smtp)
    return _console_batch
