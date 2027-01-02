# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read how the cloud part of a change of models ended (OMN-28737)."""

from __future__ import annotations

from pydantic import ValidationError

from omnimarket.models.cloud_provider_sync.enum_cloud_sync import EnumCloudSyncStatus
from omnimarket.models.cloud_provider_sync.model_cloud_part import ModelCloudPart

__all__ = ["HandlerSetupCloudEnd"]


class HandlerSetupCloudEnd:
    """The command writes its cloud part as one line of data. All else that it writes, such
    as a log line, a library's warning or a traceback, is not about the cloud."""

    def handle(self, said: str, before: ModelCloudPart | None = None) -> ModelCloudPart:
        """The last cloud part in ``said``; an empty one when there is none. ``before`` is
        how an earlier change of the same save ended: of two, the last one says what the
        cloud has now. When it says nothing, the earlier "now the same" holds only if that
        is known."""
        part = ModelCloudPart()
        for line in said.splitlines():
            try:
                read = ModelCloudPart.model_validate_json(line)
            except ValidationError:
                continue
            if "kind" in read.model_fields_set:
                part = read
        same = EnumCloudSyncStatus.DONE
        if before is None or part.lines:
            return part
        return part if before.status is same and part.status is not same else before
