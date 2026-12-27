# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the stored setting that lets the lander write goal bindings (OMN-28612).

The contract names the setting (``landing_goal_binding``) and holds no value.
Unset, unreadable, invalid and false all read as off.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_pr_landing_goal_binding_overlay import (
    ModelPrLandingGoalBindingOverlay,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_log = logging.getLogger(__name__)

GOAL_BINDING_OVERLAY_ID = "node_pr_landing_orchestrator_goal_binding"


class StoredGoalBindingSwitch:
    """Asks the settings store at each dispatch, so switching off stops new bindings."""

    def __init__(
        self,
        *,
        store: ProtocolOverlayStore | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._store = store
        self._environ = environ

    def writes_goal_binding(self) -> bool:
        try:
            setting = load_store_setting(
                GOAL_BINDING_OVERLAY_ID,
                ModelPrLandingGoalBindingOverlay,
                self._environ,
                store=self._store,
            )
        except NodeOverlayError as exc:
            _log.info("pr-landing goal binding not written: %s", exc)
            return False
        return setting.write_goal_binding


__all__: list[str] = ["GOAL_BINDING_OVERLAY_ID", "StoredGoalBindingSwitch"]
