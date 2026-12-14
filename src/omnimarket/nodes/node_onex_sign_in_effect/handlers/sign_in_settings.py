# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the sign-in node's settings from its own contract (OMN-27282).

The launcher and ``onex cloud delegate`` take their two settings from
``contract.yaml`` (``config.sign_in``), never from a literal in code or an ad hoc
environment variable: whether local commands need a cloud sign-in, and the name of
the one environment variable that carries an API key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import yaml

from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_settings import (
    ModelSignInSettings,
)

__all__ = [
    "CONTRACT_PATH",
    "OVERLAY_ID",
    "account_optional_for_local_use",
    "browser_login_required",
    "read_sign_in_settings",
]

OVERLAY_ID: Final = "node_onex_sign_in_effect"
CONTRACT_PATH: Final[Path] = Path(__file__).resolve().parents[1] / "contract.yaml"


def read_sign_in_settings() -> ModelSignInSettings:
    """The settings the contract declares; raises when the block is missing or malformed."""
    document = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return ModelSignInSettings.model_validate(document["config"]["sign_in"])


def account_optional_for_local_use() -> bool:
    """Whether a beta user may use onex locally with no OmniNode account (OMN-27470).

    The settings store's value (overlay ``node_onex_sign_in_effect``) wins; a store with no record, or a
    process that declares no store, leaves the contract's default. Files are never read (the customer path).
    Any trouble reading means no: the account stays asked for, as before.
    """
    from omnimarket.handlers.node_overlay_reader import load_structured_overlay
    from omnimarket.models.overlay_documents.model_onex_sign_in_overlay import (
        ModelOnexSignInOverlay,
    )

    try:
        default = read_sign_in_settings().account_optional_for_local_use
        return load_structured_overlay(
            OVERLAY_ID,
            ModelOnexSignInOverlay,
            files=False,
            default=ModelOnexSignInOverlay(account_optional_for_local_use=default),
        ).account_optional_for_local_use
    except Exception:  # fail closed: the account stays asked for
        return False


def browser_login_required() -> bool:
    """Whether signing in needs a browser (OMN-26044); the contract's ``require_browser_login``.

    False (the contract's default): an API key is a complete sign-in and nothing opens a browser. A contract
    that cannot be read fails closed to true, the browser path as it was, never a silent skip of the sign-in.
    """
    try:
        return read_sign_in_settings().require_browser_login
    except Exception:  # fail closed: the sign-in stays as it was
        return True
