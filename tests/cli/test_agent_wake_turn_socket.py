# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The turn socket starts when its address is not there yet at boot (OMN-28238).

A socket unit starts before the network is configured. Without ``FreeBind=yes`` a socket on a fixed address fails with
"Cannot assign requested address" and stays failed. Ordering it after ``network-online.target`` is not the way: that
cycles with ``sockets.target`` and systemd drops the socket's start job (OMN-28167).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes import node_agent_message_client_effect

TEMPLATE = (
    Path(node_agent_message_client_effect.__file__).parent
    / "agent_wake_units"
    / "onex-agent-turn.socket"
)


def _directives(section: str) -> list[str]:
    current = ""
    found: list[str] = []
    for raw in TEMPLATE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            current = line.strip("[]")
        elif line and not line.startswith("#") and current == section:
            found.append(line)
    return found


@pytest.mark.unit
def test_the_turn_socket_binds_before_its_address_exists() -> None:
    assert "FreeBind=yes" in _directives("Socket")


@pytest.mark.unit
def test_the_turn_socket_is_not_ordered_after_the_network() -> None:
    assert not [line for line in _directives("Unit") if "network-online" in line]
