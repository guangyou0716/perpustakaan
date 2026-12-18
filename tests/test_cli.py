from __future__ import annotations

import http.server
import io
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager

import pytest

from perpustakaan.__main__ import hash_password_command, healthcheck_command
from perpustakaan.auth import valid_hash_format, verify_password


@contextmanager
def _health_server(status: int, body: bytes):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/healthz"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_healthcheck_ok():
    with _health_server(200, b"ok") as url:
        assert healthcheck_command(["--url", url]) == 0


def test_healthcheck_wrong_body():
    with _health_server(200, b"starting") as url:
        assert healthcheck_command(["--url", url]) == 1


def test_healthcheck_non_200():
    with _health_server(503, b"ok") as url:
        assert healthcheck_command(["--url", url]) == 1


def test_healthcheck_connection_refused():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]
    assert (
        healthcheck_command(
            ["--url", f"http://127.0.0.1:{unused_port}/healthz", "--timeout", "1"]
        )
        == 1
    )


def test_healthcheck_rejects_non_http_scheme():
    assert healthcheck_command(["--url", "file:///etc/passwd"]) == 1


def test_healthcheck_rejects_non_positive_timeout():
    assert healthcheck_command(["--timeout", "0"]) == 1


def test_healthcheck_cli_subprocess():
    with _health_server(200, b"ok") as url:
        proc = subprocess.run(
            [sys.executable, "-m", "perpustakaan", "healthcheck", "--url", url],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0


def test_hash_password_command_non_tty(monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("library-test-pw\n"))
    assert hash_password_command() == 0
    digest = capsys.readouterr().out.strip()
    assert valid_hash_format(digest)
    assert verify_password("library-test-pw", digest)


def test_hash_password_command_too_short(monkeypatch: pytest.MonkeyPatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("short\n"))
    assert hash_password_command() == 1
    assert "at least" in capsys.readouterr().err
