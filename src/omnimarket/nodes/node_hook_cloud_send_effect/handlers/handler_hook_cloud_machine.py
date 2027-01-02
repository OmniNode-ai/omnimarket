# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings one machine's sender runs under (OMN-28969).

The settings record is shared by every machine, so the route and the token reference are taken from its
``machines`` entry for this host name and from nowhere else. A machine the record does not name gets settings
that name no door and no token, keeps the accepting marker so the hook journal goes on keeping new events on
disk, and raises an alarm.
"""

from __future__ import annotations

import logging

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHookCloudMachineRequest,
    ModelHookCloudMachineSettings,
)
from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelHookCloudSendOutcome,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    ModelHookCloudCaptureOverlay,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)

logger = logging.getLogger(__name__)


class HandlerHookCloudMachine:
    """Picks the named machine's own route and token reference out of the shared record."""

    def handle(
        self, request: ModelHookCloudMachineRequest
    ) -> ModelHookCloudMachineSettings:
        record = request.settings
        own = record.machines.get(request.machine)
        if own is not None:
            return ModelHookCloudMachineSettings(
                settings=ModelHookCloudCaptureOverlay.model_validate(
                    {
                        **record.model_dump(exclude={"machines"}),
                        "route": own.route,
                        "token_ref": own.token_ref,
                    }
                )
            )
        spool = CloudSpool(request.spool_dir)
        # The marker's presence, not its text, is what the hook journal tests.
        spool.set_accepting(EnumHookCloudSendState.UNKNOWN_MACHINE.value)
        kept = spool.depth()
        detail = (
            f"hook_cloud_capture machines names no entry for {request.machine}: "
            "nothing is sent and every event is kept on disk"
        )
        logger.error("ALARM %s (%d kept)", detail, kept)
        return ModelHookCloudMachineSettings(
            settings=ModelHookCloudCaptureOverlay(),
            refused=ModelHookCloudSendOutcome(
                state=EnumHookCloudSendState.UNKNOWN_MACHINE, kept=kept, detail=detail
            ),
        )


__all__ = ["HandlerHookCloudMachine"]
