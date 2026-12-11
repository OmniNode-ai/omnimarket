# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What ``onex cloud delegate`` reads for its credential beyond the stored one (OMN-27282).

The API key comes from the one environment variable the node contract names; the refusal
for a machine with neither a stored machine credential nor that key names both ways in.
"""

from __future__ import annotations

import os

import click

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    read_sign_in_settings,
)

__all__ = [
    "MachineCredentialMissing",
    "api_key_from_environment",
    "missing_credential_message",
]


class MachineCredentialMissing(click.ClickException):
    """No machine credential and no API key: the typed refusal, naming both ways in."""

    reason = "no_machine_credential"


def api_key_from_environment() -> str | None:
    """The API key in the variable the sign-in node's contract names, or None."""
    value = os.environ.get(read_sign_in_settings().cloud_delegate_api_key_env_var, "")
    return value.strip() or None


def missing_credential_message(store_detail: object, remediation: str) -> str:
    """The refusal: the store's own detail, then both ways to sign in."""
    variable = read_sign_in_settings().cloud_delegate_api_key_env_var
    return (
        f"{store_detail} No machine credential and no API key: either run "
        f"'onex auth login' (or: {remediation}), or set ${variable} to an onxk_ API key."
    )
