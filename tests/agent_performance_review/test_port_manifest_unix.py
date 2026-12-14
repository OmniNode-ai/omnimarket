# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise retained identity intent over the replacement Unix control channel.

The old HTTP identity/proxy/redirect tests are represented by real AF_UNIX
peers; redirects and proxy environment variables cannot select another peer.
"""

import json
import os
import socket
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_host import control
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    LocalFormHost,
    _probe,
    identity_key,
    initialize,
    load_settings,
    stop,
)
from tests.agent_performance_review.fixtures import macos_only


@contextmanager
def peer(monkeypatch, kind, settings, key, redirect_port=1):
    with tempfile.TemporaryDirectory(prefix="apr-ipc-", dir="/tmp") as raw:
        directory = Path(raw).resolve()
        directory.chmod(0o700)
        path = directory / "control.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(8)
        server.settimeout(0.1)
        monkeypatch.setattr(control, "control_socket_path", lambda _settings: path)
        stopped = threading.Event()
        requests = []

        def run():
            while not stopped.is_set():
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                with connection:
                    connection.settimeout(0.5)
                    try:
                        with connection.makefile("rb") as stream:
                            raw_request = stream.readline(1024)
                        if not raw_request:
                            continue
                        request = json.loads(raw_request)
                        requests.append(request)
                        nonce = request["nonce"]
                        startup = "a" * 48
                        reply = {
                            "pid": os.getpid(),
                            "version": 2,
                            "guard": "denied",
                            "startup_nonce": startup,
                            "proof": control._proof(
                                key, nonce, os.getpid(), settings.form.port, startup
                            ),
                        }
                        if kind == "missing":
                            reply.pop("proof")
                        if kind == "forged":
                            reply["proof"] = "0" * 64
                        if kind == "nonascii":
                            reply["proof"] = "é"
                        response = (
                            b"{" + b"x" * 5000
                            if kind == "oversized"
                            else f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{redirect_port}/\r\n\r\n".encode()
                            if kind == "redirect"
                            else json.dumps(reply).encode() + b"\n"
                        )
                        connection.sendall(response)
                    except (OSError, ValueError, KeyError):
                        continue

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            yield requests
        finally:
            stopped.set()
            worker.join(timeout=2)
            server.close()


@pytest.fixture
def local(tmp_path):
    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    return path, settings, identity_key(settings)


@pytest.mark.parametrize(
    "kind", ["missing", "forged", "nonascii", "oversized", "redirect"]
)
def test_real_unix_untrusted_peer_never_yields_link(local, monkeypatch, kind):
    path, settings, key = local
    with peer(monkeypatch, kind, settings, key) as requests:
        with pytest.raises(AgentPerformanceReviewError):
            LocalFormHost(settings, path).handle(
                ModelAgentPerformanceReviewFormRequest(operation="start")
            )
        assert requests
        assert all(key.hex() not in json.dumps(request) for request in requests)


def test_unix_probe_uses_fresh_nonce_and_ignores_proxies(local, monkeypatch):
    path, settings, key = local
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as proxy:
        proxy.bind(("127.0.0.1", 0))
        proxy.listen()
        proxy.settimeout(0.2)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.getsockname()[1]}")
        monkeypatch.setenv("NO_PROXY", "")
        with peer(monkeypatch, "valid", settings, key) as requests:
            host = LocalFormHost(settings, path)
            request = ModelAgentPerformanceReviewFormRequest(operation="start")
            assert host.handle(request).status == "running"
            assert host.handle(request).status == "running"
            assert len(requests) == 2
            assert requests[0]["nonce"] != requests[1]["nonce"]
            assert all(key.hex() not in json.dumps(request) for request in requests)
            with pytest.raises(TimeoutError):
                proxy.accept()


def test_unix_stop_does_not_signal_untrusted_pid(local, monkeypatch):
    _path, settings, key = local
    signals = []
    monkeypatch.setattr(os, "kill", lambda *args: signals.append(args))
    with peer(monkeypatch, "forged", settings, key) as requests:
        assert stop(settings) is False
        assert requests[0]["operation"] == "stop"
        assert signals == []


def test_unix_redirect_response_never_contacts_tcp_target(local, monkeypatch):
    path, settings, key = local
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as target:
        target.bind(("127.0.0.1", 0))
        target.listen()
        target.settimeout(0.2)
        with peer(monkeypatch, "redirect", settings, key, target.getsockname()[1]):
            with pytest.raises(AgentPerformanceReviewError):
                LocalFormHost(settings, path).handle(
                    ModelAgentPerformanceReviewFormRequest(operation="start")
                )
            with pytest.raises(TimeoutError):
                target.accept()


@macos_only
def test_occupied_persisted_port_never_rebinds(local):
    path, settings, _key = local
    original = path.read_bytes()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stranger:
        stranger.bind((settings.form.bind_host, settings.form.port))
        stranger.listen()
        with pytest.raises(AgentPerformanceReviewError):
            LocalFormHost(settings, path).handle(
                ModelAgentPerformanceReviewFormRequest(operation="start")
            )
    assert path.read_bytes() == original
    assert load_settings(path).form.port == settings.form.port


@macos_only
def test_direct_serve_and_start_share_persisted_port(local):
    import subprocess
    import time

    path, settings, _key = local
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
            "--settings",
            str(path),
            "serve",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and proc.poll() is None:
            if _probe(settings):
                break
            time.sleep(0.05)
        assert proc.poll() is None, proc.stderr.read() if proc.stderr else b""
        assert _probe(settings)
        result = LocalFormHost(settings, path).handle(
            ModelAgentPerformanceReviewFormRequest(operation="start")
        )
        assert result.address is not None
        assert result.address.base_url.endswith(f":{settings.form.port}")
        assert stop(settings)
        assert proc.wait(timeout=5) == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
