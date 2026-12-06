# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write one worker brief file under the directory the request names (OMN-26823).

The text is checked against the digest the brief node returned before anything is written, the file
is written beside its final name and moved into place, and the answer carries the digest read back
from the written file, so the launch unit that reads the file is told only of a file that exists.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from omnimarket.models.lane_work_worker_brief.model_worker_brief_write import (
    ModelWorkerBriefWriteRequest,
    ModelWorkerBriefWriteResult,
)


class HandlerLaneWorkWorkerBriefWrite:
    """``handle(request) -> result``: one brief file written, then read back."""

    def handle(
        self, request: ModelWorkerBriefWriteRequest
    ) -> ModelWorkerBriefWriteResult:
        data = request.brief_text.encode("utf-8")
        if hashlib.sha256(data).hexdigest() != request.brief_sha256:
            msg = f"brief text does not match its digest {request.brief_sha256}; nothing written"
            raise ValueError(msg)
        target = Path(request.directory) / request.brief_file_name
        target.parent.mkdir(parents=True, exist_ok=True)
        sibling = target.with_name(target.name + ".tmp")
        sibling.write_bytes(data)
        os.replace(sibling, target)
        written = target.read_bytes()
        return ModelWorkerBriefWriteResult(
            workflow_id=request.workflow_id,
            brief_path=str(target),
            brief_sha256=hashlib.sha256(written).hexdigest(),
            bytes_written=len(written),
        )


__all__: list[str] = ["HandlerLaneWorkWorkerBriefWrite"]
