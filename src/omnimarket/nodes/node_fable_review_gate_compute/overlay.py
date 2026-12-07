# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_fable_review_gate_compute: the ruling's gate settings, none in code.

Found at ``<root>/node_fable_review_gate_compute/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``.
The package ships ``overlay.example.yaml`` with synthetic values. The packaged ``gate: null`` default leaves the
gate unarmed without a deployment overlay. A malformed selected overlay raises an error. The overlay names
the environment variable that holds this machine's host identity.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.node_overlay_reader import (
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.models.model_fable_review_gate import ModelFableReviewGateOverlay

NODE_NAME = "node_fable_review_gate_compute"


class ModelFableReviewGateConfig(BaseModel):
    """The contract's packaged ``config:`` section: the gate settings, or none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: ModelFableReviewGateOverlay | None


def load_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelFableReviewGateOverlay | None:
    """Read the deployment overlay, else the packaged ``config:`` default.

    A selected overlay must validate before the gate can use it. The packaged default leaves
    the gate unarmed when no overlay is selected.
    """
    if find_node_overlay(NODE_NAME, environ) is not None:
        return load_structured_overlay(NODE_NAME, ModelFableReviewGateOverlay, environ)
    return ModelFableReviewGateConfig.model_validate(
        load_packaged_contract_section(NODE_NAME, "config")
    ).gate


def read_origin_host(
    overlay: ModelFableReviewGateOverlay,
    environ: Mapping[str, str] | None = None,
) -> str:
    """The host the review would run on, read from the variable the overlay names.

    An absent or blank variable reads as the empty string: an unreadable origin, which the gate refuses
    with the typed reason.
    """
    env = os.environ if environ is None else environ
    return env.get(overlay.host_name_env, "").strip()
