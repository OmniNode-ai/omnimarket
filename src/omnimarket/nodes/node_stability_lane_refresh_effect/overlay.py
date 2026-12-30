# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The per-host overlay of node_stability_lane_refresh_effect: every host fact of one stability lane, none in code.

Found at ``<root>/node_stability_lane_refresh_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` with synthetic values. Nothing here
has a default: an absent key refuses the load and names it, except ``disk_floor``, whose absence refuses
the refresh. Container names are not an overlay value: the lane's compose project keeps them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.handlers.node_overlay_reader import (
    _document_from_store,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_stability_lane_refresh_effect"
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)")


class ModelStabilityServeOverlay(BaseModel):
    """The bus lane and consumer settings of the serve tick that reads the request topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bus_lane: str = Field(min_length=1)
    workspace_root: str = Field(min_length=1)
    consumer_group: str = Field(min_length=1)
    max_records: int = Field(ge=1)
    read_timeout_s: float = Field(gt=0)
    join_timeout_s: float = Field(gt=0)


class ModelStabilityDiskFloor(BaseModel):
    """The volume whose free space a refresh reads, and the floor below which it refuses to run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The volume whose free space is read, on this host.
    path: str = Field(min_length=1)
    #: The free-space floor in GiB: a refresh refuses to start below it.
    min_free_gib: float = Field(gt=0)


class ModelStabilityHostOverlay(BaseModel):
    """One host's addresses, box id, consumer groups, ports and caps, and where its pin and tools live."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    box_id: str = Field(min_length=1)
    #: The address the lane's /health answers on, from this host's point of view.
    probe_host: str = Field(min_length=1)
    #: The port the main runtime's /health answers on.
    health_port: int = Field(ge=1, le=65535)
    expected_environment: str = Field(min_length=1)
    #: Environment variable name -> published port the lane's compose file reads.
    ports: Mapping[str, int] = Field(default_factory=dict)
    #: Environment variable name -> cap value (memory, cpu) the lane's compose file reads.
    caps: Mapping[str, str] = Field(default_factory=dict)
    #: Environment variable name -> consumer group id or prefix this host's lane uses.
    consumer_groups: Mapping[str, str] = Field(default_factory=dict)
    #: The workspace config root: the clone holding config/lab/lane-overlays for this lane.
    workspace_config_root: str = Field(min_length=1)
    #: The registry root holding the host's clones the refresh tags and stages from.
    registry_root: str = Field(min_length=1)
    #: The lane volume's free-space floor: a refresh refuses to start below it. Absent means the refresh
    #: refuses until the host overlay declares a floor.
    disk_floor: ModelStabilityDiskFloor | None = None
    #: The committed dated pin file.
    pin_file: str = Field(min_length=1)
    #: The refresh script of the omnibase_infra clone, run on this host.
    refresh_script: str = Field(min_length=1)
    #: Where this node records the set the lane last refreshed to.
    state_dir: str = Field(min_length=1)
    #: Recorded with the actor in the deploy log.
    deploy_reason: str = Field(min_length=1)
    refresh_timeout_seconds: int = Field(gt=0)
    health_timeout_seconds: int = Field(gt=0)
    #: The bus lane and consumer settings of the serve tick; absent on overlays that do not run it.
    serve: ModelStabilityServeOverlay | None = None

    @field_validator("ports", "caps", "consumer_groups")
    @classmethod
    def _env_names(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        for name in value:
            if not _ENV_NAME.match(name):
                raise ValueError(f"{name!r} is not an environment variable name")
            if _SECRET_NAME.search(name):
                raise ValueError(
                    f"{name!r} looks like a secret name; secrets come from the secret store, never an overlay"
                )
        return value

    @model_validator(mode="after")
    def _names_unique(self) -> ModelStabilityHostOverlay:
        names = [*self.ports, *self.caps, *self.consumer_groups]
        if len(names) != len(set(names)):
            raise ValueError(
                "an environment variable is declared twice across ports, caps and consumer_groups"
            )
        return self

    def environment(self) -> dict[str, str]:
        """The host-varying environment of the refresh: ports, caps and consumer groups, as strings."""
        env: dict[str, str] = {name: str(port) for name, port in self.ports.items()}
        env.update(self.caps)
        env.update(self.consumer_groups)
        return env

    @property
    def health_url(self) -> str:
        return f"http://{self.probe_host}:{self.health_port}/health"


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelStabilityHostOverlay:
    """The host overlay file, with the store's ``serve.bus_lane`` laid over it (OMN-27327).

    The store holds one setting, not the document: a store with no record, or no ``bus_lane`` in it, leaves the file's
    value. A store that does not answer refuses; it never reads as absent.
    """
    host = load_structured_overlay(NODE_NAME, ModelStabilityHostOverlay, environ)
    if store is None:
        return host
    document = _document_from_store(store, NODE_NAME)
    serve = document.get("serve") if isinstance(document, dict) else None
    bus_lane = serve.get("bus_lane") if isinstance(serve, dict) else None
    if not isinstance(bus_lane, str) or not bus_lane or host.serve is None:
        return host
    return host.model_copy(
        update={"serve": host.serve.model_copy(update={"bus_lane": bus_lane})}
    )


def load_declared_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelStabilityHostOverlay:
    """The overlay as the process's declared settings store holds it over the file."""
    env = os.environ if environ is None else environ
    return load_overlay(env, store=resolve_declared_overlay_store(env))


__all__ = [
    "NODE_NAME",
    "ModelStabilityDiskFloor",
    "ModelStabilityHostOverlay",
    "ModelStabilityServeOverlay",
    "load_declared_overlay",
    "load_overlay",
]
