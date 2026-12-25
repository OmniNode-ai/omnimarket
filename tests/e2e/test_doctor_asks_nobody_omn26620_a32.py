# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex doctor`` leaves this computer only for somebody who uses the OmniNode cloud
(OMN-26620 AC222).

The real onex runs behind a proxy that notes every address it is asked for.

Failure modes:

D5  without an account onex asks the OmniNode cloud all the same: in its own check, or in
    one that omnibase_infra adds
D6  with a key for the cloud, its gateway is not asked any more
D9  the page sends people to ``onex doctor --verbose``, and the checks are not in there
"""

from __future__ import annotations

import socketserver
import threading
from collections.abc import Callable, Iterator
from urllib.parse import urlsplit

import pytest
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    _Machine,
    _Model,
    machine,
    model,
)

pytestmark = pytest.mark.e2e

__all__ = ["machine", "model", "pytestmark"]


class _Proxy(socketserver.ThreadingTCPServer):
    """A proxy that lets nothing through and notes who was to be reached."""

    daemon_threads = True

    def __init__(self) -> None:
        self.asked: list[str] = []
        asked = self.asked

        class Refuse(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                asked.append(self.rfile.readline().decode("latin-1").split(" ")[1])
                self.wfile.write(b"HTTP/1.1 502 Not let through\r\n\r\n")

        super().__init__(("127.0.0.1", 0), Refuse)
        self.address = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


@pytest.fixture
def proxy(machine: _Machine) -> Iterator[_Proxy]:
    with _Proxy() as made:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            machine._environment[name] = machine._environment[name.lower()] = (
                made.address
            )
        machine._environment["NO_PROXY"] = "127.0.0.1,localhost"
        machine._environment["no_proxy"] = "127.0.0.1,localhost"
        yield made
        made.shutdown()


def test_ac222_doctor_asks_the_cloud_only_for_who_uses_it(
    machine: _Machine, model: Callable[..., _Model], proxy: _Proxy
) -> None:
    """D5, D6, D9. The first task gives this computer the identity that the checks of
    omnibase_infra wait for."""
    machine.add(model())
    assert machine.delegate()[0] == 0
    proxy.asked.clear()
    said = machine.onex("doctor", "--verbose")
    assert proxy.asked == []
    assert "Not asked: you do not use OmniNode Cloud." in said.stdout
    for name in ("Kafka/Redpanda", "PostgreSQL", "Dashboard"):
        assert name in said.stdout

    gateway = load_sign_in_environments()[1]["prod"].gateway
    StoreGatewayCredential(onex_home=machine.home / ".onex").save_api_key(
        tenant_slug="team", api_key="the key of this test", base_url=gateway
    )
    machine.onex("doctor")
    assert urlsplit(gateway).netloc in {name.partition(":")[0] for name in proxy.asked}
