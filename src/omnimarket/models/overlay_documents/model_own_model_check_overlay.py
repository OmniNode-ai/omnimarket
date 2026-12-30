# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the own-model check, read from the settings store (OMN-28111).

The own-model check sends one delegation with a customer's key and passes only when the receipt names the customer's own
machine and the model that machine serves. ``machine_id`` is the name the machine attached with (its ``edge_instance_id``) and
``model`` the id it serves, as its model server lists it. Neither holds a secret. Every key is optional in the document so the
first set creates the record; the check refuses to run while either is absent and names the setting.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

OWN_MODEL_CHECK_OVERLAY_ID = "own_model_check"


class ModelOwnModelCheckOverlay(BaseModel):
    """The own-model check's expected machine and model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    machine_id: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", max_length=255
    )
    model: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$", max_length=200
    )


__all__ = ["OWN_MODEL_CHECK_OVERLAY_ID", "ModelOwnModelCheckOverlay"]
