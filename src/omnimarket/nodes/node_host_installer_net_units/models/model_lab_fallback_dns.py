# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab hosts that take the fallback DNS drop-in, as the settings store holds them (OMN-19998)."""

from __future__ import annotations

import ipaddress
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ModelLabFallbackDnsHost(BaseModel):
    """One host and the resolvers its ``resolved-dropin`` unit lists after the link's own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    servers: Annotated[tuple[str, ...], Field(min_length=1)]

    @field_validator("servers")
    @classmethod
    def _servers_are_ipv4(cls, servers: tuple[str, ...]) -> tuple[str, ...]:
        for server in servers:
            try:
                ipaddress.IPv4Address(server)
            except ipaddress.AddressValueError:
                raise ValueError("a fallback resolver is an IPv4 address") from None
        if len(servers) != len(set(servers)):
            raise ValueError("a fallback resolver is named once per host")
        return servers


class ModelLabFallbackDnsOverlay(BaseModel):
    """The hosts that declare the fallback DNS drop-in. A host not listed here takes none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lab_fallback_dns_hosts: Annotated[
        tuple[ModelLabFallbackDnsHost, ...], Field(min_length=1)
    ]

    @model_validator(mode="after")
    def _hosts_named_once(self) -> Self:
        names = [h.name for h in self.lab_fallback_dns_hosts]
        if len(names) != len(set(names)):
            raise ValueError("a host is declared once")
        return self


__all__ = ["ModelLabFallbackDnsHost", "ModelLabFallbackDnsOverlay"]
