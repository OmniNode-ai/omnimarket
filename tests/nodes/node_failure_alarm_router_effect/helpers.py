# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fakes for the failure alarm router tests (OMN-26483)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from omnimarket.nodes.node_failure_alarm_router_effect.handler import HostJournal

ORCHESTRATOR = "orchestrator-31d9-swarm"
NOW = datetime(2026, 11, 22, 19, 0, tzinfo=UTC)
REFUSAL = "positive control failed: zero CLAIM rows parsed"


class FakePorts:
    """In-memory ports: appended rows are read back by the next fire, pushes are recorded."""

    def __init__(
        self,
        rows: list[str],
        ticks: list[str] | None = None,
        *,
        push_error: Exception | None = None,
        job_runs: list[str] | None = None,
        unit_journal: list[str] | None = None,
        job_runs_error: Exception | None = None,
        jobs_configured: bool = True,
        workflow_runs: list[str] | None = None,
    ) -> None:
        self.workflow_runs = workflow_runs
        self.job_runs = list(job_runs or []) if jobs_configured else None
        self.unit_journal = list(unit_journal or []) if jobs_configured else None
        self._job_runs_error = job_runs_error
        self.rows = list(rows)
        self.ticks = list(ticks or [])
        self.pushed: list[str] = []
        self.appends: list[tuple[str, list[str]]] = []
        self._push_error = push_error

    def read_rows(self) -> list[str]:
        return list(self.rows)

    def read_ticks(self) -> list[str]:
        return list(self.ticks)

    def read_job_runs(self) -> list[str] | None:
        if self._job_runs_error is not None:
            raise self._job_runs_error
        return None if self.job_runs is None else list(self.job_runs)

    def read_workflow_runs(self) -> list[str] | None:
        return None if self.workflow_runs is None else list(self.workflow_runs)

    def read_unit_restarts(self) -> list[str] | None:
        return None if self.unit_journal is None else list(self.unit_journal)

    def read_host_units(self, rules: object) -> list[HostJournal]:
        return []

    def append(self, request_id: str, rows: list[str]) -> None:
        self.appends.append((request_id, list(rows)))
        self.rows.extend(rows)

    def push(self, text: str) -> None:
        if self._push_error is not None:
            raise self._push_error
        self.pushed.append(text)


def tick(ts: str, n: int, *, refusal: str | None = None, status: str = "OK") -> str:
    row: dict[str, object] = {"ts": ts, "tick": n, "mode": "act", "status": status}
    if refusal is not None:
        row["refusal"] = refusal
    return json.dumps(row)


def orchestrator_claim(
    lane: str = ORCHESTRATOR, ts: str = "2026-11-22T08:00:00Z"
) -> str:
    return (
        f"{ts} | CLAIM | lane={lane} | actor=claude:opus:session | model=claude-opus"
        " | ticket=OMN-17427 | est ~8 lane-hours; displaces nothing; (OMN-17427) | the session lane"
    )


def base_rows() -> list[str]:
    return [
        orchestrator_claim(),
        "2026-11-22T18:30:00Z | CLAIM | lane=other-lane | actor=x | model=y | ticket=OMN-1"
        " | est ~1 lane-hours; displaces z; (OMN-1) | other",
    ]
