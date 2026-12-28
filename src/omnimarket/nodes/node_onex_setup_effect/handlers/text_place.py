# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the text of a task went: a server on this computer, one in the own network, or one
outside (OMN-26620 AC218).

It is said to people who must know it, so nothing is claimed that is not known: a server
that only may have got the text counts as one that did.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterable, Mapping
from ipaddress import (
    IPv4Address,
    IPv6Address,
    ip_address,
    ip_network,
)
from typing import Final, Literal

__all__ = ["Place", "place_of", "places_of", "servers_asked"]

Place = Literal["here", "network", "outside"]

#: From the nearest to the farthest.
_PLACES: Final[tuple[Place, ...]] = ("here", "network", "outside")
#: How long all names together are looked up, in seconds: a finished answer waits for it.
_PATIENCE: Final = 1.0
#: Names that exist in an own network only.
_OWN_NAMES: Final = (".local", ".lan", ".internal", ".home.arpa", ".ts.net")
#: Some programs that send all traffic elsewhere, such as a VPN, answer every name with an
#: address from here: it says nothing about the server.
_STAND_IN: Final = ip_network("198.18.0.0/15")


def servers_asked(attempts: Iterable[Mapping[str, object]]) -> tuple[str, ...]:
    """The host of each server that may have got the text, in the order they were asked."""
    # Read here, for the onex TUI starts without the models of a delegation.
    from omnimarket.models.delegation.delegation_attempt_lineage import (
        may_have_got_the_text,
    )

    hosts = (
        str(attempt.get("host") or "").lower()
        for attempt in attempts
        if may_have_got_the_text(attempt)
    )
    return tuple(dict.fromkeys(host for host in hosts if host))


def place_of(host: str) -> Place:
    """Where the server ``host`` stands, a name or an address."""
    return places_of([host])[host]


def places_of(hosts: Iterable[str]) -> dict[str, Place]:
    """Where each of ``hosts`` stands. They are looked up side by side, and one that is not
    found in time is judged by its name."""
    found: dict[str, Place] = {}

    def look(host: str) -> None:
        places = [_place(address) for address in _addresses(host)]
        if places:  # with several addresses it is not known which one was used
            found[host] = max(places, key=_PLACES.index)

    wanted = tuple(dict.fromkeys(hosts))
    looking = [
        threading.Thread(target=look, args=(host,), daemon=True) for host in wanted
    ]
    for one in looking:
        one.start()
    over = time.monotonic() + _PATIENCE
    for one in looking:
        one.join(max(over - time.monotonic(), 0))
    return {host: found.get(host) or _by_its_name(host) for host in wanted}


def _addresses(host: str) -> list[IPv4Address | IPv6Address]:
    """What ``host`` is looked up as; an address is itself."""
    try:
        return [ip_address(host)]
    except ValueError:
        pass
    try:
        answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        addresses = [ip_address(answer[4][0]) for answer in answers]
    except (OSError, ValueError):  # not found, or no name that can be asked for
        return []
    return [one for one in addresses if one.version != 4 or one not in _STAND_IN]


def _place(address: IPv4Address | IPv6Address) -> Place:
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_unspecified or _is_own(address):
        return "here"
    # Private, shared (a tailnet's), and those of a single cable: none leaves the network.
    return "outside" if address.is_global else "network"


def _is_own(address: IPv4Address | IPv6Address) -> bool:
    """Whether this computer has ``address``: only such a one can be listened on."""
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
    except OSError:
        return False
    return True


def _by_its_name(host: str) -> Place:
    return "network" if "." not in host or host.endswith(_OWN_NAMES) else "outside"
