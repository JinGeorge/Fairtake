"""The SMTP sender, against a small mail server on this machine (app spec §9)."""

from __future__ import annotations

import base64
import ipaddress
import logging
import smtplib
import socketserver
import ssl
import threading
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi.testclient import TestClient
from organiser_client import csrf_token, make_settings, request_link

from app.email import SUBJECT, MailServerDown, NotDelivered, make_mailer, smtp_batch, smtp_mailer
from app.main import create_app
from app.settings import SmtpSettings
from pipeline.config import load_config

TO = "pat@example.test"
TOKEN = "SECRET-TOKEN"
LINK = f"http://127.0.0.1:8000/signin/{TOKEN}"
PASSWORD = "smtp-pass-word"


def _make_certs(folder):
    """A test CA and a certificate for 127.0.0.1. Returns (ca file, server cert file, server key file)."""
    now = datetime.now(UTC)

    def build(name, issuer, key, issuer_key, extensions):
        b = (x509.CertificateBuilder()
             .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
             .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
             .public_key(key.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                            critical=False))
        for ext, critical in extensions:
            b = b.add_extension(ext, critical=critical)
        return b.sign(issuer_key, hashes.SHA256())

    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    usage = dict.fromkeys(("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                           "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only"), False)
    ca = build("Test CA", "Test CA", ca_key, ca_key, [
        (x509.BasicConstraints(ca=True, path_length=None), True),
        (x509.KeyUsage(**{**usage, "key_cert_sign": True}), True)])
    cert = build("127.0.0.1", "Test CA", key, ca_key, [
        (x509.BasicConstraints(ca=False, path_length=None), True),
        (x509.KeyUsage(**{**usage, "digital_signature": True}), True),
        (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False),
        (x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)])
    files = folder / "ca.pem", folder / "cert.pem", folder / "key.pem"
    files[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    files[1].write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    files[2].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return files


class _Handler(socketserver.BaseRequestHandler):
    """Enough SMTP for one message; records each command and whether it came over TLS."""

    def handle(self):
        srv, sock, tls = self.server, self.request, False
        f = sock.makefile("rb")

        def reply(line):
            sock.sendall(line.encode() + b"\r\n")

        reply("220 test ESMTP")
        try:
            while line := f.readline():
                command = line.decode().strip()
                srv.commands.append((command, tls))
                verb = command.split(" ")[0].upper()
                if verb == "EHLO":
                    sock.sendall(b"250-test\r\n")
                    if srv.offer_starttls and not tls:
                        sock.sendall(b"250-STARTTLS\r\n")
                    reply("250 AUTH PLAIN")
                elif verb == "STARTTLS":
                    reply("220 go ahead")
                    f.close()
                    sock = srv.tls.wrap_socket(sock, server_side=True)
                    f, tls = sock.makefile("rb"), True
                elif verb == "AUTH":
                    reply("235 ok" if srv.accept_login else "535 bad credentials")
                elif verb == "RCPT" and "refused" in command:
                    reply("550 no such mailbox")
                elif verb == "RCPT" and "later" in command:
                    reply("450 try later")
                elif verb == "DATA":
                    reply("354 send it")
                    data = b""
                    while (part := f.readline()) not in (b".\r\n", b""):
                        data += part
                    srv.messages.append(message_from_bytes(data, policy=policy.default))
                    reply("250 queued")
                elif verb == "QUIT":
                    reply("221 bye")
                    return
                else:
                    reply("250 ok")
        except OSError:  # the client refused the certificate or hung up
            pass
        finally:
            f.close()
            sock.close()


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    offer_starttls = True
    accept_login = True

    def verbs(self):
        return [c.split(" ")[0].upper() for c, _ in self.commands]


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    return _make_certs(tmp_path_factory.mktemp("certs"))


@pytest.fixture
def server(certs):
    with _Server(("127.0.0.1", 0), _Handler) as srv:
        srv.commands, srv.messages = [], []
        srv.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv.tls.load_cert_chain(certs[1], certs[2])
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        yield srv
        srv.shutdown()
        thread.join()


@pytest.fixture
def trusted(certs, monkeypatch):
    """Trust the test CA the way a real one is trusted, so the sender's own TLS checks run."""
    monkeypatch.setenv("SSL_CERT_FILE", str(certs[0]))


def smtp_settings(server, **changes) -> SmtpSettings:
    values = {"host": "127.0.0.1", "port": server.server_address[1], "sender": "Fairtake <signin@mail.example>",
              "username": "mailuser", "password": PASSWORD}
    return SmtpSettings(**{**values, **changes})


def send(server, **changes) -> None:
    smtp_mailer(smtp_settings(server, **changes), minutes=15)(TO, LINK)


def assert_failed_quietly(caplog, error: str) -> None:
    """One warning naming the error type, and none of the private values anywhere in the log."""
    assert [r.getMessage() for r in caplog.records if r.name == "app.email"] == [f"sign-in email not sent: {error}"]
    for private in (TO, TOKEN, PASSWORD, "mailuser"):
        assert private not in caplog.text


# -- a message that arrives ---------------------------------------------------


def test_the_message_arrives_with_the_link(server, trusted, caplog):
    send(server)
    [msg] = server.messages
    assert (msg["To"], msg["From"], msg["Subject"]) == (TO, "Fairtake <signin@mail.example>", SUBJECT)
    assert LINK in msg.get_content()
    assert "15 minutes" in msg.get_content()
    assert any(c.upper().startswith("MAIL FROM:<SIGNIN@MAIL.EXAMPLE>") for c, _ in server.commands)
    assert [c.split(":")[1] for c, _ in server.commands if c.upper().startswith("RCPT")] == [f"<{TO}>"]
    assert not caplog.records


def test_the_message_has_a_date_and_an_id_without_this_computers_name(server, trusted):
    send(server)
    [msg] = server.messages
    assert abs(parsedate_to_datetime(msg["Date"]) - datetime.now(UTC)) < timedelta(minutes=1)
    assert msg["Message-ID"].endswith("@mail.example>")


def test_login_and_message_go_only_over_tls(server, trusted):
    send(server)
    assert {c.split(" ")[0].upper() for c, tls in server.commands if not tls} == {"EHLO", "STARTTLS"}
    [auth] = [c for c, tls in server.commands if c.startswith("AUTH") and tls]
    assert base64.b64decode(auth.split(" ")[2]) == f"\0mailuser\0{PASSWORD}".encode()


def test_no_login_without_a_username(server, trusted):
    send(server, username=None, password=None)
    assert len(server.messages) == 1
    assert "AUTH" not in server.verbs()


# -- failures: nothing sent, nothing private logged, nothing raised -------------


def test_nothing_is_sent_without_starttls(server, trusted, caplog):
    server.offer_starttls = False
    send(server)
    assert server.messages == []
    assert not {"AUTH", "MAIL", "DATA"} & set(server.verbs())
    assert_failed_quietly(caplog, "SMTPNotSupportedError")


def test_nothing_is_sent_to_an_untrusted_server(server, caplog):
    send(server)  # the test CA is not trusted here
    assert server.messages == []
    assert not {"AUTH", "MAIL", "DATA"} & set(server.verbs())
    assert_failed_quietly(caplog, "SSLCertVerificationError")


def test_a_refused_login_sends_nothing(server, trusted, caplog):
    server.accept_login = False
    send(server)
    assert server.messages == []
    assert_failed_quietly(caplog, "SMTPAuthenticationError")


def test_an_unreachable_server_is_logged_by_type_only(server, monkeypatch, caplog):
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError(f"{TO} {LINK}")

    monkeypatch.setattr(smtplib.SMTP, "connect", refuse)
    send(server)
    assert_failed_quietly(caplog, "ConnectionRefusedError")


def test_a_password_that_cannot_be_encoded_is_logged_by_type_only(server, trusted, caplog):
    send(server, password=PASSWORD + "é")
    assert server.messages == []
    assert_failed_quietly(caplog, "UnicodeEncodeError")


# -- batches (member emails) ----------------------------------------------------


def test_a_batch_uses_one_connection_and_survives_a_refusal(server, trusted):
    with smtp_batch(smtp_settings(server))() as deliver:
        deliver("a@example.test", "Hello", "one")
        for address, permanent in (("refused@example.test", True), ("later@example.test", False)):
            with pytest.raises(NotDelivered) as e:
                deliver(address, "Hello", "two")
            assert e.value.permanent is permanent
            assert address not in str(e.value)
        deliver("b@example.test", "Hello", "three")
    assert [m["To"] for m in server.messages] == ["a@example.test", "b@example.test"]
    assert server.verbs().count("AUTH") == 1


def test_a_batch_reports_a_server_that_refuses_the_login(server, trusted):
    server.accept_login = False
    with pytest.raises(MailServerDown, match="^SMTPAuthenticationError$"):
        with smtp_batch(smtp_settings(server))():
            pass


# -- through the sign-in page ---------------------------------------------------


def _smtp_app(db_url, master_key, sessions, server):
    settings = make_settings(db_url, master_key, email_backend="smtp")
    object.__setattr__(settings, "smtp", smtp_settings(server))
    return create_app(settings, sessions, mailer=make_mailer(settings))


def test_the_emailed_link_signs_in_once(db_url, master_key, sessions, server, trusted):
    with TestClient(_smtp_app(db_url, master_key, sessions, server), follow_redirects=False) as client:
        request_link(client, TO)
        [msg] = server.messages
        path = next(line for line in msg.get_content().splitlines() if "/signin/" in line).partition(load_config().app.base_url)[2]
        data = {"csrf_token": csrf_token(client)}
        assert client.post(path, data=data).headers["location"] == "/polls"
        assert client.post(path, data=data).status_code == 400


def test_the_page_answers_the_same_when_sending_fails(db_url, master_key, sessions, server, trusted, caplog):
    caplog.set_level(logging.WARNING)
    with TestClient(_smtp_app(db_url, master_key, sessions, server), follow_redirects=False) as client:
        sent = request_link(client, TO)
        server.accept_login = False
        failed = request_link(client, TO)
    assert len(server.messages) == 1
    assert (sent.status_code, sent.text) == (failed.status_code, failed.text)
