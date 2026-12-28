"""Sending sign-in emails (app spec §9).

- ``console`` (development and demos): prints the sign-in link to the server's
  standard output. Refused in production (``app.settings``).
- ``smtp``: sends through the SMTP server in ``.env`` (``FAIRTAKE_SMTP_*``),
  always over STARTTLS.

A send that fails is logged by error type only and never raised to the page:
the sign-in page answers the same whatever happens (no account discovery).
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parseaddr

from app.settings import AppSettings, SmtpSettings

log = logging.getLogger(__name__)

Mailer = Callable[[str, str], None]  # (to address, sign-in link)

SUBJECT = "Your Fairtake sign-in link"


def body(link: str, minutes: int) -> str:
    return (f"Use this link to sign in to Fairtake:\n\n{link}\n\n"
            f"It works once, for {minutes} minutes. If you didn't ask to sign in, ignore this email.\n")


def console_mailer(to: str, link: str) -> None:
    print(f"[fairtake] sign-in link for {to}: {link}", flush=True)


def _message(sender: str, to: str, link: str, minutes: int) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, SUBJECT
    msg["Date"] = format_datetime(datetime.now(UTC))
    # The sender's domain, because the default is this computer's own name.
    msg["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rpartition("@")[2] or "localhost")
    msg.set_content(body(link, minutes))
    return msg


def smtp_mailer(smtp: SmtpSettings, minutes: int) -> Mailer:
    def send(to: str, link: str) -> None:
        try:
            msg = _message(smtp.sender, to, link, minutes)
            with smtplib.SMTP(smtp.host, smtp.port, timeout=15) as server:
                server.starttls(context=ssl.create_default_context())
                if smtp.username:
                    server.login(smtp.username, smtp.password or "")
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
