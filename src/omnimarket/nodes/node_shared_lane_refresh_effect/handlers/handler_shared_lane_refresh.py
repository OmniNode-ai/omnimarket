# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabLaneRefresh: re-apply the shared lab lane for an announced dev build (OMN-17541).

The images come from the announcement and nowhere else. The apply goes through the lane's own
apply script on the shared tier; this handler never resets the database and never edits a live
object. A lane already running the announced runtime and api images is left alone.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_shared_lane_refresh_effect.models.model_lab_lane_refresh import (
    EnumLabLaneRefreshOutcome,
    ModelLabLaneRefreshRequest,
    ModelLabLaneRefreshResult,
)
from omnimarket.nodes.node_shared_lane_refresh_effect.protocols import (
    ProtocolLabLaneReader,
    ProtocolLabLaneRunner,
)

_TIER = "shared"
_SECRET_STORE_ENVIRONMENT = "dev"


class HandlerLabLaneRefresh:
    def __init__(
        self,
        *,
        runner: ProtocolLabLaneRunner,
        reader: ProtocolLabLaneReader,
        apply_script: Path,
        secret_store_env_file: Path,
    ) -> None:
        self._runner = runner
        self._reader = reader
        self._apply_script = apply_script
        self._secret_store_env_file = secret_store_env_file

    def handle(self, request: ModelLabLaneRefreshRequest) -> ModelLabLaneRefreshResult:
        ann = request.announcement
        running = {d.image for d in self._reader.read_deployments()}
        if {ann.runtime_image_ref, ann.api_image_ref} <= running:
            return ModelLabLaneRefreshResult(
                outcome=EnumLabLaneRefreshOutcome.ALREADY_CURRENT,
                source_sha=ann.source_sha,
            )
        argv = [
            str(self._apply_script),
            "--tier",
            _TIER,
            "--runtime-image",
            ann.runtime_image_ref,
            "--api-image",
            ann.api_image_ref,
            "--infra-migrate-image",
            ann.infra_migrate_image_ref,
            "--cloud-migrate-image",
            ann.cloud_migrate_image_ref,
            "--lab-secret-store-env",
            str(self._secret_store_env_file),
            "--lab-secret-store-environment",
            _SECRET_STORE_ENVIRONMENT,
        ]
        code = self._runner.run(argv)
        return ModelLabLaneRefreshResult(
            outcome=(
                EnumLabLaneRefreshOutcome.APPLIED
                if code == 0
                else EnumLabLaneRefreshOutcome.FAILED
            ),
            exit_code=code,
            argv=argv,
            source_sha=ann.source_sha,
        )
