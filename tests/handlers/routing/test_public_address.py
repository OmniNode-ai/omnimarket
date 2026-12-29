# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which hosts the cloud may be sent to, by what is written alone (OMN-28737).

Failures: a class of address that Python calls neither private nor reserved gets
through (the block of RFC 6598, multicast, site-local, an IPv4 address inside IPv6), a number
form is taken for a name, or a normal public host is refused.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network

import pytest

from omnimarket.handlers.routing.customer_key_terminus import is_non_public_host

pytestmark = pytest.mark.unit

#: The block a tailnet uses, RFC 6598.
SHARED = IPv4Network(((100 << 24) + (64 << 16), 10))
INSIDE = str(IPv4Address((10 << 24) + 5))


@pytest.mark.parametrize(
    "host",
    [
        str(SHARED[0]),
        str(SHARED[-1]),
        "224.0.0.1",
        "255.255.255.255",
        "198.18.0.1",
        "192.88.99.1",
        "168.63.129.16",
        "2001:20::1",
        "fec0::1",
        "ff02::1",
        f"::ffff:{INSIDE}",
        f"::ffff:{SHARED[1]}",
        f"::{INSIDE}",
        "64:ff9b::a00:5",
        "64:ff9b:1::808:808",
        "2002:a00:5::1",
        "fe80::1%eth0",
        "0x7f.1",
        "0300.0250.1.24",
        "10.0.5",
        "127。0。0。1",
        "printer.home。local",
        "127.0.0.\uff11",
        "127.0.0.1.",
        "localhost.",
        "runtime.default.svc",
        "nas.home.arpa",
        "a..b",
        "",
    ],
)
def test_not_public(host: str) -> None:
    assert is_non_public_host(host)


@pytest.mark.parametrize(
    "host",
    [
        "100.63.255.255",
        "100.128.0.0",
        "8.8.8.8",
        "172.32.0.1",
        "192.88.98.255",
        "168.63.129.17",
        "2001:30::1",
        "2606:4700:4700::1111",
        "::ffff:8.8.8.8",
        "64:ff9b::808:808",
        "api.example.com",
        "api.example.com.",
        f"{INSIDE}.example.com",
        "localhost.example.com",
        "3com.example",
        "bücher.example",
    ],
)
def test_public_as_written(host: str) -> None:
    assert not is_non_public_host(host)
