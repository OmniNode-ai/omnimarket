# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_delegation_events_defect_scan_effect: where the rows are read and where the row is appended, none in code.

Found at ``<root>/node_delegation_events_defect_scan_effect/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``. The
day, the grace, the row words and the bounds are the compute node's overlay (``node_delegation_events_defect_scan_compute``), loaded
beside this one. Nothing here has a default: an absent key refuses the load and names it.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.models.model_delegation_events_defect_scan import ModelDefectScanOverlay
from omnimarket.nodes.node_delegation_completion_rate_effect.overlay import (
    ModelDelegationEventsSource,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelLedgerAppendRoute

NODE_NAME = "node_delegation_events_defect_scan_effect"
COMPUTE_NODE_NAME = "node_delegation_events_defect_scan_compute"


class ModelDefectEventsSource(ModelDelegationEventsSource):
    """The completion-rate source plus ``ssh_host``: the dev lane host the settings store declares (OMN-27072).

    A scheduled unit carries only the variables set where it was installed, so the host named by ``ssh_host_env`` read unset
    on the unit. ``ssh_host`` rides in the overlay document the settings store holds; ``ssh_host_env`` stays the bootstrap
    route for a host with no store.
    """

    ssh_host: str | None = Field(default=None, min_length=1)
    #: When set, the rows are read through the projection reader (the newest this many rows) and ssh is not used.
    projection_row_limit: int | None = Field(default=None, ge=1)


class ModelDefectScanPublish(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    actor: str = Field(min_length=1)


class ModelDefectScanEffectOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    events_source: ModelDefectEventsSource
    ledger_append: ModelLedgerAppendRoute
    publish: ModelDefectScanPublish

    def carried_environment_names(self) -> tuple[str, ...]:
        """The variables a scheduled unit must carry for this overlay to resolve: the ssh host and the ledger route."""
        return (
            self.events_source.ssh_host_env,
            self.ledger_append.command_env,
            self.ledger_append.host_env,
        )


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
) -> ModelDefectScanEffectOverlay:
    return load_structured_overlay(
        NODE_NAME, ModelDefectScanEffectOverlay, environ, store=store
    )


def load_declared_overlay(
    environ: Mapping[str, str],
) -> ModelDefectScanEffectOverlay:
    """The overlay as the process's declared settings store holds it, else the file."""
    return load_overlay(environ, store=resolve_declared_overlay_store(environ))


def load_scan_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelDefectScanOverlay:
    """The compute node's overlay: the day, the grace, the row words and the floor owner's bounds."""
    return load_structured_overlay(COMPUTE_NODE_NAME, ModelDefectScanOverlay, environ)


__all__ = [
    "COMPUTE_NODE_NAME",
    "NODE_NAME",
    "ModelDefectEventsSource",
    "ModelDefectScanEffectOverlay",
    "ModelDefectScanPublish",
    "load_declared_overlay",
    "load_overlay",
    "load_scan_overlay",
]
