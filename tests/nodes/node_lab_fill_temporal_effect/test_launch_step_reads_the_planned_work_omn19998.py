# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled fill's launch step reads the work its plan step planned (OMN-19998).

The live work sources' rows exist only in the process that read them. The plan step printed a request naming them
``live-work:goal-order`` and the launch step, a second process, opened that name as a file: every scheduled pass that
got past its plan ended ``approved-work-unreadable`` and placed nothing. The two commands the schedule carries are run
here as the workflow runs them, each step's module on the other's output, with only the lane launch faked.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_effect import runtime_lab_fill_tick, tick_entry
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_launch import (
    HandlerLabFillLaunch,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_select import (
    HandlerLabFillSelect,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_tick import (
    HandlerLabFillTick,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_ledger_snapshot import (
    SNAPSHOT_NAME,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_open_claims import (
    StateTableOwnerReader,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_ticket_read_command import (
    CommandTicketFactsReader,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_lab_fill_run import (
    HandlerLabFillRun,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lab_fill_temporal import (
    build_plan,
    load_config,
)
from tests.nodes.node_lab_fill_effect.test_golden_chain_lab_fill_tick import (
    FakeBlocks,
    FakeChecks,
    FakeClock,
    FakeMerged,
    FakeRunner,
    _owners,
)
from tests.nodes.node_lab_fill_effect.test_lab_fill_select import FakeLedgerRows
from tests.nodes.node_lab_fill_effect.test_runtime_lab_fill_tick import (
    clock_at,
    write_snapshot,
    write_unit,
)

pytestmark = pytest.mark.unit


def test_the_scheduled_launch_step_places_the_planned_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = write_unit(tmp_path)
    write_snapshot(tmp_path)
    lanes = FakeRunner()
    wired: list[Any] = []
    owners: list[Any] = []

    def launch(**ports: Any) -> HandlerLabFillLaunch:
        wired.append(ports["checks"])
        return HandlerLabFillLaunch(
            approved=ports["approved"],
            merged=FakeMerged(),
            checks=FakeChecks(),
            blocks=FakeBlocks(),
            runner=lanes,
            clock=FakeClock(),
        )

    def ticker(**ports: Any) -> HandlerLabFillTick:
        owners.append(ports.pop("owners"))
        return HandlerLabFillTick(owners=_owners(), clock=FakeClock(), **ports)

    monkeypatch.setattr(runtime_lab_fill_tick, "HandlerLabFillLaunch", launch)
    monkeypatch.setattr(runtime_lab_fill_tick, "HandlerLabFillTick", ticker)

    def step(argv: tuple[str, ...], stdin: str, step_env: dict[str, str]) -> str:
        module, args = argv[2], list(argv[3:])
        out, err = io.StringIO(), io.StringIO()
        if module == tick_entry.__name__:
            code = tick_entry.main(stdin=io.StringIO(stdin), stdout=out, stderr=err)
        else:
            assert module == runtime_lab_fill_tick.__name__
            code = runtime_lab_fill_tick.main(
                args,
                environ={**env, **step_env},
                clock=clock_at(0),
                selector=HandlerLabFillSelect(FakeLedgerRows()),
                ledger_rows=FakeLedgerRows(),
                stdout=out,
                stderr=err,
            )
        assert code == 0, err.getvalue()
        return out.getvalue().strip().splitlines()[-1]

    plan = build_plan(
        load_config(),
        task_queue="queue",
        python="python",
        registry_root=str(tmp_path),
        overlay_roots=env["ONEX_SKILL_OVERLAY_ROOTS"],
    )
    result = HandlerLabFillRun(runner=step).handle(plan)

    launched = json.loads(result.launch_output)
    assert launched["outcome"] != "approved-work-unreadable", launched["detail"]
    assert launched["placed"] == len(lanes.calls) > 0
    # The launch step's ticket check reads through the command its step environment declares.
    assert isinstance(wired[0]._facts, CommandTicketFactsReader)
    # The ownership read adds every open claim of the state table to the pass's few hours of rows.
    assert isinstance(owners[0], StateTableOwnerReader)
    # The lane and the ownership reads take the bus rows of this pass, never the host's ledger file.
    handed = [list(call[1].values()) for call in lanes.calls]
    assert all(any(v.endswith(SNAPSHOT_NAME) for v in values) for values in handed)
