# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done write gives each verifier check the limit the write node declares (OMN-26927).

The write node runs the verifier as a subprocess of its own process. The limit a
deployment sets for that process was sized for another verifier member and is
shorter than the one the hosted evidence job gives the same check, so a ticket
whose proof passed there was refused at the Done write.

These tests go from the node's own handler factory through its Linear adapter,
the real Done-write guard and a real subprocess, which reports the limit the
verifier's own reader resolves.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from omnibase_infra.handlers import done_write_receipt_guard as guard_module

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
)
from omnimarket.nodes.node_create_ticket.handlers import handler_create_ticket
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    HandlerCreateTicket,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers import (
    handler_linear_ticket_write as writer_module,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[3]
_INHERITED_LIMIT_S = "120"
_SEEN_ENV = "OMN26927_SEEN_LIMIT_FILE"
_REPORT_LIMIT = (
    "import os, pathlib;"
    "from omnimarket.nodes.node_dod_verify.services.evidence_collector"
    " import _check_timeout_s;"
    f"pathlib.Path(os.environ['{_SEEN_ENV}']).write_text(str(_check_timeout_s()));"
    "print('{}')"
)


def _declared_limit_s() -> float:
    contract = (
        _REPO_ROOT
        / "src/omnimarket/nodes/node_linear_ticket_write_effect/contract.yaml"
    )
    declared = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return float(declared["timeouts"]["done_write_check_timeout_seconds"])


@pytest.fixture
def seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A writer process that inherited a shorter limit, and where the verifier reports its own."""
    report = tmp_path / "limit"
    monkeypatch.setenv("DOD_VERIFY_CHECK_TIMEOUT_S", _INHERITED_LIMIT_S)
    # Inherited by the verifier only if the writer keeps the rest of its environment.
    monkeypatch.setenv(_SEEN_ENV, str(report))
    monkeypatch.setattr(
        guard_module,
        "dod_verify_argv",
        lambda _ticket, **_: [sys.executable, "-c", _REPORT_LIMIT],
    )
    monkeypatch.setattr(
        HandlerCreateTicket, "_linear_api_key", lambda _self: "test-key"
    )
    return report


def _core() -> Any:
    return HandlerLinearTicketWriteEffect()._factory("lane-a")


def _assert_declared_limit(report: Path) -> None:
    got = float(report.read_text(encoding="utf-8"))
    assert got > float(_INHERITED_LIMIT_S)
    assert got == _declared_limit_s()


def _verify(tracker: Any) -> None:
    asyncio.run(
        tracker._done_write_guard.decide(
            ticket_id="OMN-1", description="## Acceptance Criteria\n- **AC1**: x\n"
        )
    )


def test_a_done_write_verifier_gets_the_declared_check_limit(seen: Path) -> None:
    _verify(_core()._get_tracker())

    _assert_declared_limit(seen)


def test_a_guarded_done_write_verifier_gets_the_same_limit(
    seen: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guarded Done builds its own adapter, which runs the verifier by itself."""
    core = _core()
    match = handler_create_ticket.EnumExpectedMatch.MATCH
    issue = {"description": "body", "assignee": {"name": "owner"}}
    built: list[Any] = []

    def move(issue_id: str, state_id: str, *, tracker: Any) -> None:
        built.append(tracker)
        raise guard_module.DoneWriteRefusedError("OMN-1", SimpleNamespace(reason="x"))

    monkeypatch.setattr(core, "_judged_read", lambda *_, **__: (match, issue, None))
    monkeypatch.setattr(core, "_assignee_refusal", lambda *_: None)
    monkeypatch.setattr(core, "_guarded_target", lambda *_: ("done-id", ""))
    monkeypatch.setattr(core, "_guarded_history", lambda *_, **__: [])
    monkeypatch.setattr(core, "_move_issue", move)

    with pytest.raises(guard_module.DoneWriteRefusedError):
        core._transition_guarded(
            ModelCreateTicketRequest(
                operation=EnumTicketOperation.TRANSITION,
                ticket_id="OMN-1",
                state="Done",
            ),
            SimpleNamespace(issue_id="issue-1", state_id="open-id", assignee_id=""),
            "guard",
        )
    _verify(built[0])

    _assert_declared_limit(seen)


def test_the_writers_runner_keeps_the_guards_ticket_folder_and_whole_run_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[object, ...]] = []

    async def run(
        ticket_id: str, cwd: str, timeout: float, **_: object
    ) -> tuple[None, int, str]:
        asked.append((ticket_id, cwd, timeout))
        return None, -1, "not run"

    monkeypatch.setattr(writer_module, "run_dod_verify_command", run)

    asyncio.run(writer_module._done_write_guard()._run_dod_verify("OMN-1", "/c", 7.5))

    assert asked == [("OMN-1", "/c", 7.5)]


def test_the_declared_limit_covers_the_hosted_job_and_fits_the_verifier_run() -> None:
    """A check the hosted evidence job admits fits the Done write, inside its whole-run bound."""
    caller = yaml.safe_load(
        (_REPO_ROOT / ".github/workflows/call-repo-evidence-gate.yml").read_text(
            encoding="utf-8"
        )
    )
    hosted = [
        float(job["with"]["check-timeout-seconds"])
        for job in caller["jobs"].values()
        if "check-timeout-seconds" in job.get("with", {})
    ]

    assert hosted
    assert max(hosted) <= _declared_limit_s()
    assert _declared_limit_s() < guard_module.DEFAULT_DOD_VERIFY_TIMEOUT_SECONDS
