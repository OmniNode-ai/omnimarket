# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``close-once`` as an operator runs it, on a host that declares no settings store (OMN-28706).

The claim's class is reached only through the command's own ``_claim_store``; no name of it is fixed here. The log holds,
in order, each publication of a write and each call of a function that writes the approval entry, so "no further write
after this one" is read as "nothing follows this publication".
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_claim
from tests.handlers.overlay_store.test_strict_approval_read import (
    LANE,
    LATER,
    RECORD,
    TICKET,
    TicketSystem,
    approved,
    put,
    put_limits,
    ready_for,
)
from tests.nodes.node_sprint_closer_effect import closer_seam
from tests.nodes.node_sprint_closer_effect.bus_claim_seam import (
    REPLY_S,
    FakeBroker,
    install,
)

LIMITS = "sprint_closer_limits"
WRITERS = ("mark_claim_used", "_end_sending", "release_unsent_claim")


class Starter:
    """The stored grant at revision 7 and the limits at 1, in the table and on the snapshot topic."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        *,
        loader_lane: str = LANE,
        loader_bootstrap: str | None = None,
        limits: bool = True,
        grant: bool = True,
        valid_until: datetime = LATER,
        reply_s: float = REPLY_S,
    ) -> None:
        self.broker = FakeBroker()
        self.capsys = capsys
        self.home = tmp_path
        self.state_dir = tmp_path / "state"
        self.system = TicketSystem()
        self.system.install(monkeypatch)
        self.plans: list[Any] = []
        # What the run answers: ready to close, or not.
        self.ready = True
        self.before_answer: Any = None
        self.declared_writes: list[Any] = []
        install(
            monkeypatch,
            tmp_path,
            self.broker,
            loader_lane=loader_lane,
            loader_bootstrap=loader_bootstrap,
            reply_s=reply_s,
        )
        asyncio.run(self._seed(limits=limits, grant=grant, valid_until=valid_until))
        monkeypatch.setenv("KAFKA_MAX_RETRY_ATTEMPTS", "0")
        monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(self.state_dir))
        monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", closer_seam.OWNER)
        monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", LANE)
        self._spy(monkeypatch)
        starter = self

        class Client:
            async def execute_workflow(
                self, name: str, plan: str, **options: Any
            ) -> str:
                return await starter.run(plan, options["id"])

        async def client(_target: str, _namespace: str) -> Any:
            return Client()

        monkeypatch.setattr(runtime_sprint_closer, "_client", client)

    async def _seed(self, *, limits: bool, grant: bool, valid_until: datetime) -> None:
        if grant:
            for number in range(6):
                await put(self.broker.table, [f"OMN-{900 + number}"], {})
            await put(self.broker.table, [TICKET], approved(valid_until))
            await self.broker.publish_snapshot(RECORD)
        if limits:
            await put_limits(self.broker.table)
            await self.broker.publish_snapshot(LIMITS)

    def _spy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = self.broker.log

        def counted(name: str, real: Any) -> Any:
            async def call(*args: Any, **more: Any) -> Any:
                log.append(name)
                return await real(*args, **more)

            return call

        for name in WRITERS:
            wrapped = counted(name, getattr(sprint_closer_claim, name))
            monkeypatch.setattr(sprint_closer_claim, name, wrapped)
            if hasattr(runtime_sprint_closer, name):
                monkeypatch.setattr(runtime_sprint_closer, name, wrapped)
        build = runtime_sprint_closer._claim_store
        seen: list[Any] = []
        writes = self.declared_writes

        def claim_store(*args: Any, **more: Any) -> Any:
            store = build(*args, **more)
            if store is not None and not any(store is one for one in seen):
                seen.append(store)
                real = store.apply_write

                async def apply_write(write: Any) -> Any:
                    log.append("apply_write")
                    writes.append(write)
                    return await real(write)

                monkeypatch.setattr(store, "apply_write", apply_write)
            return store

        monkeypatch.setattr(runtime_sprint_closer, "_claim_store", claim_store)

    async def run(self, plan_json: str, workflow_id: str) -> str:
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserPlan,
            ModelSprintCloserRunResult,
            ModelTicketOutcome,
        )

        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        self.plans.append(plan)
        if self.before_answer is not None:
            await self.before_answer()
        ready = None
        if self.ready:
            ready = ready_for(
                plan.claim, self.state_dir, assignee="", evidence_head="repo@abc:path"
            )
        outcome = ModelTicketOutcome(
            ticket_id=TICKET,
            verdict="close",
            action="set_done",
            dry_run=False,
            close_ready=ready,
        )
        return ModelSprintCloserRunResult(
            workflow_id=workflow_id, trigger="manual", outcomes=(outcome,)
        ).model_dump_json()

    def command(self, *argv: str) -> tuple[int, dict[str, Any], str]:
        """``close-once`` with ``argv``: the exit code, the printed report and the error stream."""
        try:
            code = runtime_sprint_closer.main(
                ["close-once", *argv, "--omni-home", str(self.home)]
            )
        except SystemExit as exc:
            code = int(str(exc.code))
        out, err = self.capsys.readouterr()
        lines = [line for line in out.splitlines() if line.startswith("{")]
        return code, json.loads(lines[-1]) if lines else {}, err

    def __call__(self) -> tuple[int, dict[str, Any], str]:
        return self.command("--live", "--ticket", TICKET)

    def settle(self, revision: int) -> tuple[int, dict[str, Any], str]:
        return self.command("--settle", TICKET, "--expect-revision", str(revision))

    def stored(self) -> tuple[int, str]:
        """The store's revision of the approval and the entry's state."""
        held = asyncio.run(self.broker.table.read_current(RECORD))
        assert held is not None
        document = cast("dict[str, Any]", held["document"])
        return int(cast("int", held["revision"])), document["entries"][TICKET]["state"]

    def snapshot_revision(self) -> int:
        revisions = [
            json.loads(rec.value)["revision"]
            for partitions in self.broker.records.values()
            for partition in partitions
            for rec in partition
            if rec.key == RECORD.encode()
            and b'"revision"' in rec.value
            and b'"outcome"' not in rec.value
            and b'"based_on_revision"' not in rec.value
        ]
        return max(revisions)

    def publications(self) -> int:
        return len(self.broker.sent)

    def after_last_publication(self) -> list[str]:
        log = self.broker.log
        assert "publish" in log, "nothing was published over the bus"
        return log[len(log) - log[::-1].index("publish") :]


def operator_write(starter: Starter, *, withdraw: bool = False) -> None:
    """A person's write of the record as it is held, or with the ticket taken off the list."""

    async def write() -> None:
        held = await starter.broker.table.read_current(RECORD)
        assert held is not None
        document = cast("dict[str, Any]", held["document"])
        tickets = [] if withdraw else document["approved_ticket_ids"]
        await put(starter.broker.table, tickets, document["entries"])
        await starter.broker.publish_snapshot(RECORD)

    asyncio.run(write())


def now_utc() -> datetime:
    return datetime.now(UTC)
