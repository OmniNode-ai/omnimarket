# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelSignInSettings -- the sign-in node's contract settings, as the contract declares them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["ModelSignInSettings"]


class ModelSignInSettings(BaseModel):
    """The ``config.sign_in`` block of node_onex_sign_in_effect/contract.yaml.

    There is no default here on purpose: the default lives in the contract, and a
    contract that omits a field is refused rather than filled in from code.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    require_cloud_sign_in_for_local_commands: bool
    account_optional_for_local_use: bool
    require_browser_login: bool
    cloud_delegate_api_key_env_var: str = Field(min_length=1)
    long_lived_token_scope: str = Field(min_length=1)
    offer_long_lived_token_at_setup: bool
