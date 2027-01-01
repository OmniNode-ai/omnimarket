# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rewrite the sender's status file after a drain cycle (OMN-27000, moved here from the tick by OMN-28969)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHookCloudStatusRequest,
    ModelHookCloudStatusWritten,
)
from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
)


class HandlerHookCloudStatus:
    """Writes ``.status.json`` into the spool, whole or not at all."""

    def handle(
        self, request: ModelHookCloudStatusRequest
    ) -> ModelHookCloudStatusWritten:
        spool = CloudSpool(request.spool_dir)
        settings, outcome = request.settings, request.outcome
        unknown = outcome.state is EnumHookCloudSendState.UNKNOWN_MACHINE
        spool.directory.mkdir(parents=True, exist_ok=True)
        status = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "pid": os.getpid(),
            "machine": request.machine,
            "route": outcome.state.value if unknown else settings.route.value,
            "settings_source": request.settings_source,
            "endpoint": settings.endpoint,
            "topic": settings.topic,
            "depth": spool.depth(),
            "outcome": outcome.model_dump(mode="json", exclude={"sent_keys"}),
        }
        target = spool.directory / request.filename
        tmp = spool.directory / f"{request.filename}.tmp"
        tmp.write_text(json.dumps(status, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(target)
        return ModelHookCloudStatusWritten(path=target)


__all__ = ["HandlerHookCloudStatus"]
