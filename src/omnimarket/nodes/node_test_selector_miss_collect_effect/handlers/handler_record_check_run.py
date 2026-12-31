# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRecordCheckRun: write a night's record as a check run through the repository gateway and write nodes.

The commit's check runs of the record's name are read through ``node_github_repo_gateway_effect`` first, and
``check_run_create`` is sent to ``node_github_repo_write_effect`` only when none exists: the write node keeps only an
in-process replay record, so a restart could otherwise create a second check run.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Literal, cast

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import JsonValue

from omnimarket.models.model_gateway_node_skew import (
    GatewayReadError as GatewayClientError,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelCommitCheckRunsResult,
    ModelGithubGatewayRequest,
)
from omnimarket.models.model_repo_write_io import (
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    ModelCheckRunOutput,
    ModelRepoWriteRequest,
)
from omnimarket.models.scm import EnumScmNode
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_attribution_record import (
    ModelRecordCheckRun,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_collect_serve import (
    ModelCheckRunHeld,
    ModelEnsureCheckRun,
    ModelRecordWriteRoute,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.ports import (
    ProtocolGatewayRead,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.record_ports import (
    GatewayWriteError,
)

REQUESTED_BY = "node_test_selector_miss_collect_effect"


class HandlerRecordCheckRun:
    """``ProtocolRecordGateway``: idempotent by ``(repo, head_sha, name)``."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._reader: ProtocolGatewayRead = container.get_service(
            cast("type", ProtocolGatewayRead)
        )
        self._route = container.get_service(ModelRecordWriteRoute)

    def ensure_check_run(
        self, repo: str, check_run: ModelRecordCheckRun
    ) -> Literal["created", "exists"]:
        return self.handle(ModelEnsureCheckRun(repo=repo, check_run=check_run)).outcome

    def handle(self, request: ModelEnsureCheckRun) -> ModelCheckRunHeld:
        repo, check_run = request.repo, request.check_run
        try:
            found = self._reader.read(
                ModelGithubGatewayRequest(
                    operation=EnumGithubGatewayOperation.COMMIT_CHECK_RUNS,
                    repo=repo,
                    head_sha=check_run.head_sha,
                    check_name=check_run.name,
                )
            )
        except GatewayClientError as exc:
            raise GatewayWriteError(f"the check runs were not read: {exc}") from exc
        if not isinstance(found, ModelCommitCheckRunsResult):
            raise GatewayWriteError("the check run read answered another result")
        if found.check_runs:
            return ModelCheckRunHeld(outcome="exists")
        write = ModelRepoWriteRequest.model_validate(
            {
                "correlation_id": uuid.uuid4(),
                "operation": EnumRepoWriteOperation.CHECK_RUN_CREATE,
                "repo": repo,
                "idempotency_key": f"{check_run.head_sha}:{check_run.name}",
                "requested_by_lane": REQUESTED_BY,
                "name": check_run.name,
                "head_sha": check_run.head_sha,
                "status": "completed",
                "conclusion": check_run.conclusion,
                "output": ModelCheckRunOutput(
                    title=check_run.title, summary=check_run.summary
                ),
            }
        )
        try:
            failed, payload = asyncio.run(self._send(write))
        except Exception as exc:  # no terminal or no bus: the row stays pending
            raise GatewayWriteError(
                f"check_run_create was not answered: {type(exc).__name__}: {exc}"
            ) from exc
        result = payload.get("result")
        body = result if isinstance(result, dict) else payload
        if failed or body.get("outcome") != "completed":
            raise GatewayWriteError(
                f"check_run_create answered {body.get('outcome') or body.get('status')}"
            )
        if body.get("mode") != EnumRepoWriteMode.ENFORCE:
            raise GatewayWriteError("check_run_create did not confirm enforce mode")
        return ModelCheckRunHeld(outcome="created")

    async def _send(
        self, write: ModelRepoWriteRequest
    ) -> tuple[bool, dict[str, JsonValue]]:
        async with self._route.open_bus() as bus:
            terminal = await self._route.caller(bus).call(
                node=EnumScmNode.WRITE,
                request=write,
                correlation_id=write.correlation_id,
                timeout_s=self._route.timeout_s,
            )
        return terminal.failed, terminal.payload


__all__: list[str] = ["HandlerRecordCheckRun"]
