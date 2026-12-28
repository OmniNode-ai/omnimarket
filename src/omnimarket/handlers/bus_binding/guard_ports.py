# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the ledger-guard refusal actor's ports on the writer's machine (OMN-21959).

The names come from ``refused_request_settlement`` in the bus binding reducer's contract: the environment
variable of the root a relative worktree cell is resolved under. The lane's ledger rows are read through the
ledger rows reader port (the bus-fed projection), never from a ledger file; a ledger that cannot be read
raises ``LedgerReadError`` out of ``lane_rows``, which the actor treats as unknown. All reads of one command
share the contract's ``recovery_policy.settlement_read_budget_seconds``; a read past it is unread too. A corrected request is not
sent from here: it is queued to the local outbox as a new request, so the replay that runs next sends it and a
refusal of it is reported like any other.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.bus_binding import outbox, recovery
from omnimarket.handlers.bus_binding.guard_port_types import GuardPorts
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

#: The reader node's name for the lane-rows read, and the window it covers. No horizon is declared by the
#: actor, so the window is a week: a refusal older than that finds no CLAIM and stays open for the operator.
LANE_ROWS_READER = "bus-binding-guard-lane-rows"
LANE_ROWS_WINDOW_HOURS = 168

_ROW_START = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| ")
# A whole pipe cell holding a request id; a row's words that only mention req= are not one.
_REQ_CELL = re.compile(r"(?<=\|)([ \t]*)req=[0-9a-fA-F-]{36}(?=[ \t]*(?:\||\r?\n|$))")


def recell_request(rows: str, request_id: uuid.UUID) -> str | None:
    """``rows`` with each row line carrying this request's ``req=`` cell and no earlier one (OMN-27505).

    The ledger host refuses (exit 65) a row without the whole cell of the id it was sent under. An old cell is
    replaced where it stands and a row without one gets it at the end; continuation lines are left as they are.
    None when ``rows`` holds no row line.
    """
    cell = f"req={request_id}"
    out: list[str] = []
    found = False
    for line in rows.splitlines(keepends=True):
        if _ROW_START.match(line):
            found = True
            line, replaced = _REQ_CELL.subn(lambda match: match[1] + cell, line)
            if not replaced:
                text = line.rstrip("\r\n")
                line = f"{text} | {cell}{line[len(text) :]}"
        out.append(line)
    return "".join(out) if found else None


def settlement_policy() -> dict[str, str]:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_bus_binding_reducer")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return {str(k): str(v) for k, v in contract["refused_request_settlement"].items()}


class _LocalGuardPorts:
    def __init__(
        self,
        state_dir: Path,
        reader_for: Callable[[float], ProtocolLedgerRowsReader],
        worktree_root: Path | None,
    ) -> None:
        self._state_dir = state_dir
        self._reader_for = reader_for
        self._budget = recovery.settlement_read_budget_seconds()
        self._spent = 0.0
        self._worktree_root = worktree_root
        self._lines: dict[str, tuple[str, ...]] = {}
        self._bodies: dict[str, dict[str, object]] = {}

    def _lane_lines(self, lane: str) -> tuple[str, ...]:
        """The window's rows of one lane, narrowed by the query node and read once per lane (OMN-27896).

        Reading every lane's rows of the week to keep one lane's was about 150 pages of 1000 rows in the query
        node's window lane per settlement. Raises LedgerReadError; an unread ledger is never cached as empty.
        """
        if lane not in self._lines:
            left = self._budget - self._spent
            if left <= 0:
                raise LedgerReadError(
                    f"the settlement's {self._budget:g}s ledger read budget is spent"
                )
            started = time.monotonic()
            try:
                self._lines[lane] = self._reader_for(left).rows(
                    reader=LANE_ROWS_READER,
                    window_hours=LANE_ROWS_WINDOW_HOURS,
                    lanes=(lane,),
                )
            finally:
                self._spent += time.monotonic() - started
        return self._lines[lane]

    def lane_rows(self, lane: str) -> list[str]:
        cell = f"lane={lane}"
        return [
            line
            for line in self._lane_lines(lane)
            if any(part.strip() == cell for part in line.split(" | "))
        ]

    def refused_rows(self, path: str) -> str | None:
        try:
            body = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(body, dict) or not body.get("rows"):
            return None
        rows = str(body["rows"])
        self._bodies[rows] = body
        return rows

    def path_exists(self, path: str) -> bool:
        target = Path(path)
        if not target.is_absolute():
            if self._worktree_root is None:
                # Unknowable here: answer that it exists, so the case stays open instead of re-appending.
                return True
            target = self._worktree_root / target
        return target.exists()

    def append(self, rows: str) -> bool:
        body = self._bodies.get(rows, {})
        request_id = uuid.uuid4()
        stamped = recell_request(rows, request_id)
        if stamped is None:
            return False
        try:
            request = ModelWorkLedgerAppendRequest(
                request_id=request_id,
                ledger_id=str(body.get("ledger_id") or "rolling-work-ledger"),
                rows=stamped,
                requested_by_lane=str(body.get("requested_by_lane") or "unknown"),
                requesting_host=str(body.get("requesting_host") or "unknown"),
                requested_at=datetime.now(tz=UTC),
            )
            outbox.queue_request(self._state_dir, request)
        except (OSError, ValueError):
            return False
        return True


def local_guard_ports(
    state_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    ledger_reader: ProtocolLedgerRowsReader | None = None,
) -> GuardPorts:
    """The actor's ports as the contract names them; the ledger is read through the bus reader, lazily.

    A ledger that cannot be read raises ``LedgerReadError`` from ``lane_rows`` when the actor first asks.
    """
    environ = os.environ if env is None else env
    policy = settlement_policy()
    root = environ.get(policy["worktree_root_env"], "")

    def reader_for(seconds: float) -> ProtocolLedgerRowsReader:
        return ledger_reader or SubprocessLedgerRowsReader(
            environ, timeout_seconds=seconds
        )

    ports = _LocalGuardPorts(state_dir, reader_for, Path(root) if root else None)
    return GuardPorts(
        lane_rows=ports.lane_rows,
        refused_rows=ports.refused_rows,
        path_exists=ports.path_exists,
        append=ports.append,
    )
