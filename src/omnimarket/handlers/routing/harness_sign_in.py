# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where a harness pin runs, by the sign-in declarations of the settings store (OMN-28300).

The ``claude_harness_tiers`` row of a backend may declare ``runtime_signed_in: false`` and the
``signed_in_hosts`` that do hold a sign-in. No row and no declaration change nothing.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Sequence
from typing import Literal

from omnimarket.enums.enum_harness_login_reason import EnumHarnessLoginReason
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_claude_harness_tiers_overlay import (
    ModelClaudeHarnessTiersOverlay,
)

_log = logging.getLogger(__name__)

_SETTINGS_DOCUMENT = "claude_harness_tiers"

HarnessHost = Literal["here", "runtime", "refuse"]


def load_harness_declarations() -> ModelClaudeHarnessTiersOverlay:
    """The store's tier rows, or none when the store has no readable record of them."""
    try:
        return load_store_setting(
            _SETTINGS_DOCUMENT,
            ModelClaudeHarnessTiersOverlay,
            default=ModelClaudeHarnessTiersOverlay(),
        )
    except NodeOverlayError as exc:
        _log.warning("harness sign-in declarations not read: %s", exc)
        return ModelClaudeHarnessTiersOverlay()


def this_host_short_name() -> str:
    """The local host name without any domain suffix, as ``signed_in_hosts`` spells it."""
    return socket.gethostname().split(".", 1)[0]


def choose_harness_host(
    *,
    this_host: str,
    signed_in_hosts: Sequence[str],
    runtime_signed_in: bool | None,
) -> HarnessHost:
    """``here`` on a declared signed-in host, never ``runtime`` when it is declared signed out."""
    if this_host in signed_in_hosts:
        return "here"
    if runtime_signed_in is False:
        return "refuse"
    return "runtime"


def missing_sign_in_detail(
    backend_id: str,
    reasons: Sequence[EnumHarnessLoginReason],
    signed_in_hosts: Sequence[str] = (),
) -> str:
    """The typed refusal: the backend, each missing sign-in and the hosts that declare one."""
    detail = f"backend {backend_id} has no sign-in here: {', '.join(r.value for r in reasons)}"
    if signed_in_hosts:
        detail += f"; signed-in hosts: {', '.join(signed_in_hosts)}"
    return detail


__all__: list[str] = [
    "HarnessHost",
    "choose_harness_host",
    "load_harness_declarations",
    "missing_sign_in_detail",
    "this_host_short_name",
]
