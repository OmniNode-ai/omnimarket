# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why ``onex update`` cannot read the package index (OMN-26620 AC236).

The real command against real addresses. Failure modes, listed before the code:

  I1  a company certificate or a proxy is told as a bad connection, so the person looks in the
      wrong place. The reasons were known for the files of onex, and not for the first page.
  I2  a page that is not there is told as trouble with the network.
  I3  the address, the exception or a password in it reaches the screen.
  I4  something was changed, or uv was started.
  I5  the file that SSL_CERT_FILE names, which the sentence of I1 asks for, is not there or holds
      no certificate, and Python's own error reaches the screen.
"""

from __future__ import annotations

import json
import shutil
import ssl
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from omnimarket.handlers.cli_failure import say
from tests.nodes.node_onex_update_effect.test_onex_update_command_omn25070 import (
    NEW,
    OLD,
    Machine,
    machine,
)

__all__ = ["machine", "pytestmark"]

pytestmark = pytest.mark.unit

#: Found before a test gives the command a PATH of its own.
_OPENSSL = shutil.which("openssl")


class _Answers(BaseHTTPRequestHandler):
    code = 200

    def do_GET(self) -> None:
        self.send_response(self.code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: the server would write a line for each answer."""


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


def _said(machine: Machine, *args: str) -> str:
    """The sentence the command ends with, on one line."""
    before = machine.settings()
    result = machine.run(*args)
    text = " ".join(result.output.split()).removeprefix("Error: ")
    assert result.exit_code == 1, text
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    for raw in ("Error", "Errno", "httpx", "ssl", "SSL:", "http:", "https:", "hunter2"):
        assert raw not in text, text
    assert machine.log("uv.log") == []
    assert machine.installed() == OLD
    assert machine.settings() == before
    return text


@pytest.mark.parametrize("args", [(), ("--to", "9.9.9"), ("--check",)])
def test_ac236_a_certificate_that_nobody_knows_is_named(
    machine: Machine, server: ThreadingHTTPServer, tmp_path: Path, args: tuple[str, ...]
) -> None:
    """I1, I3."""
    if _OPENSSL is None:
        pytest.skip("no openssl to make a certificate with")
    key, certificate = tmp_path / "key.pem", tmp_path / "certificate.pem"
    subprocess.run(
        [_OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(certificate)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    machine.url = f"https://localhost:{server.server_address[1]}"
    said = _said(machine, *args)
    assert "Your network uses a certificate that Python does not know." in said
    assert "Set SSL_CERT_FILE" in said
    assert f"onex {OLD} still works." in said


@pytest.mark.parametrize("args", [(), ("--to", "9.9.9"), ("--check",)])
@pytest.mark.parametrize("holds", [None, "", "no certificate"])
def test_ac236_a_certificate_file_that_cannot_be_read_is_named(
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    holds: str | None,
    args: tuple[str, ...],
) -> None:
    """I5."""
    named = tmp_path / "company.pem"
    if holds is not None:
        named.write_text(holds)
    monkeypatch.setenv("SSL_CERT_FILE", str(named))
    said = _said(machine, *args)
    assert said.endswith(say("update_page_certificate_file", now=OLD))
    assert "SSL_CERT_FILE" in said


@pytest.mark.parametrize("args", [(), ("--to", "9.9.9")])
@pytest.mark.parametrize(
    "proxy", ["http://me:hunter2@127.0.0.1:9", "http://proxy..corp:8080"]
)
def test_ac236_a_proxy_is_named(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, proxy: str, args: tuple[str, ...]
) -> None:
    """I1, I3: one that does not answer, and one that is written wrong."""
    monkeypatch.setenv("https_proxy", proxy)
    machine.url = "https://index.invalid/pypi"
    assert _said(machine, *args).endswith(say("update_page_proxy", now=OLD))


@pytest.mark.parametrize("args", [(), ("--to", "9.9.9")])
def test_ac236_no_internet_is_said(machine: Machine, args: tuple[str, ...]) -> None:
    """I1."""
    machine.url = "http://127.0.0.1:9/pypi"
    assert _said(machine, *args).endswith(say("update_page_offline", now=OLD))


@pytest.mark.parametrize(
    ("code", "word"),
    [
        (503, "update_page_server"),
        (403, "update_page_refused"),
        (407, "update_page_proxy"),
        (404, "update_latest_unread"),
    ],
)
def test_ac236_what_the_index_answers_decides(
    machine: Machine,
    server: ThreadingHTTPServer,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    word: str,
) -> None:
    """I2."""
    monkeypatch.setattr(_Answers, "code", code)
    machine.url = f"http://127.0.0.1:{server.server_address[1]}"
    assert _said(machine).endswith(say(word, now=OLD))


def test_ac236_a_version_that_is_not_there_is_no_trouble_of_the_network(
    machine: Machine,
) -> None:
    """I2."""
    said = _said(machine, "--to", "9.9.9")
    assert said.endswith(say("update_target_unread", target="9.9.9", now=OLD))


def test_ac236_the_package_of_a_release_that_cannot_be_had_is_told_the_same_way(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I1: its page was read, and the file lies on another server."""
    page = machine.index / "omninode-onex" / NEW / "json"
    read = json.loads(page.read_text())
    read["urls"] = [
        {
            "packagetype": "bdist_wheel",
            "url": "http://127.0.0.1:9/onex.whl",
            "digests": {"sha256": "0" * 64},
            "yanked": False,
        }
    ]
    page.write_text(json.dumps(read))
    assert _said(machine).endswith(say("update_page_offline", now=OLD))
