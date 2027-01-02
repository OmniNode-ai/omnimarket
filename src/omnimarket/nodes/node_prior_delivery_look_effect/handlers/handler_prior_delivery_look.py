# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the prior-delivery look: read the queue, look at one line after another, store what was found.

The handler decides nothing. The finding of a line and the choice of the next line are asked from the two
compute nodes, the comparison from the shared handler, all through their protocols from the container. It writes
no queue and no ledger, refuses nobody and starts nothing. One observation time is taken before the queue is read.
The place is stored before a line is looked at, so a line that uses up the bound or ends the step is passed by next
time. A line that cannot be stored stays without a record and is counted.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any

from omnimarket.enums.enum_prior_delivery_look import (
    EnumPriorDeliveryContractState,
    EnumPriorDeliveryVerdict,
)
from omnimarket.models.model_prior_delivery_comparison import (
    ModelAskedLabel,
    ModelPriorDeliveryComparisonRequest,
)
from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryAnswer,
    ModelPriorDeliveryBase,
    ModelPriorDeliveryCandidate,
    ModelPriorDeliveryContract,
    ModelPriorDeliveryFindingComputeRequest,
    ModelPriorDeliveryNextLineComputeRequest,
    ModelPriorDeliveryPlace,
    ModelPriorDeliveryVerdict,
)
from omnimarket.models.model_prior_delivery_look_step import (
    ModelPriorDeliveryLine,
    ModelPriorDeliveryLookRequest,
    ModelPriorDeliveryLookResult,
    ModelPriorDeliveryPass,
    ModelPriorDeliveryReasonCount,
    ModelPriorDeliveryRecord,
)
from omnimarket.protocols.protocol_clock import ProtocolClock
from omnimarket.protocols.protocol_prior_delivery_comparison import (
    ProtocolPriorDeliveryComparison,
)
from omnimarket.protocols.protocol_prior_delivery_finding import (
    ProtocolPriorDeliveryFinding,
)
from omnimarket.protocols.protocol_prior_delivery_look import (
    PriorDeliveryPortError,
    ProtocolPriorDeliveryContracts,
    ProtocolPriorDeliveryQueue,
    ProtocolPriorDeliverySettings,
    ProtocolPriorDeliveryStore,
)
from omnimarket.protocols.protocol_prior_delivery_next_line import (
    ProtocolPriorDeliveryNextLine,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_NO_BASE = "no base"
# A Protocol is the container's service key; it is never instantiated here.
_SETTINGS: type[Any] = ProtocolPriorDeliverySettings
_CLOCK: type[Any] = ProtocolClock
_STORE: type[Any] = ProtocolPriorDeliveryStore
_QUEUE: type[Any] = ProtocolPriorDeliveryQueue
_CONTRACTS: type[Any] = ProtocolPriorDeliveryContracts
_NEXT_LINE: type[Any] = ProtocolPriorDeliveryNextLine
_COMPARISON: type[Any] = ProtocolPriorDeliveryComparison
_FINDING: type[Any] = ProtocolPriorDeliveryFinding
_UNSET = "the step's time bound is not set, so it does not run"


class HandlerPriorDeliveryLook:
    """Runs one pass."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelPriorDeliveryLookRequest
    ) -> ModelPriorDeliveryLookResult:
        get = self._container.get_service
        settings: ProtocolPriorDeliverySettings = get(_SETTINGS)
        bound = settings.time_bound_seconds()
        if bound is None:
            return ModelPriorDeliveryLookResult(ran=False, reason=_UNSET)
        clock: ProtocolClock = get(_CLOCK)
        store: ProtocolPriorDeliveryStore = get(_STORE)
        queue: ProtocolPriorDeliveryQueue = get(_QUEUE)
        contracts: ProtocolPriorDeliveryContracts = get(_CONTRACTS)
        started = clock.now()

        def left() -> float:
            return bound - (clock.now() - started).total_seconds()

        try:
            lines = queue.waiting_code_lines(started, left())
            completed = store.completed_keys()
            place = store.place()
        except PriorDeliveryPortError as failed:
            return self._end(store, clock, started, failed=failed)

        commits: dict[ModelPriorDeliveryBase, str | None] = {}
        for line in lines:
            if len(set(line.bases)) == 1 and line.bases[0] not in commits:
                commits[line.bases[0]] = contracts.pin(line.bases[0], left())
        by_id = {line.line_id: line for line in lines}
        candidates = tuple(
            ModelPriorDeliveryCandidate(
                line_id=line.line_id,
                position=line.position,
                text_digest=line.text_digest,
                code=line.code,
                commit_key=commits[line.bases[0]]
                if len(set(line.bases)) == 1
                else _NO_BASE,
            )
            for line in lines
        )
        chooser: ProtocolPriorDeliveryNextLine = get(_NEXT_LINE)
        looked: list[str] = []
        judged = store_failures = 0
        not_judged: Counter[str] = Counter()
        while left() > 0:
            chosen = chooser.handle(
                ModelPriorDeliveryNextLineComputeRequest(
                    lines=candidates,
                    completed=completed,
                    place=place,
                    looked=tuple(looked),
                )
            ).next_line
            if chosen is None:
                break
            try:
                store.set_place(chosen)
            except PriorDeliveryPortError as failed:
                return self._end(
                    store,
                    clock,
                    started,
                    len(lines),
                    judged,
                    not_judged,
                    store_failures,
                    place,
                    failed,
                )
            place = chosen
            looked.append(chosen.line_id)
            line = by_id[chosen.line_id]
            record = self._look(line, commits, contracts, started, left())
            try:
                stored = store.put(record)
            except PriorDeliveryPortError:
                store_failures += 1
                continue
            if not stored:
                continue
            if (
                record.verdict
                in (
                    EnumPriorDeliveryVerdict.NOT_JUDGED,
                    EnumPriorDeliveryVerdict.OBSERVATION_FAILED,
                )
                and record.reason is not None
            ):
                not_judged[record.reason] += 1
            else:
                judged += 1
        return self._end(
            store, clock, started, len(lines), judged, not_judged, store_failures, place
        )

    def _look(
        self,
        line: ModelPriorDeliveryLine,
        commits: dict[ModelPriorDeliveryBase, str | None],
        contracts: ProtocolPriorDeliveryContracts,
        observed_at: datetime,
        seconds_left: float,
    ) -> ModelPriorDeliveryRecord:
        single = line.bases[0] if len(set(line.bases)) == 1 else None
        commit = commits[single] if single is not None else None
        path = f"contracts/{line.ticket}.yaml"
        if single is not None and commit is not None:
            contract = contracts.read(line.ticket, commit, single, seconds_left)
        else:
            contract = ModelPriorDeliveryContract(
                state=EnumPriorDeliveryContractState.FAILED,
                path=path,
                commit=None,
                sha256=None,
                text=None,
                unavailable="no readable head" if single else "base not clear",
            )
        answers: tuple[ModelPriorDeliveryAnswer, ...] = ()
        labels = tuple(dict.fromkeys((*line.proves, *line.appends)))
        if contract.state is EnumPriorDeliveryContractState.TEXT:
            comparison: ProtocolPriorDeliveryComparison = self._container.get_service(
                _COMPARISON
            )
            compared = comparison.handle(
                ModelPriorDeliveryComparisonRequest(
                    ticket=line.ticket,
                    contract_text=contract.text,
                    asked=tuple(
                        ModelAskedLabel(label=q.label, statement=q.statement)
                        for q in line.quotes
                        if q.label in labels
                    ),
                )
            )
            answers = tuple(
                ModelPriorDeliveryAnswer(
                    label=a.label,
                    state=a.state.value,
                    reason=a.reason,
                    binding_ids=a.binding_ids,
                )
                for a in compared.labels
            )
        finding: ProtocolPriorDeliveryFinding = self._container.get_service(_FINDING)
        verdict: ModelPriorDeliveryVerdict = finding.handle(
            ModelPriorDeliveryFindingComputeRequest(
                ticket=line.ticket,
                bases=line.bases,
                proves=line.proves,
                appends=line.appends,
                quotes=line.quotes,
                contract=contract,
                answers=answers,
            )
        ).judge_line
        completed = verdict.verdict is not EnumPriorDeliveryVerdict.OBSERVATION_FAILED
        commit_key = None
        if completed:
            commit_key = commit if single is not None else _NO_BASE
        return ModelPriorDeliveryRecord(
            completed=completed,
            line_id=line.line_id,
            text_digest=line.text_digest,
            commit_key=commit_key,
            repository=single.repository if single else None,
            base=single.base if single else None,
            commit=commit,
            labels=labels,
            verdict=verdict.verdict,
            reason=verdict.reason,
            detail=verdict.detail,
            bound=verdict.bound,
            read_at=line.read_at,
            quoted_digest=line.quoted_digest,
            observed_at=observed_at,
        )

    def _end(
        self,
        store: ProtocolPriorDeliveryStore,
        clock: ProtocolClock,
        started: datetime,
        lines_seen: int = 0,
        judged: int = 0,
        not_judged: Counter[str] | None = None,
        store_failures: int = 0,
        place: ModelPriorDeliveryPlace | None = None,
        failed: PriorDeliveryPortError | None = None,
    ) -> ModelPriorDeliveryLookResult:
        record = ModelPriorDeliveryPass(
            started_at=started,
            ended_at=clock.now(),
            lines_seen=lines_seen,
            judged=judged,
            not_judged=tuple(
                ModelPriorDeliveryReasonCount(reason=reason, lines=count)
                for reason, count in sorted((not_judged or Counter()).items())
            ),
            store_failures=store_failures,
            place=place,
            failed_operation=str(failed.args[0]) if failed else None,
            failure_reason=str(failed.args[1]) if failed else None,
        )
        try:
            store.put_pass(record)
        except PriorDeliveryPortError as unstored:
            return ModelPriorDeliveryLookResult(
                ran=True, reason=str(unstored), pass_record=record
            )
        return ModelPriorDeliveryLookResult(ran=True, pass_record=record)
