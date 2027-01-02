# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_host_table_copies_drift_compute: every deployment setting of the read, none in code.

Found at ``<root>/node_host_table_copies_drift_compute/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` with synthetic values.
Nothing here has a default: an absent key refuses the load and names it, and a missing overlay
refuses the run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.overlay_store import ModelOverlayStoreReadOverlay
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelLedgerAppendRoute

NODE_NAME = "node_host_table_copies_drift_compute"
#: The settings overlay compared: its store record against the snapshot the running host holds.
COMPARED_OVERLAY_ID = "lab_hosts"


class ModelDriftPublish(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    #: How long a published reading stays fresh: the daily cadence plus its run bound.
    publish_max_age_seconds: int = Field(ge=1)
    #: The most differences a row names; the counts always carry the full numbers.
    max_named: int = Field(ge=1)
    #: The most characters of one value a row shows.
    value_chars: int = Field(ge=1)


#: Keys of the retired file-copy comparison (OMN-27592). An overlay that still declares them loads; nothing reads them,
#: so no copy file a deployment once named is opened.
_RETIRED_KEYS = frozenset(
    {"copies", "table", "absent_token", "host_row_field", "intentional_differences"}
)


class ModelHostTableCopiesDriftOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_append: ModelLedgerAppendRoute
    publish: ModelDriftPublish
    injected_fault: str = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_keys(cls, data: object) -> object:
        if isinstance(data, Mapping):
            return {k: v for k, v in data.items() if k not in _RETIRED_KEYS}
        return data

    def overlay_hash(self) -> str:
        """Hash of what the reading depends on: the compared overlay and the publish rule."""
        text = json.dumps(
            {
                "compared_overlay": COMPARED_OVERLAY_ID,
                "publish": self.publish.model_dump(mode="json"),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def load_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelHostTableCopiesDriftOverlay:
    return load_structured_overlay(NODE_NAME, ModelHostTableCopiesDriftOverlay, environ)


def load_store_read_overlay(
    environ: Mapping[str, str],
) -> ModelOverlayStoreReadOverlay:
    """The host store reader's overlay, the bootstrap pointer to the store: read from the file only."""
    return load_structured_overlay(
        "node_overlay_store_read_effect",
        ModelOverlayStoreReadOverlay,
        environ,
        store=None,
    )
