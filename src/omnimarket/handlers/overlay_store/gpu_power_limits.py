# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one reader of each lab host's GPU power limits, used by the unit installer and the power cap node (OMN-28167)."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.models.model_gpu_power_limits import ModelGpuPowerLimitsOverlay

PowerLimitsReader = Callable[[], ModelGpuPowerLimitsOverlay]
#: The settings store's record of each host's GPU power limits, and their only home.
POWER_LIMITS_OVERLAY_ID = "gpu_power_limits"


def read_power_limits() -> ModelGpuPowerLimitsOverlay:
    """The GPU power limits, from the settings store only.

    The store is the one this process declares, else the store's snapshot topic, as ``onex settings get`` reads it.
    """
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
        live_store_document,
    )

    store = declared_store_from_inputs(POWER_LIMITS_OVERLAY_ID)
    return load_store_setting(
        POWER_LIMITS_OVERLAY_ID,
        ModelGpuPowerLimitsOverlay,
        explicit=live_store_document(POWER_LIMITS_OVERLAY_ID)
        if store is None
        else None,
        store=store,
    )
