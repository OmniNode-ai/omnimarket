# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivered list against the one the job was given, at the hand-over (OMN-28584).

Every work record row below is invented. The stored rows are answered by the real query node over
its in-memory reader, which leaves both order fields out, as the lab's ticket read does.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.work_ledger_text import ledger_row_stamp
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

from .test_handover_check import (
    FIXTURE,
    PYTEST,
    _contract,
    _policy,
    _repo,
    _Store,
    _Ticket,
)

pytestmark = pytest.mark.unit

ITEM = "contracts/OMN-1.yaml:delivers-differs:"
LANE = "job-alpha"
PARENT = "boss-alpha"
HOST = "host-one"
JOB_LOGIN = "login-job-host"
PARENT_LOGIN = "login-boss-host"
REQ = "11111111-2222-3333-4444-555555555555"
T_CLAIM = "2026-12-20T10:00:00Z"
T_LATER = "2026-12-20T10:05:00Z"
T_LAST = "2026-12-20T10:09:00Z"
TWO = ("AC1: the file holds the value", "AC2: the second behaviour")
NOTE = "authorised list not read"
_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _both_bound(delivers: str) -> str:
    """The fixture with both of its criteria bound, delivering ``delivers``."""
    text = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    second = (
        '  - id: "dod-fixture-second"\n    description: "the second"\n'
        '    source: "manual"\n    binds_ac: ["AC2"]\n    checks:\n'
        '      - check_type: "test_passes"\n'
        f'        check_value: "{PYTEST} tests/test_value.py -q"\n'
        '        cwd: "."\n'
    )
    return text.replace('["AC1", "AC2"]', delivers) + second


def _claim(
    delivers: str | None = "AC1",
    *,
    stamp: str = T_CLAIM,
    lane: str = LANE,
    req: str = REQ,
    run: str = "run-1",
    parent: str | None = PARENT,
    stored: bool = False,
    ticket: str = "OMN-1",
) -> str:
    cells = [f"lane={lane}", f"ticket={ticket}", f"host={HOST}", f"run={run}"]
    if stored:
        cells.insert(0, f"principal={JOB_LOGIN}")
    if parent:
        cells.append(f"parent={parent}")
    if delivers is not None:
        cells.append(f"delivers={delivers}")
    cells.append(f"req={req}")
    if stored:
        cells.append("via=bus:elsewhere")
    return " | ".join([stamp, "CLAIM", *cells, "a job"])


def _approval(
    delivers: str,
    *,
    stamp: str = T_LATER,
    sender: str = PARENT,
    login: str = PARENT_LOGIN,
    to: str = LANE,
    req: str = "approval-1",
) -> str:
    return (
        f"{stamp} | MSG | from={sender} | principal={login} | to={to} | ticket=OMN-1 "
        f"| delivers={delivers} | req={req} | the list for this job"
    )


class _Stored:
    """The bus call replaced: the real query node answers from the given stored rows."""

    def __init__(
        self,
        rows: list[str],
        *,
        login: str = JOB_LOGIN,
        fail: str = "",
        ordered: bool = False,
        truncated: bool = False,
    ) -> None:
        self.rows = rows
        self.login = login
        self.fail = fail
        self.ordered = ordered
        self.truncated = truncated
        self.asked: list[ModelWorkLedgerQueryRequest] = []

    def __call__(
        self, request: ModelWorkLedgerQueryRequest, **_: Any
    ) -> tuple[ModelWorkLedgerQueryResult, str]:
        self.asked.append(request)
        if self.fail:
            raise TimeoutError(self.fail)
        reader = InMemoryWorkLedgerQueryReader()
        for index, row in enumerate(self.rows):
            assert reader.ingest({"raw_row": row, "row_id": f"row-{index}"})
        # The query reads its contract's default window back from now, so now follows the rows.
        now = max(map(ledger_row_stamp, self.rows), default=_NOW) + timedelta(hours=1)
        result = HandlerWorkLedgerQuery(reader=reader, now=lambda: now).handle(request)
        assert result.error is None, result.error
        if self.ordered:
            numbered = tuple(
                row.model_copy(update={"ledger_seq": self.rows.index(row.raw_row) + 1})
                for row in result.rows
            )
            result = result.model_copy(update={"rows": numbered})
        if self.truncated:
            result = result.model_copy(update={"truncated": True})
        return result, self.login


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored: _Stored,
    *,
    contract: str | None = None,
    ticket: _Ticket | None = None,
    base_files: dict[str, str] | None = None,
    lane: str | None = LANE,
) -> ModelRsdHandoverCheckResult:
    """One hand-over check of a job its launcher named ``lane``."""
    root = _repo(
        tmp_path,
        contract=None if base_files else contract or _contract(),
        base_files=base_files,
    )
    if lane is None:
        monkeypatch.delenv("ONEX_LANE", raising=False)
    else:
        monkeypatch.setenv("ONEX_LANE", lane)
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", HOST)
    request = build_request("OMN-1", str(root), "origin/dev", _policy(), _Store())
    reader = ticket or _Ticket()
    monkeypatch.setattr(handler_module, "BusTicketReader", lambda **_: reader)
    monkeypatch.setattr(handler_module, "read_job_rows", stored, raising=False)
    return HandlerRsdHandoverCheck().handle(request)


def _stops(result: ModelRsdHandoverCheckResult, missing: str) -> None:
    assert result.line == f"RSD-HANDOVER NOT-READY item={ITEM}missing={missing}", result


def _also(result: ModelRsdHandoverCheckResult) -> list[str]:
    return [n for n in result.notes if n.startswith("also delivers")]


def _ready(result: ModelRsdHandoverCheckResult, note: str = "") -> None:
    assert result.line == "RSD-HANDOVER READY", result
    assert _also(result) == [], result.notes
    said = [n for n in result.notes if NOTE in n or "approval" in n or "labels" in n]
    if note:
        assert any(note in n for n in said), result.notes
    else:
        assert said == [], result.notes


def test_delivers_differs_names_a_missing_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1,AC2", stored=True)])
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")
    assert "AC2" in result.tail
    [asked] = stored.asked
    assert asked.ticket == "OMN-1"


def test_delivers_differs_names_an_added_label_and_does_not_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True)]),
        contract=_contract(delivers='["AC1", "AC7"]'),
    )

    assert result.line == "RSD-HANDOVER READY", result
    assert _also(result) == ["also delivers AC7, not given to this job"], result.notes


def test_delivers_differs_stops_the_missing_label_and_names_the_extra_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, monkeypatch, _Stored([_claim("AC2", stored=True)]))

    _stops(result, "AC2")
    assert _also(result) == ["also delivers AC1, not given to this job"], result.notes


@pytest.mark.parametrize("cut", [False, True], ids=["complete", "cut-off"])
def test_delivers_differs_the_line_names_the_job_that_holds_an_extra_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    stored = _Stored(
        [
            _claim("AC1", stored=True),
            _claim("ac-07", stored=True, lane="job-beta", req="peer"),
        ],
        truncated=cut,
    )
    result = _run(
        tmp_path,
        monkeypatch,
        stored,
        contract=_contract(delivers='["AC1", "AC7", "AC8"]'),
    )

    assert result.line == "RSD-HANDOVER READY", result
    assert _also(result) == [
        "also delivers AC7, AC8, not given to this job; AC7 is on the CLAIM of job-beta"
    ], result.notes


def test_delivers_differs_a_missing_label_another_job_holds_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [
            _claim("AC1,AC2", stored=True),
            _claim("AC2", stored=True, lane="job-beta", req="peer"),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")


def test_delivers_differs_stops_another_label_of_the_same_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True)]),
        contract=_contract(delivers='["ac-02"]'),
        ticket=_Ticket(*TWO),
    )

    _stops(result, "AC1")


def test_delivers_differs_takes_ac_01_for_ac1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True)]),
        contract=_contract(delivers='["ac-01"]'),
    )

    _ready(result)


@pytest.mark.parametrize("order", [1, -1], ids=["as-written", "reversed"])
def test_delivers_differs_the_newest_of_two_claims_of_this_job_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: int
) -> None:
    claims = [
        _claim("AC1", stored=True, req="first", run="run-0"),
        _claim("AC1,AC2", stored=True, stamp=T_LATER),
    ]
    result = _run(tmp_path, monkeypatch, _Stored(claims[::order]))

    _stops(result, "AC2")


def test_delivers_differs_is_silent_on_the_same_set_in_another_order_and_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("ac-1, AC2", stored=True)]),
        contract=_both_bound('["AC2", "AC1", "ac-2"]'),
        ticket=_Ticket(*TWO),
    )

    _ready(result)


def _no_list(shape: str) -> str:
    """The fixture with an empty delivers list, or none, and no pinned criteria."""
    text = _contract(delivers="[]").replace("evidence_requirements", "x_unpinned")
    if shape == "absent":
        text = text.replace("delivers: []\n", "")
        assert "delivers:" not in text
    return text


@pytest.mark.parametrize("shape", ["empty", "absent"])
def test_delivers_differs_an_empty_or_absent_list_means_every_live_criterion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True)]),
        contract=_no_list(shape),
        ticket=_Ticket("AC1: the file holds the value"),
    )

    assert "delivers-differs" not in result.line, result
    assert _also(result) == [], result.notes


@pytest.mark.parametrize("shape", ["empty", "absent"])
def test_delivers_differs_an_empty_or_absent_list_stops_a_label_the_ticket_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True)]),
        contract=_no_list(shape),
        ticket=_Ticket("AC2: the second behaviour"),
    )

    _stops(result, "AC1")
    assert _also(result) == ["also delivers AC2, not given to this job"], result.notes


def test_delivers_differs_is_judged_for_a_contract_unchanged_since_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1,AC2", stored=True)]),
        base_files={"contracts/OMN-1.yaml": _contract()},
        ticket=_Ticket(*TWO),
    )

    _stops(result, "AC2")


def test_delivers_differs_an_unread_ticket_gives_a_note_and_keeps_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1,AC2", stored=True)]),
        contract=_contract(delivers="[]"),
        ticket=_Ticket(reason="the bus is away"),
    )

    # The verdict is the one criteria drift gave an unread ticket before this comparison.
    assert result.verdict.value == "CANNOT-CHECK", result
    assert "delivers-differs" not in result.line
    assert any("ticket labels not read" in note for note in result.notes), result


def test_delivers_differs_judges_an_explicit_list_with_the_ticket_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1,AC2", stored=True)]),
        ticket=_Ticket(reason="the bus is away"),
    )

    _stops(result, "AC2")


def test_delivers_differs_stops_an_appended_label_that_is_not_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1", stored=True), _approval("AC1,AC9")])
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC9")


def test_delivers_differs_a_stated_reason_excuses_no_missing_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reasoned = _contract() + "\n# AC2 was left out for a reason\n"
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1,AC2", stored=True)]),
        contract=reasoned,
    )

    _stops(result, "AC2")


def test_delivers_differs_takes_a_real_incoming_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1,AC2", stored=True), _approval("AC1")])
    result = _run(tmp_path, monkeypatch, stored)

    assert result.line == "RSD-HANDOVER READY", result
    assert any("approval" in note for note in result.notes), result.notes


def test_delivers_differs_the_last_approval_replaces_the_list_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [
            _claim("AC1", stored=True),
            _approval("AC1,AC2"),
            _approval("AC1,AC3", stamp=T_LAST, req="approval-2"),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC3")


@pytest.mark.parametrize(
    "row",
    [
        _approval("AC1,AC2", sender=LANE, login=JOB_LOGIN),
        _approval("AC1,AC2", sender="third-lane"),
        _approval("AC1,AC2", to="another-job"),
        _approval("AC1,AC2", stamp="2026-12-20T09:00:00Z"),
    ],
    ids=["written-by-the-job", "third-lane", "to-another", "before-the-claim"],
)
def test_delivers_differs_ignores_a_row_that_is_no_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: str
) -> None:
    stored = _Stored([_claim("AC1", stored=True), row])
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result)


@pytest.mark.parametrize(
    "login", [JOB_LOGIN, ""], ids=["job-host-login", "no-login-read"]
)
def test_delivers_differs_does_not_judge_an_approval_it_cannot_tell_from_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, login: str
) -> None:
    stored = _Stored(
        [
            _claim("AC1", stored=True),
            _approval("AC2", login=login or PARENT_LOGIN),
        ],
        login=login and JOB_LOGIN,
    )
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result, "not verifiable")


def test_delivers_differs_unread_rows_give_a_note_and_no_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, monkeypatch, _Stored([], fail="no answer"))

    _ready(result, "approvals not read")


def test_delivers_differs_a_cut_off_answer_that_holds_the_claim_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1,AC2", stored=True)], truncated=True)
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")


def test_delivers_differs_a_cut_off_answer_without_the_claim_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC2", stored=True, lane="job-beta")], truncated=True)
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result, "no stored CLAIM")


@pytest.mark.parametrize(
    ("rows", "kwargs", "note"),
    [
        ([_claim(None, stored=True)], {}, "no delivers cell"),
        ([], {}, "no stored CLAIM"),
        ([_claim("AC2", stored=True, lane="job-beta")], {}, "no stored CLAIM"),
        (
            [
                _claim("AC2", stored=True),
                _claim("AC3", stored=True, req="other-attempt", run="run-2"),
            ],
            {},
            "ambiguous",
        ),
        ([_claim("AC2", stored=True)], {"lane": None}, "no lane name"),
    ],
    ids=["no-cell", "no-row", "other-lane-only", "two-in-one-second", "no-lane"],
)
def test_delivers_differs_an_unread_list_is_noted_and_never_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[str],
    kwargs: dict[str, Any],
    note: str,
) -> None:
    result = _run(tmp_path, monkeypatch, _Stored(rows), **kwargs)

    _ready(result, note)
    assert any(NOTE in n for n in result.notes), result.notes


def test_delivers_differs_an_approval_in_the_claims_second_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1", stored=True), _approval("AC2", stamp=T_CLAIM)])
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result, "order indeterminate")


def test_delivers_differs_two_approvals_in_one_second_are_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [
            _claim("AC1", stored=True),
            _approval("AC2"),
            _approval("AC3", req="approval-2"),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result, "order indeterminate")


@pytest.mark.parametrize("flip", [False, True], ids=["as-written", "swapped"])
def test_delivers_differs_order_fields_decide_one_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flip: bool
) -> None:
    approvals = [
        _approval("AC1,AC2", stamp=T_CLAIM),
        _approval("AC1,AC3", stamp=T_CLAIM, req="approval-2"),
    ]
    if flip:
        approvals.reverse()
    stored = _Stored([_claim("AC1", stored=True), *approvals], ordered=True)
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2" if flip else "AC3")


def test_delivers_differs_reads_the_jobs_own_claim_among_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [
            _claim(
                "AC3",
                stored=True,
                req="older-run",
                run="run-0",
                stamp="2026-12-19T10:00:00Z",
            ),
            _claim("AC1", stored=True),
            _claim(
                "AC2", stored=True, lane="job-beta", req="other-lane", stamp=T_LATER
            ),
        ]
    )
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result)


def test_delivers_differs_reads_the_claim_the_launcher_really_generates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launched job finds its CLAIM with the lane name the launcher itself set."""
    from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_scripted_transport import (
        ModelScriptedTransportScript,
    )
    from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
        DONE_MESSAGE,
        Rig,
        request,
        settings,
        stream_result,
    )

    script = ModelScriptedTransportScript(
        exit_polls=1, log_lines=(stream_result(DONE_MESSAGE),)
    )
    launch = tmp_path / "launch"
    launch.mkdir()
    rig = Rig(launch, script, cfg=settings())
    sent: dict[str, Any] = {}
    for name in ("start_engine_detached",):
        real = getattr(rig.transport, name)

        def keep(asked: Any, *, name: str = name, real: Any = real) -> Any:
            sent[name] = asked
            return real(asked)

        monkeypatch.setattr(rig.transport, name, keep)
    rig.orchestrator.run(
        request(
            ticket="OMN-1",
            brief="do the job\nproves: AC1, AC2\n",
            ledger_path=str(rig.ledger_path),
        )
    )
    environment = dict(sent["start_engine_detached"].environment)
    assert environment["ONEX_LANE"] == "floor-alpha-a1"
    [claim] = rig.ledger_rows("CLAIM")
    assert "delivers=AC1,AC2" in claim

    root = _repo(tmp_path, contract=_contract())
    monkeypatch.setenv("ONEX_LANE", environment["ONEX_LANE"])
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME", raising=False)
    stored = _Stored([claim])
    monkeypatch.setattr(handler_module, "BusTicketReader", lambda **_: _Ticket())
    monkeypatch.setattr(handler_module, "read_job_rows", stored, raising=False)
    built = build_request("OMN-1", str(root), "origin/dev", _policy(), _Store())
    result = HandlerRsdHandoverCheck().handle(
        built.model_copy(update={"correlation_id": uuid.uuid4()})
    )

    _stops(result, "AC2")


def test_delivers_differs_ignores_an_approval_before_the_claim_in_ledger_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [_approval("AC1,AC2", stamp=T_CLAIM), _claim("AC1", stored=True)],
        ordered=True,
    )
    result = _run(tmp_path, monkeypatch, stored)

    _ready(result)
