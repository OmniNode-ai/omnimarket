# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of the lane-side branch deploy entry (OMN-24027): where it reads the dev runtime row and how long it waits.

Read from the settings store the process declares, as the record ``node_branch_deploy_request_entry`` (no overlay file,
root or clone is opened). The package ships ``entry_overlay.example.yaml`` with synthetic values. Nothing here has a
default: an absent key refuses the load, and a store with no record refuses it.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting

ENTRY_NODE_NAME = "node_branch_deploy_request_entry"


class ModelDevRuntimeRowSettings(BaseModel):
    """The one JSON document that holds the dev runtime row and its served build record, and the keys to read from it.

    Each ``*_path`` is the keys from the document's root to a string. The entry reads every field of the request that
    names the runtime or the build to go back to from here, so none is typed by the caller.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    host_path: tuple[str, ...] = Field(min_length=1)
    unit_path: tuple[str, ...] = Field(min_length=1)
    runtime_lane_path: tuple[str, ...] = Field(min_length=1)
    #: The exact commit the served build was made from: the rollback head.
    sha_path: tuple[str, ...] = Field(min_length=1)
    #: The image the served build runs: the rollback image.
    image_path: tuple[str, ...] = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)


class ModelBranchDeployRequestEntryOverlay(BaseModel):
    """``actor_env`` is the NAME of the variable that holds the lane's principal; ``wait_seconds`` bounds the wait for the
    terminal event."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runtime_row: ModelDevRuntimeRowSettings
    actor_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    wait_seconds: int = Field(gt=0)


def load_entry_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelBranchDeployRequestEntryOverlay:
    return load_store_setting(
        ENTRY_NODE_NAME,
        ModelBranchDeployRequestEntryOverlay,
        environ,
        store=store,
    )
