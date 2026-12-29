# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Archive and retain a final remote lane's host working directories."""

from pathlib import Path

from ..models.model_remote_lane_retention import (
    ModelRemoteLaneRetentionRequest,
    ModelRemoteLaneRetentionResult,
)


class HandlerRemoteLaneRetention:
    def handle(
        self, request: ModelRemoteLaneRetentionRequest
    ) -> ModelRemoteLaneRetentionResult:
        from ..run_retention import (
            _declared_for_launch,
            _kept_words,
            _owner_for_launch,
            retain_run,
        )

        return ModelRemoteLaneRetentionResult(
            **retain_run(
                Path(request.root),
                request.receipt,
                request.ledger,
                keep_days=request.keep_days,
                delete=request.delete,
                declared=_declared_for_launch(),
                owner=_owner_for_launch(request.receipt),
                kept_words=_kept_words(request.receipt, request.ledger),
            )
        )
