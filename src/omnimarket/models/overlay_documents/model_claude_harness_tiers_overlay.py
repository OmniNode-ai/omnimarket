# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the Claude harness tier settings through (OMN-26219).

One row per Claude harness tier (the tier's backend id): the credentials the tier runs on, in the order it tries
them, and the effort it runs at. A credential is the subscription login, the API key held in the secret store
under the name the delegation_adapters agent entry declares in ``secret_env``, or (OMN-27099) ``pool``: every Claude
Code login the secret store holds in its pool folder, each read by reference at run time and tried in turn. No key,
key name or login label lives here.
No tier has a default: a tier with no row is refused by the harness, by the name of the row.
A row may also declare who is signed in (OMN-28300): ``runtime_signed_in: false`` says the deployed runtime holds no
sign-in for the tier, and ``signed_in_hosts`` names the hosts (short host names) that do. Neither is set in code.
A Grok Build backend (OMN-28950) keeps its row here too, with ``credential_order: [subscription]`` (its signed-in plan;
an API key is never used) and its ``max_concurrent_jobs``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ClaudeCredential = Literal["subscription", "api_key", "pool"]


class ModelClaudeHarnessTier(BaseModel):
    """What one Claude tier runs on: the credential order and, optionally, its ``--effort``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credential_order: list[ClaudeCredential] = Field(min_length=1)
    effort: str | None = Field(default=None, min_length=1)
    runtime_signed_in: bool | None = None
    signed_in_hosts: list[str] = Field(default_factory=list)
    # OMN-28950: how many runs of this backend one host holds at once; required by a grok-build backend.
    max_concurrent_jobs: int | None = Field(default=None, ge=1)


class ModelClaudeHarnessTiersOverlay(BaseModel):
    """The ``claude_harness_tiers`` overlay: tier settings by backend id."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    tiers: dict[str, ModelClaudeHarnessTier] = Field(default_factory=dict)
