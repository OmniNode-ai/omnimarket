# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What ``onex cloud delegate`` reads for its credential beyond the stored one (OMN-27282).

The API key comes from the one environment variable the node contract names; the refusal
for a machine with neither a stored machine credential nor that key names both ways in.
"""

from __future__ import annotations

import os

import click
from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    read_sign_in_settings,
)

__all__ = [
    "MachineCredentialMissing",
    "api_key_from_environment",
    "explicit_credential",
    "refusal",
    "refuse_own_models_only",
]


class MachineCredentialMissing(click.ClickException):
    """No machine credential and no API key: the typed refusal, naming both ways in."""

    reason = "no_machine_credential"


def api_key_from_environment() -> str | None:
    """The API key in the variable the sign-in node's contract names, or None."""
    value = os.environ.get(read_sign_in_settings().cloud_delegate_api_key_env_var, "")
    return value.strip() or None


def explicit_credential(
    file_key: str | None, base_url: str | None
) -> tuple[str, SecretStr] | None:
    """The key from ``--api-key-file`` or the contract's variable with its base URL, or None.

    A key with no base URL is a half-configured client, so it refuses.
    """
    key = file_key if file_key is not None else api_key_from_environment()
    if key is None:
        return None
    if base_url is None:
        raise click.ClickException(
            "an API key was given but no base URL. Pass --base-url (or set "
            "$ONEX_API_BASE_URL) — there is no default gateway origin."
        )
    return base_url, SecretStr(key)


def refuse_own_models_only() -> None:
    """End the command while the person's rule keeps every task on models they run
    (OMN-26620 AC220): nothing goes to OmniNode Cloud then, whoever asks."""
    from omnimarket.handlers.model_scope_record import only_own_models

    if only_own_models():
        raise click.ClickException(
            "Only your own models may get a task now, so nothing was sent to OmniNode "
            "Cloud. To allow cloud models again, run: onex models only --clear"
        )


def refusal(store_detail: object, remediation: str) -> MachineCredentialMissing:
    """The refusal: the store's own detail, then both ways to sign in."""
    variable = read_sign_in_settings().cloud_delegate_api_key_env_var
    return MachineCredentialMissing(
        f"{store_detail} No machine credential and no API key: either run "
        f"'onex auth login' (or: {remediation}), or set ${variable} to an onxk_ API key."
    )
