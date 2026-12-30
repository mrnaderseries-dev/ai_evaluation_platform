"""The invoker notes whether it connected; proxies, TLS checks and redirects stay as they were."""

from __future__ import annotations

import socket
import ssl
import threading
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address

import pytest

from tests.evaluation.test_agent_failure_codes import answer, failure_of, serving
from tests.evaluation.test_http_invoker import ask, invoker

GOOD = answer(200, b'{"content": "4"}')


def reached(url, **settings):
    error, failure = failure_of(url, **settings)
    assert error.failed_request.code is failure.code
    assert error.failed_request.http_status == failure.http_status
    return error.failed_request.reached_agent


def read_request(connection):
    data = connection.recv(65536)
    head, _, sent = data.partition(b"\r\n\r\n")
    lengths = [int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.startswith(b"Content-Length")]
    missing = sum(lengths) - len(sent)
    while missing > 0:
        more = connection.recv(65536)
        if not more:
            break
        data += more
        missing -= len(more)
    return data


@contextmanager
def raw_server(reply, wrap=lambda connection: connection):
    listener = socket.create_server(("127.0.0.1", 0))
    seen = []

    def run():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            try:
                with wrap(connection) as wrapped:
                    seen.append(read_request(wrapped))
                    wrapped.sendall(reply)
            except OSError:
                connection.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1], seen
    finally:
        with suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        thread.join(5)
        assert not thread.is_alive(), "the test server thread did not stop"


@pytest.fixture()
def certificate(tmp_path):
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "local test")])
    now = datetime.now(timezone.utc)
    signed = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path = tmp_path / "local.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ) + signed.public_bytes(serialization.Encoding.PEM)
    )
    return path


def test_a_tls_agent_is_reached_only_when_its_certificate_is_trusted(certificate, monkeypatch):
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(certificate)
    with raw_server(GOOD, lambda connection: server.wrap_socket(connection, server_side=True)) as (port, seen):
        url = f"https://127.0.0.1:{port}/"
        assert reached(url, timeout=5) == "NO"
        assert seen == []
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
        assert ask(invoker(url, timeout=5)).content == "4"


def test_a_failed_tls_handshake_did_not_reach_the_agent():
    with raw_server(b"HTTP/1.1 400 X\r\n\r\n") as (port, _seen):
        assert reached(f"https://127.0.0.1:{port}/", timeout=5) == "NO"


def test_a_proxy_from_the_environment_is_used_and_its_error_is_a_maybe(monkeypatch):
    with raw_server(answer(502)) as (port, seen):
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        assert reached("http://agent.invalid/evaluate", timeout=5) == "MAYBE"
    assert len(seen) == 3 and seen[0].startswith(b"POST http://agent.invalid/evaluate ")


def test_a_proxy_that_opens_no_tunnel_did_not_reach_the_agent(monkeypatch):
    with raw_server(answer(502)) as (port, seen):
        monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{port}")
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        assert reached("https://agent.invalid/evaluate", timeout=5) == "NO"
    assert seen[0].startswith(b"CONNECT agent.invalid:443 ")


def test_a_redirect_is_followed_as_before():
    with raw_server(GOOD) as (port, seen):
        moved = answer(302, headers=b"Location: http://127.0.0.1:%d/new\r\n" % port)
        with serving(moved) as (url, _first):
            assert ask(invoker(url)).content == "4"
    assert seen[0].startswith(b"GET /new ")


def test_a_redirect_to_a_closed_port_reached_a_server_first():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    with serving(answer(302, headers=b"Location: http://127.0.0.1:%d/\r\n" % port)) as (url, _seen):
        assert reached(url, timeout=5, max_attempts=1) == "MAYBE"
