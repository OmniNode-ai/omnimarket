# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule for the addresses the cloud may send a customer's work to (OMN-28737).

A customer may name a server of their own. A cloud that asks any address it is given
can be made to ask its own network, so only a public one counts. The save, the routing
terminus and the request itself all ask this handler; none holds a copy of the rule.
"""

from __future__ import annotations

import re
import socket
import unicodedata
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
)
from typing import Final
from urllib.parse import urlsplit

from omnimarket.protocols.protocol_public_address import AddressNotPublicError

#: Names that exist in an own network or a cluster only.
_INNER_NAMES: Final = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".svc",
    ".home.arpa",
)
#: A name whose last part is a number is read as an IPv4 address, in decimal, octal or hex.
_NUMBER: Final = re.compile(r"[0-9]+|0x[0-9a-f]*")
#: An IPv4 address as a network that speaks only IPv6 writes it (NAT64, RFC 6052).
_NAT64: Final = IPv6Network("64:ff9b::/96")
#: What Python calls global, but no server of a customer has.
_SPECIAL: Final = (
    IPv4Network("192.88.99.0/24"),  # the old relays of 6to4
    IPv4Network("168.63.129.16/32"),  # a service inside each Azure network
    IPv6Network("2001:20::/28"),  # names of machines, not places (ORCHIDv2)
)


class HandlerPublicAddress:
    """Says whether an address is public, as it is written or as its name is found."""

    def handle(self, host: str) -> tuple[str, ...]:
        """The addresses ``host`` has now, all of them public."""
        if self.is_non_public_host(host):
            raise AddressNotPublicError
        answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        found = tuple(dict.fromkeys(str(answer[4][0]) for answer in answers))
        if not found or not all(self._is_public(ip_address(one)) for one in found):
            raise AddressNotPublicError
        return found

    def is_non_public_host(self, host: str) -> bool:
        """Whether ``host``, as written, is no public address or name."""
        # The letters and dots a client turns into plain ones before it connects.
        plain = unicodedata.normalize("NFKC", host).replace("\u3002", ".").lower()
        plain = plain.removesuffix(".")
        try:
            return not self._is_public(ip_address(plain))
        except ValueError:
            labels = plain.split(".")
        return (
            len(labels) == 1
            or not all(labels)
            or _NUMBER.fullmatch(labels[-1]) is not None
            or plain.endswith(_INNER_NAMES)
        )

    def is_non_public_url(self, url: str) -> bool:
        """The same for the host of ``url``; no host is not public."""
        return self.is_non_public_host(self._host(url))

    def points_to_public(self, url: str) -> bool:
        """Whether the host of ``url`` is public and found now."""
        try:
            return bool(self.handle(self._host(url)))
        except (OSError, ValueError):  # not found, no name at all, or not public
            return False

    def _is_public(self, address: IPv4Address | IPv6Address) -> bool:
        if isinstance(address, IPv6Address):
            inside = address.ipv4_mapped
            if inside is None and address in _NAT64:
                inside = IPv4Address(int(address) & 0xFFFFFFFF)
            if inside is not None:
                return self._is_public(inside)
            if address.is_site_local:
                return False
        if any(address in block for block in _SPECIAL):
            return False
        # ``is_global`` alone lets multicast and the reserved IPv6 blocks through;
        # ``is_private`` alone leaves out the shared block a tailnet uses (RFC 6598).
        return address.is_global and not (address.is_multicast or address.is_reserved)

    def _host(self, url: str) -> str:
        try:
            return urlsplit(url).hostname or ""
        except ValueError:
            return ""


__all__ = ["HandlerPublicAddress"]
