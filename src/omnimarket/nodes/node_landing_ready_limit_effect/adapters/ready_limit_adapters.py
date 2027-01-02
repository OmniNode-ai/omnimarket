# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live reads and writes of the ready limit (OMN-27100), each over a reader or node that already exists.

* settings: the settings store's ``landing_priority`` record, the process's declared store or its lane's snapshot;
* changes: the PR watcher's state file;
* holds: the ledger reader node's HOLD and RELEASE rows;
* tickets: ``read_batch`` of the ticket node, over the bus;
* writes: the repository write node (label, draft, ready) and the landing GitHub effect (base update), over the bus.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import yaml
from omnibase_core.utils.util_run_coro_sync import run_coro_sync
from pydantic import BaseModel, ValidationError

from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.handlers.ledger_row_grammar import Row, hold_release_state, parse_row
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.models.model_pr_landing_ledger_hold import (
    ModelPrLandingLedgerHold,
)
from omnimarket.models.model_repo_write_io import (
    EnumRepoWriteOperation,
    ModelRepoWriteRequest,
)
from omnimarket.models.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.models.scm import EnumScmNode, ModelScmTerminal, ModelScmTopics
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyChange,
    ModelTicketParents,
)
from omnimarket.nodes.node_landing_ready_limit_effect.protocols.protocol_ready_limit_ports import (
    ReadyLimitReadError,
    ReadyLimitWriteError,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

OVERLAY_ID = "landing_priority"
LANE = "landing-ready-limit"
OWNER = "OmniNode-ai"
#: This step is the landing controller's, and the ledger reader already answers for that name.
HOLDS_READER = "landing-controller"
NO_NEW_COMMITS = "no new commits"
LANDING_EFFECT = "omnimarket.nodes.node_pr_landing_github_effect"
TICKET_EFFECT = "omnimarket.nodes.node_linear_ticket_write_effect"

#: One command in, its terminal event out.
BusCall = Callable[[ModelScmTopics, BaseModel, UUID], ModelScmTerminal]


class StoreReadySettings:
    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ

    def read(self) -> ModelLandingPriority:
        from omnimarket.handlers.overlay_store.declared_source import (
            resolve_lane_overlay_store,
        )

        try:
            lane = resolve_lane_overlay_store(self._environ)
            return load_store_setting(
                OVERLAY_ID,
                ModelLandingPriority,
                self._environ,
                store=None if lane is None else lane.store,
            )
        except NodeOverlayError as exc:
            raise ReadyLimitReadError(f"settings: {exc}") from exc


def _aware(stamp: object) -> datetime:
    at = datetime.fromisoformat(str(stamp))
    if at.tzinfo is None:
        raise ValueError(f"{stamp!r} has no time zone")
    return at


def _change(record: Mapping[str, Any]) -> ModelReadyChange:
    facts = record["facts"]
    checks = record.get("ci") or {}
    return ModelReadyChange(
        number=facts["number"],
        head_sha=facts["head_sha"],
        title=facts.get("title") or "",
        body=facts.get("body") or "",
        author=facts["author"],
        draft=facts["draft"],
        labels=facts.get("labels") or (),
        created_at=_aware(facts["created_at"]),
        queued=record.get("queued", False),
        merge_state=(record.get("review") or {}).get("merge_state"),
        red_checks=len(checks.get("red") or ()),
        pending_checks=len(checks.get("pending") or ()),
        total_checks=checks.get("total") or 0,
        check_runs=checks.get("runs", ()),
        checks_read=checks.get("sha") == facts["head_sha"],
    )


class WatcherReadyChanges:
    """The PR watcher's state, refused past its age or when one open change of a repository cannot be read."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    def read(
        self, repositories: Collection[str], *, now: datetime, max_age_seconds: int
    ) -> Mapping[str, tuple[ModelReadyChange, ...]]:
        from omnimarket.handlers.scm.handler_scm_local_state import (
            default_watcher_state_path,
        )

        path = self._path or default_watcher_state_path()
        if path is None:
            raise ReadyLimitReadError("changes: no PR watcher state is declared")
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            age = (now - _aware(state["last_tick"])).total_seconds()
            if age > max_age_seconds:
                raise ReadyLimitReadError(
                    f"changes: the PR watcher state is {age:.0f}s old, over {max_age_seconds}s"
                )
            found: dict[str, list[ModelReadyChange]] = {r: [] for r in repositories}
            for key, record in state["prs"].items():
                repository = key.partition("#")[0]
                if repository in found and record["facts"]["state"] == "OPEN":
                    found[repository].append(_change(record))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ReadyLimitReadError(
                f"changes: the PR watcher state is unreadable ({type(exc).__name__})"
            ) from exc
        return {repository: tuple(changes) for repository, changes in found.items()}


class LedgerReadyHolds:
    def __init__(self, reader: ProtocolLedgerRowsReader) -> None:
        self._reader = reader

    def read(self, *, window_hours: int) -> tuple[ModelPrLandingLedgerHold, ...]:
        try:
            lines = self._reader.rows(
                reader=HOLDS_READER,
                window_hours=window_hours,
                kinds=("HOLD", "RELEASE"),
            )
            rows = [
                row
                for line in lines
                if (row := parse_row(line, types=frozenset({"HOLD", "RELEASE"})))
            ]
            releases = [row for row in rows if row.row_type == "RELEASE"]
            return tuple(
                _hold(row, freed)
                for row in rows
                if row.row_type == "HOLD"
                for released, freed in (hold_release_state(row, releases),)
                if not released
            )
        except (LedgerReadError, ValueError) as exc:
            raise ReadyLimitReadError(f"holds: {exc}") from exc


def _hold(row: Row, freed: frozenset[str]) -> ModelPrLandingLedgerHold:
    until, named = row.value("until"), row.value("pr")
    if named is not None:
        named = ",".join(
            pr for pr in named.split(",") if pr.strip().lower() not in freed
        )
    return ModelPrLandingLedgerHold(
        hold_id=row.token("id") or row.stamp,
        repo=row.value("repo"),
        pr=named,
        surface=row.value("surface"),
        until_at=None if until is None else _aware(until),
        raw_row=row.text,
    )


class BusReadyTickets:
    def __init__(self, settings: ModelLandingPriority, *, call: BusCall) -> None:
        self._settings = settings
        self._call = call

    def read(
        self, tickets: Collection[str], *, max_age_seconds: int
    ) -> ModelTicketParents:
        from omnimarket.models.model_ticket_io import (
            MAX_READ_BATCH,
            EnumTicketOperation,
        )

        topics = ticket_effect_topics()
        parents: dict[str, str | None] = {}
        unread: dict[str, str] = {}
        ids = sorted(tickets)
        for start in range(0, len(ids), MAX_READ_BATCH):
            asked = ids[start : start + MAX_READ_BATCH]
            correlation_id = uuid4()
            request = ModelTicketWriteRequest(
                correlation_id=correlation_id,
                operation=EnumTicketOperation.READ_BATCH,
                ticket_ids=tuple(asked),
                max_age_s=max_age_seconds,
                idempotency_key=uuid4().hex,
                requested_by_lane=LANE,
            )
            try:
                terminal = self._call(topics, request, correlation_id)
            except ReadyLimitWriteError as exc:
                raise ReadyLimitReadError(f"tickets: {exc}") from exc
            result = terminal.payload.get("result")
            entries = result.get("batch") if isinstance(result, dict) else None
            if terminal.failed or not isinstance(entries, list):
                raise ReadyLimitReadError(
                    f"tickets: {terminal.payload.get('reason') or 'the ticket node gave no batch'}"
                )
            for entry in entries:
                if isinstance(entry, dict) and entry.get("chain_read"):
                    parents[str(entry["ticket_id"])] = (
                        str(entry.get("parent_id") or "") or None
                    )
            unread.update({t: "not read" for t in asked if t not in parents})
        return ModelTicketParents(parents=parents, unread=unread)


def bus_call(*, lane: str, timeout_s: float, environ: Mapping[str, str]) -> BusCall:
    """Publish one command on the lane and await its terminal event."""
    from omnibase_infra.errors import InfraConnectionError

    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )
    from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller

    async def run(
        topics: ModelScmTopics, request: BaseModel, correlation_id: UUID
    ) -> ModelScmTerminal:
        async with open_lane_bus(
            bus="kafka",
            lane=lane,
            kafka_bootstrap=None,
            root=workspace_root(environ),
        ) as bus:
            return await ScmBusCaller(bus).call_topics(
                topics=topics,
                request=request,
                correlation_id=correlation_id,
                timeout_s=timeout_s,
            )

    def call(
        topics: ModelScmTopics, request: BaseModel, correlation_id: UUID
    ) -> ModelScmTerminal:
        try:
            return run_coro_sync(run(topics, request, correlation_id))
        except TimeoutError as exc:
            raise ReadyLimitWriteError(
                f"no answer on {topics.command} in {timeout_s:g}s"
            ) from exc
        except (LabRunBusError, InfraConnectionError) as exc:
            raise ReadyLimitWriteError(f"bus lane {lane}: {exc}") from exc

    return call


def refusal(terminal: ModelScmTerminal) -> str:
    """Why the node did not do it, or ''. A refusal can also come inside a terminal that is not marked failed."""
    payload = terminal.payload
    if not (
        terminal.failed
        or payload.get("outcome") == "failed"
        or payload.get("status") == "failed"
    ):
        return ""
    result = payload.get("result")
    said = result if isinstance(result, dict) else payload
    return f"{said.get('reason') or payload.get('reason') or 'failed'}: {said.get('detail') or payload.get('detail') or ''}"


def ticket_effect_topics() -> ModelScmTopics:
    """The ticket effect's topics, as its own contract declares them."""
    text = resources.files(TICKET_EFFECT).joinpath("contract.yaml").read_text("utf-8")
    dispatch = yaml.safe_load(text)["runtime_dispatch"]
    return ModelScmTopics(
        command=dispatch["command_topic"], **dispatch["terminal_events"]
    )


def landing_effect_topics() -> ModelScmTopics:
    """The landing GitHub effect's topics, as its own contract declares them."""
    text = resources.files(LANDING_EFFECT).joinpath("contract.yaml").read_text("utf-8")
    bus = yaml.safe_load(text)["event_bus"]
    success, failure = bus["publish_topics"][:2]
    return ModelScmTopics(
        command=bus["subscribe_topics"][0], success=success, failure=failure
    )


class BusReadyWriter:
    def __init__(
        self,
        settings: ModelLandingPriority,
        *,
        call: BusCall,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._timeout = float(settings.bus_timeout_seconds)
        self._call = call
        self._clock, self._sleep = clock, sleep

    def label(
        self,
        repository: str,
        number: int,
        head: str,
        *,
        add: str = "",
        remove: str = "",
    ) -> None:
        self._write(
            EnumRepoWriteOperation.PR_LABEL,
            repository,
            number,
            head,
            add_labels=(add,) if add else None,
            remove_labels=(remove,) if remove else None,
        )

    def draft(self, repository: str, number: int, head: str) -> None:
        self._write(
            EnumRepoWriteOperation.PR_EDIT, repository, number, head, draft=True
        )

    def ready(self, repository: str, number: int, head: str) -> None:
        self._write(EnumRepoWriteOperation.PR_READY, repository, number, head)

    def update_base(self, repository: str, number: int, head: str) -> str:
        operation = EnumPrLandingGithubOperation
        answer = self._land(operation.UPDATE_BRANCH, repository, number, head)
        if why := refusal(answer):
            if NO_NEW_COMMITS in why:
                return head
            raise ReadyLimitWriteError(f"base update: {why}")
        # GitHub answers before the merge commit exists, so the new head is read until it shows.
        deadline = self._clock() + self._timeout
        while self._clock() < deadline:
            state = self._land(
                operation.READ_PR_STATE, repository, number, None
            ).payload.get("pr_state")
            now = state.get("head_sha") if isinstance(state, dict) else None
            if isinstance(now, str) and now != head:
                return now
            self._sleep(5.0)
        raise ReadyLimitWriteError("base update: the new head did not show in time")

    def _land(
        self,
        operation: EnumPrLandingGithubOperation,
        repository: str,
        number: int,
        head: str | None,
    ) -> ModelScmTerminal:
        request = ModelPrLandingGithubRequest(
            correlation_id=uuid4(),
            operation=operation,
            mode=EnumPrLandingGithubMode.ENFORCE,
            repository=f"{OWNER}/{repository}",
            pr_number=number,
            head_sha=head,
        )
        return self._call(landing_effect_topics(), request, request.correlation_id)

    def _write(
        self,
        operation: EnumRepoWriteOperation,
        repository: str,
        number: int,
        head: str,
        **fields: Any,
    ) -> None:
        from omnimarket.handlers.scm.handler_scm_dispatch import load_topics

        # A change can be moved more than once at one head, so the key is this write's own.
        key = uuid4().hex
        try:
            request = ModelRepoWriteRequest(
                correlation_id=uuid4(),
                operation=operation,
                repo=f"{OWNER}/{repository}",
                idempotency_key=key,
                requested_by_lane=LANE,
                pr_number=number,
                expected_head_sha=head,
                **fields,
            )
        except ValidationError as exc:
            raise ReadyLimitWriteError(f"{operation.value}: {exc}") from exc
        terminal = self._call(
            load_topics(EnumScmNode.WRITE), request, request.correlation_id
        )
        if why := refusal(terminal):
            raise ReadyLimitWriteError(f"{operation.value}: {why}")


__all__ = [
    "BusReadyTickets",
    "BusReadyWriter",
    "LedgerReadyHolds",
    "StoreReadySettings",
    "WatcherReadyChanges",
    "bus_call",
    "landing_effect_topics",
]
