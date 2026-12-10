# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings of the ticket hand-edit alarm effect, read at evaluation time.

Defaults are the contract's ``settings_defaults``. An overlay document, when one is served at
``<root>/node_ticket_hand_edit_alarm_effect/overlay.yaml`` under ``ONEX_SKILL_OVERLAY_ROOTS``, is
read in their place; with none served the contract defaults load. Nothing reads the overlay while
the runtime wires the node.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.models import (
    ModelTicketHandEditSettings,
)

OVERLAY_ID = NODE_NAME = "node_ticket_hand_edit_alarm_effect"
_CONTRACT = Path(__file__).with_name("contract.yaml")


def load_settings(
    environ: Mapping[str, str] | None = None,
) -> ModelTicketHandEditSettings:
    """The overlay document when one is served, else the contract defaults; a broken document raises ``NodeOverlayError``."""
    try:
        return load_structured_overlay(NODE_NAME, ModelTicketHandEditSettings, environ)
    except NodeOverlayNotFoundError:
        return load_structured_overlay(
            NODE_NAME,
            ModelTicketHandEditSettings,
            environ,
            explicit=contract_defaults(),
        )


def contract_defaults() -> dict[str, object]:
    """The ``settings_defaults`` block of this node's packaged contract."""
    raw = yaml.safe_load((_CONTRACT).read_text(encoding="utf-8"))
    return dict(raw["settings_defaults"])


__all__ = ["NODE_NAME", "OVERLAY_ID", "contract_defaults", "load_settings"]
