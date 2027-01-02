# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the hook cloud capture (OMN-27000), read from the settings store.

``route`` is the one toggle the operator sets (``onex settings set hook_cloud_capture route '"direct"'``):

* ``off``: nothing is spooled for the cloud and nothing is sent; what the spool holds stays on disk.
* ``direct``: every Claude Code hook event on this machine is kept in the cloud spool and the sender
  drains it to ``endpoint`` (the cloud dev batch ingest door) with the token ``token_ref`` names.
* ``via-lab``: the spool stops taking new events; the hook journal's lab drainer carries them to the lab
  broker and the lab forwarder (node_hook_cloud_forward_effect) posts them to the door under the lab
  sender's tenant. What the spool took while ``direct`` is still drained here, so a switch strands nothing.

Every other value is a store setting as well: the door's address, the token reference, the topic, the
batch bounds and the retry backoff. The document holds a reference to the token, never the token.

One record is read by every machine, so a sender takes its route and token reference from ``machines``
under its own host name and from nowhere else (OMN-28969, handler_hook_cloud_machine). The top-level ``route`` and ``token_ref`` are read by the lab forwarder only, for a
forwarded host that has no entry.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

HOOK_CLOUD_CAPTURE_OVERLAY_ID = "hook_cloud_capture"

# aws-sm:<profile>:<secret id>#<json field>, env:<VARIABLE>, or file:<path under the home>#<VARIABLE>
# (a KEY=VALUE file the owner alone can read, for a lab host with no AWS login).
TOKEN_REF_PATTERN = re.compile(
    r"^(?:aws-sm:[A-Za-z0-9_.-]+:[A-Za-z0-9/_+=.@-]+#[A-Za-z0-9_.-]+"
    r"|env:[A-Z][A-Z0-9_]*"
    r"|file:[A-Za-z0-9_.][A-Za-z0-9/_.-]*#[A-Z][A-Z0-9_]*)$"
)
TOKEN_REF_HELP = (
    "token_ref is aws-sm:<profile>:<secret id>#<field>, env:<VARIABLE> "
    "or file:<path under the home>#<VARIABLE>"
)


class EnumHookCloudRoute(StrEnum):
    """Where this machine's hook events go."""

    OFF = "off"
    DIRECT = "direct"
    VIA_LAB = "via-lab"


class ModelHookCloudMachine(BaseModel):
    """One machine's route and the reference to its own door token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: EnumHookCloudRoute
    token_ref: str | None = None

    @model_validator(mode="after")
    def _direct_names_its_token(self) -> Self:
        if (
            self.token_ref is not None
            and TOKEN_REF_PATTERN.fullmatch(self.token_ref) is None
        ):
            raise ValueError(TOKEN_REF_HELP)
        if self.route is EnumHookCloudRoute.DIRECT and self.token_ref is None:
            raise ValueError("route direct needs token_ref")
        return self


class ModelHookCloudCaptureOverlay(BaseModel):
    """The hook cloud capture settings document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    route: EnumHookCloudRoute = EnumHookCloudRoute.OFF
    endpoint: str | None = Field(default=None, pattern=r"^https://[^\s/]+/\S*$")
    token_ref: str | None = None
    topic: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9.-]{0,158}$")
    batch_size: int = Field(default=50, ge=1, le=100)
    max_batch_bytes: int = Field(default=240_000, ge=4_096, le=262_144)
    request_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    backoff_initial_seconds: float = Field(default=2.0, gt=0, le=60)
    backoff_max_seconds: float = Field(default=300.0, gt=0, le=3_600)
    idle_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    settings_refresh_seconds: float = Field(default=120.0, ge=10, le=3_600)
    #: Keyed by the host name the hook journal stamps on each event (no domain suffix).
    machines: dict[str, ModelHookCloudMachine] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _a_direct_machine_names_the_door(self) -> Self:
        direct = any(
            entry.route is EnumHookCloudRoute.DIRECT for entry in self.machines.values()
        )
        missing = [
            name for name in ("endpoint", "topic") if getattr(self, name) is None
        ]
        if direct and missing:
            raise ValueError(f"a machine on route direct needs {', '.join(missing)}")
        return self

    @model_validator(mode="after")
    def _direct_names_its_door(self) -> Self:
        if (
            self.token_ref is not None
            and TOKEN_REF_PATTERN.fullmatch(self.token_ref) is None
        ):
            raise ValueError(TOKEN_REF_HELP)
        if self.route is EnumHookCloudRoute.DIRECT:
            missing = [
                name
                for name in ("endpoint", "token_ref", "topic")
                if getattr(self, name) is None
            ]
            if missing:
                raise ValueError(f"route direct needs {', '.join(missing)}")
        return self


__all__ = [
    "HOOK_CLOUD_CAPTURE_OVERLAY_ID",
    "TOKEN_REF_HELP",
    "TOKEN_REF_PATTERN",
    "EnumHookCloudRoute",
    "ModelHookCloudCaptureOverlay",
    "ModelHookCloudMachine",
]
