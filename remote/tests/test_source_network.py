"""A network source that stops sending fails within its deadline, never hangs:
a torrent with no pieces, or an HTTP server that stalls, at the start or later."""

from __future__ import annotations

import contextlib
import datetime
import http.server
import ipaddress
import ssl
import threading
import time
from pathlib import Path

import pytest
from av.error import FFmpegError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from strawberry_cord_testing.media import make_clip, remux_to_mkv

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.media.source import PlainSource, SourceUnavailable
from strawberry_remote.core.media.source import probe as probe
from strawberry_remote.core.media.source.errors import SourceFailed, SourceStalled
from strawberry_remote.core.media.source.pyav_source import PyAVSource

from .support.serving import serving

DEADLINE = 1.0


@pytest.fixture(scope="module")
def mkv(tmp_path_factory):
    folder = tmp_path_factory.mktemp("network")
    return remux_to_mkv(make_clip(folder / "a.mp4", seconds=6.0), folder / "a.mkv")


@pytest.fixture
def short_deadlines(monkeypatch):
    monkeypatch.setattr(probe, "NETWORK_OPEN_SECONDS", DEADLINE)
    monkeypatch.setattr(probe, "NETWORK_READ_SECONDS", DEADLINE)


@contextlib.contextmanager
def stalling(body: bytes, *, send: int | None):
    """Headers and the first `send` bytes of `body`, then silence; `None` is
    silence before even the headers."""
    release = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            with contextlib.suppress(OSError):
                if send is not None:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Accept-Ranges", "none")
                    self.end_headers()
                    self.wfile.write(body[:send])
                    self.wfile.flush()
                _ = release.wait(30)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/secret/path.mkv?token=abc"
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_a_file_has_no_deadline_and_a_network_source_has_both(mkv):
    with probe.open_container(str(mkv)) as local:
        assert (local.open_timeout, local.read_timeout) == (None, None)
    with serving(mkv.read_bytes()) as url, probe.open_container(url) as remote:
        assert remote.open_timeout == probe.NETWORK_OPEN_SECONDS
        assert remote.read_timeout == probe.NETWORK_READ_SECONDS


@pytest.mark.parametrize("send", [None, 0], ids=["no-answer", "no-bytes"])
def test_a_server_that_never_sends_fails_the_open(mkv, short_deadlines, send):
    with stalling(mkv.read_bytes(), send=send) as url:
        started = time.monotonic()
        with pytest.raises(SourceStalled) as caught:
            _ = probe.open_container(url)
        assert time.monotonic() - started < DEADLINE + 3
    assert "127.0.0.1" in str(caught.value)
    assert "secret" not in str(caught.value) and "token" not in str(caught.value)


def test_a_source_that_never_opens_is_unavailable_and_keeps_its_url_private(
    mkv, short_deadlines
):
    with stalling(mkv.read_bytes(), send=None) as url:
        with pytest.raises(SourceUnavailable) as caught:
            _ = PlainSource(url)
    assert "secret" not in str(caught.value) and "token" not in str(caught.value)


def test_a_stall_part_way_fails_the_readers_instead_of_ending(mkv, short_deadlines):
    """What a torrent running out of peers did: the queue moved on as if the
    film had ended. The readers get what was made, then `SourceFailed`."""
    body = mkv.read_bytes()
    with stalling(body, send=len(body) // 2) as url:
        source = PyAVSource(
            url,
            codec=VIDEO_CODECS["H264"],
            width=320,
            height=240,
            framerate=30,
            bitrate=400_000,
            buffered=True,
        )
        with source:
            frames = 0
            started = time.monotonic()
            with pytest.raises(SourceFailed) as caught:
                for _ in source.video.iter_timed():
                    frames += 1
            assert time.monotonic() - started < DEADLINE + 10
            assert frames > 0, "what was made before the stall is still sent"
            assert isinstance(caught.value.__cause__, SourceStalled)
            assert isinstance(source.failure, SourceStalled)
            with pytest.raises(SourceFailed):
                list(source.audio.iter_timed())
    assert "secret" not in str(caught.value)


def _self_signed(folder: Path) -> tuple[Path, Path]:
    """A certificate for 127.0.0.1 that no authority signed."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert, secret = folder / "cert.pem", folder / "key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, secret


@pytest.fixture
def https(mkv, tmp_path):
    """A clip served over HTTPS with a certificate no authority signed: its URL
    and the certificate, to trust it by."""
    cert, secret = _self_signed(tmp_path)
    body = mkv.read_bytes()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, secret)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"https://127.0.0.1:{server.server_port}/v.mkv", cert
    finally:
        server.shutdown()
        server.server_close()


def test_a_server_whose_certificate_nobody_vouches_for_is_refused(https):
    """The bug this catches: certificate checks were off for every network open,
    so anyone between here and a media host could serve the stream."""
    url, _ = https
    with pytest.raises(FFmpegError):
        probe.open_container(url).close()


def test_the_same_server_opens_once_its_certificate_is_trusted(https, monkeypatch):
    """The control: what refused the server above is the certificate check."""
    url, cert = https
    monkeypatch.setattr(probe.certifi, "where", lambda: str(cert))
    probe.open_container(url).close()


def test_artwork_checks_certificates_too(https, monkeypatch):
    """The bug this catches: the still taken for audio-only artwork opened links
    on its own, with no certificate check."""
    from strawberry_remote.library.still import still

    url, cert = https
    assert still(url) is None
    monkeypatch.setattr(probe.certifi, "where", lambda: str(cert))
    assert still(url) is not None
