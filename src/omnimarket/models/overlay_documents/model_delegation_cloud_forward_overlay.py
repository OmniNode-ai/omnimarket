# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the delegation cloud forwarder (OMN-27910), read from the settings store.

The forwarder (node_delegation_cloud_forward_effect) runs beside a runtime. It reads the runtime's delegation
terminal topics on the runtime's own broker, keeps the records of the one tenant named here, and posts each to
the cloud batch ingest door, value unchanged, under the same canonical topic. The door binds the tenant from the
token alone and writes ``tenant-<slug>.<topic>``, so ``tenant_id`` here is the runtime's tenant whose runs this
sender carries, and the token the ``token_ref`` names is that tenant's: a run of any other tenant on the same
broker is never sent under this token.

It is the hook forwarder's shape (model_hook_cloud_forward_overlay) with the route toggle removed: a delegation
terminal has one sender, so there is no switch to straddle. Every value is a store setting; nothing is packaged as
a fallback. The document holds the NAMES of the environment variables that hold the broker login, and a reference
to the door token, never a secret.
"""

from __future__ import annotations

import re
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    TOKEN_REF_HELP,
    TOKEN_REF_PATTERN,
)

DELEGATION_CLOUD_FORWARD_OVERLAY_ID = "delegation_cloud_forward"

_ENV_NAME = r"^[A-Z][A-Z0-9_]*$"
_TOPIC = re.compile(r"^[a-z0-9][a-z0-9.-]{0,158}$")


class ModelDelegationCloudForwardOverlay(BaseModel):
    """Where the forwarder reads the runtime's delegation terminals, whose runs it carries, and where it posts them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    # The runtime's broker side.
    source_bootstrap: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:,-]+$")
    source_topics: tuple[str, ...] = ()
    source_sasl_mechanism: Literal["SCRAM-SHA-256", "SCRAM-SHA-512", "PLAIN"] | None = (
        None
    )
    source_sasl_username_env: str | None = Field(default=None, pattern=_ENV_NAME)
    source_sasl_password_env: str | None = Field(default=None, pattern=_ENV_NAME)
    # The runtime's tenant: only its runs are carried, and only under its own door token.
    tenant_id: UUID | None = None
    max_intake_records: int = Field(default=5_000, ge=1, le=100_000)
    # Where a topic with no saved offsets starts: this far back from the first tick.
    start_lookback_seconds: float = Field(default=86_400.0, ge=0, le=30 * 86_400)
    # The cloud door side.
    endpoint: str | None = Field(default=None, pattern=r"^https://[^\s/]+/\S*$")
    token_ref: str | None = None
    batch_size: int = Field(default=50, ge=1, le=100)
    max_batch_bytes: int = Field(default=240_000, ge=4_096, le=262_144)
    request_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    backoff_initial_seconds: float = Field(default=2.0, gt=0, le=60)
    backoff_max_seconds: float = Field(default=300.0, gt=0, le=3_600)

    @model_validator(mode="after")
    def _token_is_a_reference(self) -> Self:
        if (
            self.token_ref is not None
            and TOKEN_REF_PATTERN.fullmatch(self.token_ref) is None
        ):
            raise ValueError(TOKEN_REF_HELP)
        return self

    @model_validator(mode="after")
    def _topics_are_canonical(self) -> Self:
        for topic in self.source_topics:
            if _TOPIC.fullmatch(topic) is None:
                raise ValueError(f"source topic {topic!r} is not a canonical topic")
            if topic.startswith("tenant-"):
                raise ValueError(
                    "a source topic is canonical; the door adds the tenant prefix itself"
                )
        if len(set(self.source_topics)) != len(self.source_topics):
            raise ValueError("source_topics repeat a topic")
        return self

    def missing(self) -> tuple[str, ...]:
        """The settings the forwarder cannot run without, by name; empty when it can run."""
        required = ("source_bootstrap", "tenant_id", "endpoint", "token_ref")
        names = [name for name in required if getattr(self, name) is None]
        if not self.source_topics:
            names.append("source_topics")
        # The two login names come as a pair; the store sets one key at a time, so the pair is checked here.
        if (self.source_sasl_username_env is None) != (
            self.source_sasl_password_env is None
        ):
            names.append(
                "source_sasl_password_env"
                if self.source_sasl_password_env is None
                else "source_sasl_username_env"
            )
        return tuple(names)


__all__ = ["DELEGATION_CLOUD_FORWARD_OVERLAY_ID", "ModelDelegationCloudForwardOverlay"]
