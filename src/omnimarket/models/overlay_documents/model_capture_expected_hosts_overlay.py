# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model of the ``capture_expected_hosts`` record of the settings store (OMN-28247).

The capture silence watch reads it on every tick. The list lives only in the store: an empty list, an empty name and a
name that stands twice, canonical or alias, are refused. Names are matched by exact text, including case.
"""

from __future__ import annotations

from collections import Counter

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    model_validator,
)

from omnimarket.models.overlay_documents.model_capture_expected_host import (
    ModelExpectedHost,
)


class ModelCaptureExpectedHostsOverlay(BaseModel):
    """The ``capture_expected_hosts`` record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[ModelExpectedHost, ...] = Field(..., min_length=1)
    # Whether a listed host unseen inside the window is looked up at any age. Off unless stored true: the look is slow
    # while the event table has no index on the host.
    look_beyond_window: StrictBool = False

    @model_validator(mode="after")
    def _every_name_stands_once(self) -> ModelCaptureExpectedHostsOverlay:
        names = [name for host in self.hosts for name in (host.name, *host.aliases)]
        if not all(names):
            raise ValueError("a host name must not be empty")
        repeated = sorted(name for name, count in Counter(names).items() if count > 1)
        if repeated:
            raise ValueError(f"a name stands more than once: {repeated}")
        return self
