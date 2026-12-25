# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the lab hook forwarder (OMN-27000 phase 2), read from the settings store.

The forwarder (node_hook_cloud_forward_effect) runs on a lab host. It reads the hook events a developer
machine's hook journal drained to the lab broker, keeps the ones whose ``host`` is named here on its own disk
spool, and posts them, each value unchanged, to the cloud dev batch ingest door with the lab sender's token.
It forwards only while the developer machine's ``hook_cloud_capture.route`` is ``via-lab``; that route is the
one toggle, and this document holds where the forwarder reads and where it posts.

``grace_seconds`` covers the switch itself. The machine and the forwarder each read the route on their own
tick, so for a moment one has switched and the other has not. The forwarder keeps every matching event of the
last ``grace_seconds`` on disk even while the route is ``direct``, posts them when the route turns ``via-lab``,
and keeps posting events emitted up to ``grace_seconds`` after it last read ``via-lab``. Around a switch an
event may reach the cloud twice, once under each tenant; none is lost while the two ticks are closer than the grace.

``concurrent_posts`` is how many batches are posted at once: the door publishes a batch's records one after
another, so one batch at a time cannot keep up with a machine's events (OMN-28013). Unset, one is posted at a
time. ``max_record_bytes`` is the largest door body a record bigger than ``max_batch_bytes`` is sent alone in;
unset, such a record is parked. ``send_budget_seconds`` is how long a tick keeps sending; unset, the
``--budget-seconds`` the tick was started with.

Every value is a store setting; nothing is packaged as a fallback. The document holds the NAMES of the
environment variables that hold the broker login, and a reference to the door token, never a secret.
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    TOKEN_REF_HELP,
    TOKEN_REF_PATTERN,
)

HOOK_CLOUD_FORWARD_OVERLAY_ID = "hook_cloud_forward"

_ENV_NAME = r"^[A-Z][A-Z0-9_]*$"
_TOPIC = r"^[a-z0-9][a-z0-9.-]{0,158}$"


class ModelHookCloudForwardOverlay(BaseModel):
    """Where the lab forwarder reads the machine's hook events and where it posts them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    # The lab broker side.
    source_bootstrap: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:,-]+$")
    source_topic: str | None = Field(default=None, pattern=_TOPIC)
    source_sasl_mechanism: Literal["SCRAM-SHA-256", "SCRAM-SHA-512", "PLAIN"] | None = (
        None
    )
    source_sasl_username_env: str | None = Field(default=None, pattern=_ENV_NAME)
    source_sasl_password_env: str | None = Field(default=None, pattern=_ENV_NAME)
    source_hosts: tuple[str, ...] = ()
    max_intake_records: int | None = Field(default=None, ge=1, le=100_000)
    grace_seconds: float | None = Field(default=None, ge=0, le=3_600)
    # The cloud door side.
    endpoint: str | None = Field(default=None, pattern=r"^https://[^\s/]+/\S*$")
    token_ref: str | None = None
    topic: str | None = Field(default=None, pattern=_TOPIC)
    batch_size: int | None = Field(default=None, ge=1, le=100)
    max_batch_bytes: int | None = Field(default=None, ge=4_096, le=262_144)
    max_record_bytes: int | None = Field(default=None, ge=4_096, le=1_048_576)
    concurrent_posts: int | None = Field(default=None, ge=1, le=8)
    send_budget_seconds: float | None = Field(default=None, gt=0, le=3_600)
    request_timeout_seconds: float | None = Field(default=None, gt=0, le=120)
    backoff_initial_seconds: float | None = Field(default=None, gt=0, le=60)
    backoff_max_seconds: float | None = Field(default=None, gt=0, le=3_600)

    @model_validator(mode="after")
    def _token_is_a_reference(self) -> Self:
        if (
            self.token_ref is not None
            and TOKEN_REF_PATTERN.fullmatch(self.token_ref) is None
        ):
            raise ValueError(TOKEN_REF_HELP)
        return self

    def missing(self) -> tuple[str, ...]:
        """The settings the forwarder cannot run without, by name; empty when it can run."""
        required = (
            "source_bootstrap",
            "source_topic",
            "endpoint",
            "token_ref",
            "topic",
            "batch_size",
            "max_batch_bytes",
            "max_intake_records",
            "request_timeout_seconds",
            "backoff_initial_seconds",
            "backoff_max_seconds",
            "grace_seconds",
        )
        names = [name for name in required if getattr(self, name) is None]
        if not self.source_hosts:
            names.append("source_hosts")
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


__all__ = ["HOOK_CLOUD_FORWARD_OVERLAY_ID", "ModelHookCloudForwardOverlay"]
