# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The starter: one workflow start per NOT RUNNING line of the integration pass, oldest merge first, with no cap.

The lines arrive as the integration pass's own typed batch (``ModelIntegrationReadingBatch``, the shape the pass hands
the floor publish effect), so nothing here parses the integration ledger's text. The merge sha of each line comes from
an injected resolver (``onex scm pr-merge-commit`` in the CLI) and each start goes to an injected starter, so the
handler is tested without a server. Every line read is either a change to start or an unresolved line that the batch
answers with its own result row; nothing is dropped, so ``lines_read == len(changes) + len(unresolved)``.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from omnimarket.models.integration_reading import (
    EnumIntegrationState,
    ModelIntegrationReading,
)
from omnimarket.nodes.node_prove_running_workflow.models.model_prove_running import (
    ModelProveRunningChange,
    ModelProveRunningStartBatch,
    ModelProveRunningStartRequest,
    ModelProveRunningUnresolvedLine,
)


class ProtocolMergeShaResolver(Protocol):
    """Answers the merge sha of ``repository#number``, or None when it cannot be read."""

    def merge_sha(self, repository: str, number: int) -> str | None: ...


#: Why a line the read budget left unasked is unresolved; its result row carries it.
BUDGET_SPENT_REASON = "merge sha unread: read budget spent"


def _target(text: str) -> str:
    return re.sub(r"\s+", "-", text.strip())


class HandlerProveRunningStarter:
    """Select every NOT RUNNING line (oldest merge first) and resolve each to a change to prove.

    ``workers`` bounds how many merge shas are read at once: one read takes seconds, and a projection holds hundreds
    of lines, so a sequential read would outlast the step's timeout. The result order never depends on it.

    ``budget_seconds`` bounds the whole read: a line not yet asked when the budget is spent is not asked, it is an
    unresolved line with ``BUDGET_SPENT_REASON``, so the step ends inside its timeout and the batch answers that line
    with its own row. The reads already made are kept by the resolver's cache, so the next pass starts further along.
    """

    def __init__(
        self,
        resolver: ProtocolMergeShaResolver | None = None,
        *,
        workers: int = 1,
        budget_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # Optional so the routed handler boots without a resolver; a start without one fails loudly in handle().
        self._resolver = resolver
        self._workers = max(1, workers)
        self._budget_seconds = budget_seconds
        self._clock = clock

    def _resolve(
        self, lines: list[ModelIntegrationReading]
    ) -> list[tuple[str | None, bool]]:
        resolver = self._resolver
        assert resolver is not None
        started = self._clock()
        budget = self._budget_seconds

        def read(r: ModelIntegrationReading) -> tuple[str | None, bool]:
            if budget is not None and self._clock() - started >= budget:
                return None, False
            return resolver.merge_sha(r.repository, r.number), True

        if self._workers == 1 or len(lines) < 2:
            return [read(r) for r in lines]
        with ThreadPoolExecutor(max_workers=self._workers) as pool:
            return list(pool.map(read, lines))

    def handle(
        self, request: ModelProveRunningStartRequest
    ) -> ModelProveRunningStartBatch:
        if self._resolver is None:
            raise RuntimeError(
                "HandlerProveRunningStarter needs a merge sha resolver to start a batch"
            )
        unique: dict[str, ModelIntegrationReading] = {}
        for reading in sorted(
            (
                r
                for r in request.batch.readings
                if r.state is EnumIntegrationState.NOT_RUNNING
            ),
            key=lambda r: (r.merged_at, r.key),
        ):
            unique.setdefault(reading.key, reading)
        lines = list(unique.values())
        changes: list[ModelProveRunningChange] = []
        skipped: list[str] = []
        unresolved: list[ModelProveRunningUnresolvedLine] = []
        for line, (sha, asked) in zip(lines, self._resolve(lines), strict=True):
            if not sha:
                reason = "merge sha unread" if asked else BUDGET_SPENT_REASON
                skipped.append(f"{line.key}: {reason}")
                unresolved.append(
                    ModelProveRunningUnresolvedLine(
                        repository=line.repository,
                        number=line.number,
                        target=_target(line.target),
                        owner=line.owner,
                        next_step=line.step,
                        reason=reason,
                    )
                )
                continue
            changes.append(
                ModelProveRunningChange(
                    repository=line.repository,
                    number=line.number,
                    merge_sha=sha,
                    target=_target(line.target),
                    owner=line.owner,
                    next_step=line.step,
                )
            )
        return ModelProveRunningStartBatch(
            changes=tuple(changes),
            skipped=tuple(skipped),
            unresolved=tuple(unresolved),
            lines_read=len(lines),
        )
