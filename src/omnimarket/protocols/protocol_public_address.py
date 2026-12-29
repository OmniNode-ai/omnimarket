# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule for the addresses the cloud may send a customer's work to (OMN-28737)."""

from __future__ import annotations

from typing import Final, Protocol, runtime_checkable

ADDRESS_NOT_PUBLIC_MESSAGE: Final = (
    "The cloud cannot reach this address. "
    "Use a public address, or use this server from onex."
)
#: The outcome of a refused save; the web page has its own words for it.
ADDRESS_NOT_PUBLIC_OUTCOME: Final = "BYOK_ENDPOINT_NOT_PUBLIC"


class AddressNotPublicError(ValueError):
    """The address is not one the cloud may ask. The text names no address."""

    def __init__(self) -> None:
        super().__init__(ADDRESS_NOT_PUBLIC_MESSAGE)


@runtime_checkable
class ProtocolPublicAddress(Protocol):
    """Judges a host as it is written, or looks its name up as well."""

    def handle(self, host: str) -> tuple[str, ...]:
        """The addresses ``host`` has now, all of them public.

        The caller must connect to one of these: the name can point somewhere else a
        moment later.

        Raises:
            AddressNotPublicError: the host, or any one of its addresses, is not public.
            OSError: the name was not found.
        """
        ...

    def is_non_public_host(self, host: str) -> bool:
        """Whether ``host``, as written, is no public address or name. Looks nothing up."""
        ...

    def is_non_public_url(self, url: str) -> bool:
        """The same for the host of ``url``; no host is not public."""
        ...

    def points_to_public(self, url: str) -> bool:
        """Whether the host of ``url`` is public and found now. Waits for the lookup."""
        ...


__all__ = [
    "ADDRESS_NOT_PUBLIC_MESSAGE",
    "ADDRESS_NOT_PUBLIC_OUTCOME",
    "AddressNotPublicError",
    "ProtocolPublicAddress",
]
