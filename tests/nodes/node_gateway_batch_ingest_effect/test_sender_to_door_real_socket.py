# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One recorded event goes over a real TLS socket from the forward node's core entry to the real door (OMN-26425 AC3).

The seam tests in ``test_sender_door_seam`` hand the sender an in-process ASGI transport. The lab run that proved the first
slice sent over a real network, so this test does the same on loopback: the door application served by uvicorn on TLS, the
forward node's ``CoreRuntimeBusForwarder`` (the entry core's runtime-local hook calls) resolving the door's route and token
from references, and the door's own record naming the id that omnibase_core ``compute_event_id`` computes for the recorded
bytes. The two falsifiers are held beside it: with the door stopped the receipt confirms nothing, and a record altered after
the fact reaches the door under a different id.
"""

from __future__ import annotations

import base64
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from omnibase_core.models.contracts.model_ingest_contract import compute_event_id

from omnimarket.nodes.node_runtime_bus_forward_effect.adapter_core_forwarder import (
    CoreRuntimeBusForwarder,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    PREFIX,
    TOPIC_A,
    FakePublisher,
    make_app,
    make_overlay,
    mint,
)
from tests.unit.nodes.node_runtime_bus_forward_effect.https_test_door import (
    _tls_contexts,
    overlay,
)

pytestmark = pytest.mark.unit

RECORDED = b'{"correlation_id":"0e3225ea-6955-4ae4-8e66-1fe66e73c166","verdict":"ok"}'
HEADERS = {
    "message_id": "recorded-1",
    "source": "local.runtime-local",
    "event_type": TOPIC_A,
}


def _event(value: bytes) -> SimpleNamespace:
    return SimpleNamespace(
        topic=TOPIC_A,
        key_b64=None,
        value_b64=base64.b64encode(value).decode("ascii"),
        headers=HEADERS,
    )


def _expected_id(value: bytes) -> str:
    return compute_event_id(
        TOPIC_A, None, value, {name: text.encode() for name, text in HEADERS.items()}
    )


def _forward(value: bytes, url: str) -> dict[str, object]:
    # The sender resolves its route and token from references; the CA it trusts is the host's SSL_CERT_FILE.
    environ = {
        "gateway.ingest.url": url,
        "gateway.ingest.token": mint(),
    }
    sender = CoreRuntimeBusForwarder(
        overlay=overlay(
            max_record_headers=16,
            max_header_value_chars=128,
            max_authorization_bytes=4096,
            max_event_bytes=2048,
        ),
        environ=environ,
    )
    return sender.forward([_event(value)])


@contextmanager
def _door(tmp_path: Path, fake: FakePublisher) -> Iterator[tuple[str, Path]]:
    _tls_contexts(tmp_path)  # writes tmp_path/loopback.pem: certificate and key
    bundle = tmp_path / "loopback.pem"
    app, _ = make_app(
        make_overlay(max_record_headers=16, max_header_value_chars=128), fake
    )
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            ssl_certfile=str(bundle),
            ssl_keyfile=str(bundle),
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
    thread.start()
    while not server.started:
        thread.join(0.01)
    try:
        yield f"https://127.0.0.1:{listener.getsockname()[1]}{PREFIX}", bundle
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()


def test_the_door_record_names_the_id_core_computes_for_the_recorded_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePublisher()
    with _door(tmp_path, fake) as (url, bundle):
        monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
        receipt = _forward(RECORDED, url)
    assert receipt == {"forwarded": 1, "failed": 0, "detail": None}
    assert [record.event_id for record in fake.calls] == [_expected_id(RECORDED)]
    assert fake.calls[0].value == RECORDED


def test_a_record_altered_after_recording_reaches_the_door_under_a_different_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    altered = RECORDED.replace(b'"ok"', b'"no"')
    fake = FakePublisher()
    with _door(tmp_path, fake) as (url, bundle):
        monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
        _forward(altered, url)
    assert [record.event_id for record in fake.calls] == [_expected_id(altered)]
    assert _expected_id(altered) != _expected_id(RECORDED)


def test_with_the_door_stopped_nothing_is_confirmed_and_no_id_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePublisher()
    with _door(tmp_path, fake) as (url, bundle):
        pass
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))
    receipt = _forward(RECORDED, url)
    assert receipt["forwarded"] == 0
    assert receipt["failed"] == 1
    assert "ConnectError" in str(receipt["detail"])
    assert fake.calls == []
