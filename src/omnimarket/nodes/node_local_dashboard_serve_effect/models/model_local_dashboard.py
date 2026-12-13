# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local dashboard's bind, request and result (OMN-19976, plan T2.3)."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    model_validator,
)

from omnimarket.handlers.network_bindings import network_host, network_port

# The standalone projection API (``projection/api_server.py``) and OmniDash's
# Express bridge own this port; the local dashboard never takes it.
_STANDALONE_API_PORT = network_port("projection_api.port")
_DEFAULT_HOST = network_host("loopback.ipv4")
_LOOPBACK_NAMES = frozenset({network_host("loopback.name")})


class DashboardBindError(ValueError):
    """``dashboard.bind`` names a value the local dashboard must not bind.

    ``str(error)`` is one plain onex sentence (OMN-26620 amendment 25, AC168); ``word`` names it
    in tui_design.yaml and ``values`` fills it in. The value the person typed, and the parser's
    own words, are in ``detail``, for ~/.onex/logs/onex.log and never for the screen.
    """

    def __init__(self, word: str, *, detail: str = "", **values: object) -> None:
        from omnimarket.handlers.cli_failure import say

        super().__init__(say(word, **values))
        self.word = word
        self.detail = detail
        self.values = values


DASHBOARD_TOKEN_FILE_ENV = "ONEX_DASHBOARD_TOKEN_FILE"


def mint_dashboard_token() -> SecretStr:
    """A fresh random token for one start of the dashboard (OMN-19916, decision D2)."""
    return SecretStr(secrets.token_urlsafe(32))


def mint_or_load_dashboard_token() -> SecretStr:
    """Take the token the setup lifecycle named for this start, else mint one.

    The setup lifecycle names a one-start token file in the environment; it is
    read once and deleted, so a file left behind by a killed process is never
    reused and a direct ``onex dashboard`` always mints its own.
    """
    named = os.environ.get(DASHBOARD_TOKEN_FILE_ENV)
    if named:
        token_path = Path(named)
        try:
            token_text = token_path.read_text(encoding="utf-8").strip()
        except OSError:
            token_text = ""
        with contextlib.suppress(OSError):
            token_path.unlink()
        if token_text:
            return SecretStr(token_text)
    return mint_dashboard_token()


def is_loopback_host(host: str) -> bool:
    """True when ``host`` (a name or an address, no port) is a loopback interface."""
    if host.lower() in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ModelLocalDashboardServeRequest(BaseModel):
    """Serve this install's exposures on ``host:port`` for ``tenant_id``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1, description="A loopback interface.")
    port: int = Field(ge=1, le=65535, description="Never the standalone API's port.")
    tenant_id: str | None = Field(
        default=None, description="The identity `onex local init` minted, if any."
    )
    access_token: SecretStr = Field(
        default_factory=mint_or_load_dashboard_token,
        description=(
            "Minted per start; every request must carry it (OMN-19916). Handed to "
            "the developer once, in the start URL, and never written to a page."
        ),
    )
    token_minted_at: AwareDatetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description=(
            "When this start's token was minted (OMN-19988, OMN-21015 AC10). The "
            "local environment report carries it; the token itself never leaves "
            "this process except in the start URL."
        ),
    )

    @model_validator(mode="after")
    def _loopback_and_not_the_standalone_port(self) -> ModelLocalDashboardServeRequest:
        resolve_dashboard_bind({"dashboard": {"bind": f"{self.host}:{self.port}"}})
        return self


class ModelLocalDashboardServeResult(BaseModel):
    """What the serving process served before it stopped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str
    exposure_count: int = Field(ge=0)
    tenant_id: str | None = None


def resolve_dashboard_bind(overlay: Mapping[str, object] | None) -> tuple[str, int]:
    """``(host, port)`` from the overlay's ``dashboard.bind``, or loopback and a free port.

    Raises :class:`DashboardBindError` for a malformed value, a non-loopback
    host, or the standalone API's port.
    """
    section = overlay.get("dashboard") if overlay else None
    bind = section.get("bind") if isinstance(section, Mapping) else None
    if bind is None:
        return _DEFAULT_HOST, 0
    if not isinstance(bind, str) or ":" not in bind:
        raise DashboardBindError(
            "dashboard_bind_format",
            detail=f"dashboard.bind must be host:port, got {bind!r}",
        )
    host, _, port_text = bind.rpartition(":")
    host = host.strip("[]")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise DashboardBindError(
            "dashboard_bind_port",
            detail=f"dashboard.bind port is not a number: {bind!r}",
        ) from exc
    if not 0 <= port <= 65535:
        raise DashboardBindError(
            "dashboard_bind_port",
            detail=f"dashboard.bind port is out of range: {bind!r}",
        )
    if port == _STANDALONE_API_PORT:
        raise DashboardBindError(
            "dashboard_bind_reserved",
            detail=(
                f"dashboard.bind may not use port {_STANDALONE_API_PORT}: the standalone "
                "projection API and the OmniDash bridge own it"
            ),
            port=_STANDALONE_API_PORT,
        )
    if host not in _LOOPBACK_NAMES:
        try:
            ipaddress.ip_address(host)
        except ValueError as exc:
            raise DashboardBindError(
                "dashboard_bind_host",
                detail=f"dashboard.bind host is not an address: {bind!r}",
            ) from exc
        if not is_loopback_host(host):
            raise DashboardBindError(
                "dashboard_bind_host",
                detail=f"dashboard.bind must name a loopback interface, got {host!r}",
            )
    return host, port


__all__ = [
    "DASHBOARD_TOKEN_FILE_ENV",
    "DashboardBindError",
    "ModelLocalDashboardServeRequest",
    "ModelLocalDashboardServeResult",
    "is_loopback_host",
    "mint_dashboard_token",
    "mint_or_load_dashboard_token",
    "resolve_dashboard_bind",
]
