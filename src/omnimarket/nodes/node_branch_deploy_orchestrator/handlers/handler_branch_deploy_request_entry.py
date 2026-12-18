# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane-side producer of onex.cmd.omnimarket.branch-deploy-requested.v1 (OMN-24027).

One call builds the request from the dev runtime row and its served build record (read, never typed), publishes it,
waits on the terminal event of the same correlation id, and says whether the deploy was verified. The handler holds no
network client: the row reader and the bus are injected, so the golden and error chains run with fakes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnimarket.nodes.node_branch_deploy_orchestrator.models import (
    ModelBranchDeployCompleted,
    ModelBranchDeployRequest,
)


class ModelDevRuntimeRow(BaseModel):
    """What the runtime row and its served build record name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    runtime_lane: str = Field(min_length=1)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    image_ref: str = Field(min_length=1)


class ModelBranchDeployEntryVerdict(BaseModel):
    """What the entry prints: the terminal state, the digests and the probe verdict; ``verified`` decides the exit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    status: str
    verified: bool
    final_state: str = ""
    outcome: str = ""
    head_sha: str = ""
    observed_sha: str = ""
    probe: str = ""
    detail: str = ""


class ProtocolRuntimeRowReader(Protocol):
    def read(self) -> ModelDevRuntimeRow: ...


class ProtocolBranchDeployEntryBus(Protocol):
    async def publish_and_await(
        self, request: ModelBranchDeployRequest, wait_seconds: int
    ) -> ModelBranchDeployCompleted | None:
        """Listen for the terminal event of ``request.correlation_id``, publish the request, and return the terminal
        event, or None when none came within ``wait_seconds``. The listener starts before the publish."""
        ...


class RuntimeRowUnreadableError(Exception):
    """The runtime row or its build record could not be read; nothing was published."""


def walk(document: Any, path: Sequence[str]) -> str:
    node = document
    for key in path:
        if not isinstance(node, Mapping) or key not in node:
            raise RuntimeRowUnreadableError(f"the runtime row has no {'.'.join(path)}")
        node = node[key]
    if not isinstance(node, str) or not node:
        raise RuntimeRowUnreadableError(
            f"the runtime row's {'.'.join(path)} is not a string"
        )
    return node


def parse_runtime_row(
    body: bytes,
    *,
    host_path: Sequence[str],
    unit_path: Sequence[str],
    runtime_lane_path: Sequence[str],
    sha_path: Sequence[str],
    image_path: Sequence[str],
) -> ModelDevRuntimeRow:
    try:
        document = json.loads(body)
        return ModelDevRuntimeRow(
            host=walk(document, host_path),
            unit=walk(document, unit_path),
            runtime_lane=walk(document, runtime_lane_path),
            head_sha=walk(document, sha_path),
            image_ref=walk(document, image_path),
        )
    except ValueError as exc:
        # json errors and pydantic validation errors are both ValueErrors: the row is not in its declared shape.
        raise RuntimeRowUnreadableError(
            f"the runtime row is not readable: {type(exc).__name__}"
        ) from exc


class HandlerBranchDeployRequestEntry:
    """Builds, publishes and awaits one branch deploy request."""

    def __init__(
        self,
        *,
        reader: ProtocolRuntimeRowReader,
        bus: ProtocolBranchDeployEntryBus,
        wait_seconds: int,
    ) -> None:
        self._reader = reader
        self._bus = bus
        self._wait_seconds = wait_seconds

    def build_request(
        self,
        *,
        actor: str,
        repo: str,
        pr_number: int,
        head_sha: str,
        correlation_id: UUID | None = None,
    ) -> ModelBranchDeployRequest:
        row = self._reader.read()
        return ModelBranchDeployRequest(
            correlation_id=correlation_id or uuid4(),
            host=row.host,
            unit=row.unit,
            actor=actor,
            runtime_lane=row.runtime_lane,
            repo=repo,
            pr_number=pr_number,
            head_sha=head_sha,
            rollback_head_sha=row.head_sha,
            rollback_image=row.image_ref,
            rollback_reason=f"branch deploy of {repo}#{pr_number} at {head_sha[:12]} by {actor}",
        )

    async def handle(
        self,
        *,
        actor: str,
        repo: str,
        pr_number: int,
        head_sha: str,
        correlation_id: UUID | None = None,
    ) -> ModelBranchDeployEntryVerdict:
        try:
            request = self.build_request(
                actor=actor,
                repo=repo,
                pr_number=pr_number,
                head_sha=head_sha,
                correlation_id=correlation_id,
            )
        except RuntimeRowUnreadableError as exc:
            return ModelBranchDeployEntryVerdict(
                correlation_id=correlation_id or uuid4(),
                status="refused",
                verified=False,
                detail=str(exc),
            )
        except ValidationError as exc:
            return ModelBranchDeployEntryVerdict(
                correlation_id=correlation_id or uuid4(),
                status="refused",
                verified=False,
                detail=f"the request is not valid: {exc.error_count()} field(s)",
            )
        done = await self._bus.publish_and_await(request, self._wait_seconds)
        if done is None:
            return ModelBranchDeployEntryVerdict(
                correlation_id=request.correlation_id,
                status="no-terminal-event",
                verified=False,
                head_sha=head_sha,
                detail=f"no terminal event within {self._wait_seconds} s",
            )
        verified = done.outcome == "deployed" and done.observed_sha == head_sha
        return ModelBranchDeployEntryVerdict(
            correlation_id=request.correlation_id,
            status="verified" if verified else done.outcome,
            verified=verified,
            final_state=str(done.final_state),
            outcome=done.outcome,
            head_sha=done.head_sha,
            observed_sha=done.observed_sha,
            probe="head-matches" if done.observed_sha == head_sha else "head-differs",
            detail=done.detail,
        )
