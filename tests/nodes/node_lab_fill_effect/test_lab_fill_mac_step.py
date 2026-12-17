# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mac-bound ledger append from the send step: one row per mac-bound brief, deduplicated by queue id (OMN-23277).

When the send gate returns the mac-bound verdict the launch handler still skips the lane, but now also appends
exactly one ledger row through the appender port. The row carries the queue id, the mac terms, and a deterministic
request_id so a resend of the same item is answered DUPLICATE by the ledger host.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import pytest

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_launch import (
    HandlerLabFillLaunch,
)
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_send import (
    HandlerLabFillSend,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_send import (
    ModelLabFillSendRequest,
)
from omnimarket.nodes.node_lab_fill_plan_compute.models import ModelLabFillDispatchItem
from omnimarket.nodes.node_lab_fill_plan_compute.models.model_lab_fill_lane_render import (
    ModelLabFillLaneRenderRequest,
    ModelLabFillRenderConfig,
)

from .fakes import (
    START,
    FakeApproved,
    FakeBlocks,
    FakeChecks,
    FakeClock,
    FakeMerged,
    FakeRunner,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Local FakeAppender: records requests, returns ACCEPTED first time per request_id, DUPLICATE after.
# ---------------------------------------------------------------------------


@dataclass
class _FakeAppender:
    """Records every append request; ACCEPTED on first sight of a request_id, DUPLICATE thereafter."""

    sent: list[ModelWorkLedgerAppendRequest] = field(default_factory=list)
    _seen_ids: set[str] = field(default_factory=set)
    raises: Exception | None = None
    return_none: bool = False

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        self.sent.append(request)
        if self.raises is not None:
            raise self.raises
        if self.return_none:
            return None
        rid = str(request.request_id)
        status = (
            EnumWorkLedgerAppendStatus.DUPLICATE
            if rid in self._seen_ids
            else EnumWorkLedgerAppendStatus.ACCEPTED
        )
        self._seen_ids.add(rid)
        return ModelWorkLedgerAppendReceipt(
            request_id=UUID(rid),
            status=status,
            exit_code=0,
            message=status.value,
            ledger_lines=[41] if status is EnumWorkLedgerAppendStatus.ACCEPTED else [],
            ledger_host="ledger",
            duration_ms=3,
        )


# ---------------------------------------------------------------------------
# Helpers copied from the exemplar test, with host="" and pinned=False.
# ---------------------------------------------------------------------------


def _request(
    tmp_path: Path,
    *,
    kind: str = "ticket",
    title: str = "the ticket title",
    host: str = "",
    pinned: bool = False,
    host_reach: dict[str, tuple[str, ...]] | None = None,
    item_id: str = "row-1",
) -> ModelLabFillSendRequest:
    item = ModelLabFillDispatchItem(
        lane="lab-fill-omn9-x",
        kind=kind,
        id=item_id,
        ticket="OMN-9",
        pr="",
        repo="repo_a",
        ref="main",
        title=title,
        updated_at="2026-11-09T00:00:00Z",
        host=host,
        pinned=pinned,
        engine="sonnet",
        route="ROUTE: band=B3 score=10",
    )
    config = ModelLabFillRenderConfig(
        pillar="landing",
        parent_lane="lab-fill",
        parent_ticket="OMN-23277",
        run_key="2026-11-09",
        authority_ruling="2026-10-10T04:08:23Z",
        authority_lane="ruling-idle-lab-9f8a",
    )
    return ModelLabFillSendRequest(
        render=ModelLabFillLaneRenderRequest(item=item, config=config),
        brief_dir=str(tmp_path),
        ledger_path="/l",
        window_end_epoch_s=int(START) + 400,
        host_reach=host_reach or {},
    )


def _sender(
    runner: FakeRunner,
    merged: FakeMerged | None = None,
    appender: _FakeAppender | None = None,
) -> HandlerLabFillSend:
    return HandlerLabFillSend(
        HandlerLabFillLaunch(
            checks=FakeChecks(),
            approved=FakeApproved(),
            blocks=FakeBlocks(),
            runner=runner,
            clock=FakeClock(),
            merged=merged if merged is not None else FakeMerged(),
            appender=appender if appender is not None else _FakeAppender(),
        )
    )


# ---------------------------------------------------------------------------
# Helpers for inspecting the ledger row
# ---------------------------------------------------------------------------

_ROW_SHA_RE = re.compile(r"brief-sha=([0-9a-f]{12})")


def _row_field(row_text: str, key: str) -> str:
    """Extract the value of a pipe-delimited field from the ledger row."""
    for cell in row_text.split(" | "):
        if cell.startswith(f"{key}="):
            return cell[len(key) + 1 :]
    return ""


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_mac_bound_send_writes_one_ledger_row(tmp_path: Path) -> None:
    """A mac-bound brief appends exactly one row with the expected fields and skips the lane."""
    runner = FakeRunner()
    appender = _FakeAppender()
    result = _sender(runner, appender=appender).handle(
        _request(tmp_path, title="install the unit with launchctl")
    )
    assert result.skipped == "mac-bound"
    assert result.detached is False
    assert runner.calls == []
    assert len(appender.sent) == 1
    row = appender.sent[0].rows
    assert row.endswith("\n")
    assert "kind=mac-step" in row
    assert "step=row-1" in row
    assert "ticket=OMN-9" in row
    assert "repo=repo_a" in row
    assert "terms=launchctl" in row
    assert _ROW_SHA_RE.search(row) is not None
    # The STATUS type appears as the second cell (after the timestamp).
    cells = row.rstrip("\n").split(" | ")
    assert cells[1] == "STATUS"
    # The TASK text from the brief appears in the last cell.
    assert "install the unit with launchctl" in cells[-1]


def test_same_mac_bound_item_twice_yields_duplicate(tmp_path: Path) -> None:
    """Sending the same mac-bound item twice sends two appends with the same request_id; second is DUPLICATE."""
    runner = FakeRunner()
    appender = _FakeAppender()
    sender = _sender(runner, appender=appender)
    req = _request(tmp_path, title="install the unit with launchctl")
    r1 = sender.handle(req)
    r2 = sender.handle(req)
    assert r1.skipped == "mac-bound"
    assert r2.skipped == "mac-bound"
    assert len(appender.sent) == 2
    assert appender.sent[0].request_id == appender.sent[1].request_id


def test_plain_brief_appends_nothing_and_detaches(tmp_path: Path) -> None:
    """A brief that is not mac-bound appends nothing and detaches normally."""
    runner = FakeRunner()
    appender = _FakeAppender()
    result = _sender(runner, appender=appender).handle(
        _request(tmp_path, title="fix the widget")
    )
    assert result.detached is True
    assert result.skipped == ""
    assert appender.sent == []


def test_different_queue_id_gives_different_request_id(tmp_path: Path) -> None:
    """Two items with different queue ids produce different request_ids."""
    runner = FakeRunner()
    appender = _FakeAppender()
    sender = _sender(runner, appender=appender)
    sender.handle(_request(tmp_path, title="install with launchctl", item_id="row-1"))
    sender.handle(_request(tmp_path, title="install with launchctl", item_id="row-2"))
    assert len(appender.sent) == 2
    assert appender.sent[0].request_id != appender.sent[1].request_id


@pytest.mark.parametrize("mode", ["raises", "returns_none"])
def test_appender_failure_does_not_change_skip_result(
    tmp_path: Path, mode: str
) -> None:
    """An appender that raises OSError or returns None leaves result.skipped == 'mac-bound'."""
    runner = FakeRunner()
    if mode == "raises":
        appender = _FakeAppender(raises=OSError("ledger down"))
    else:
        appender = _FakeAppender(return_none=True)
    result = _sender(runner, appender=appender).handle(
        _request(tmp_path, title="install with launchctl")
    )
    assert result.skipped == "mac-bound"
    assert result.detached is False
    assert runner.calls == []


def test_merged_ticket_skip_appends_nothing(tmp_path: Path) -> None:
    """A merged-ticket skip (implementation-merged) appends nothing to the ledger."""
    runner = FakeRunner()
    appender = _FakeAppender()
    merged = FakeMerged(by_ticket={"OMN-9": ["omnimarket#5400"]})
    result = _sender(runner, merged=merged, appender=appender).handle(
        _request(tmp_path, title="install with launchctl")
    )
    assert result.skipped == "implementation-merged"
    assert result.detached is False
    assert appender.sent == []


def test_written_row_is_read_back_as_an_open_step_until_a_claim_takes_it(
    tmp_path: Path,
) -> None:
    """The seam: the row the send gate writes is the row the open-step node reads."""
    from omnimarket.models.mac_step.model_mac_step import ModelMacStepRequest
    from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
        HandlerMacStep,
    )

    appender = _FakeAppender()
    _sender(FakeRunner(), appender=appender).handle(
        _request(tmp_path, title="install the unit with launchctl")
    )
    row = appender.sent[0].rows.rstrip("\n")
    written_at = row.split(" | ")[0]
    now = "2099-01-01T00:00:00Z"

    open_result = HandlerMacStep().handle(
        ModelMacStepRequest(ledger_lines=(row,), now=now)
    )
    assert [s.step_id for s in open_result.open_steps] == ["row-1"]
    step = open_result.open_steps[0]
    assert (step.ticket, step.repo, step.terms) == ("OMN-9", "repo_a", ("launchctl",))
    assert "install the unit with launchctl" in step.text
    assert step.stale is True

    claim = f"{written_at} | CLAIM | lane=wf-1 | ticket=OMN-9 | item=mac-step:row-1"
    taken = HandlerMacStep().handle(
        ModelMacStepRequest(ledger_lines=(row, claim), now=now)
    )
    assert taken.open_steps == ()
