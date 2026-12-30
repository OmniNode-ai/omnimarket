# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivered list against the one the job was given, at the hand-over (OMN-28584).

Every work record row below is invented. The stored rows are answered by the real query node over
its in-memory reader, which leaves both order fields out, as the lab's ticket read does.
"""

from __future__ import annotations

import re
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
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    build_request,
    main,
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
    _git,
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
    pr: str | None = None,
) -> str:
    cells = [f"lane={lane}", f"ticket={ticket}", f"host={HOST}", f"run={run}"]
    if stored:
        cells.insert(0, f"principal={JOB_LOGIN}")
    if parent:
        cells.append(f"parent={parent}")
    if delivers is not None:
        cells.append(f"delivers={delivers}")
    if pr is not None:
        cells.append(f"pr={pr}")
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
    origin: str = "",
    own: str = "",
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
    if origin:
        _git(root, "remote", "set-url", "origin", origin)
    request = build_request("OMN-1", str(root), "origin/dev", _policy(), _Store())
    if own:
        request = request.model_copy(update={"own_pull_request": own})
    reader = ticket or _Ticket()
    monkeypatch.setattr(handler_module, "BusTicketReader", lambda **_: reader)
    monkeypatch.setattr(handler_module, "read_job_rows", stored, raising=False)
    return HandlerRsdHandoverCheck().handle(request)


def _stops(result: ModelRsdHandoverCheckResult, missing: str) -> None:
    assert (
        result.line
        == f"RSD-HANDOVER NOT-READY item={ITEM}missing={missing} owed=not-selected"
    ), result


def _also(result: ModelRsdHandoverCheckResult) -> list[str]:
    return [n for n in result.notes if n.startswith("also delivers")]


def _ready(result: ModelRsdHandoverCheckResult, note: str = "") -> None:
    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert _also(result) == [], result.notes
    said = [n for n in result.notes if NOTE in n or "approval" in n or "labels" in n]
    if note:
        assert any(note in n for n in said), result.notes
    else:
        assert said == [], result.notes


def _unread(result: ModelRsdHandoverCheckResult, what: str) -> None:
    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result.line
    assert what in result.why, result.why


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

    assert result.line == "RSD-HANDOVER READY owed=0", result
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

    assert result.line == "RSD-HANDOVER READY owed=0", result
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

    assert result.line == "RSD-HANDOVER READY owed=0", result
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

    if login:
        _ready(result, "not verifiable")
    else:
        _unread(result, "broker login")


def test_delivers_differs_unread_rows_cannot_be_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, monkeypatch, _Stored([], fail="no answer"))

    _unread(result, "approvals not read")


def test_delivers_differs_a_cut_off_answer_that_holds_the_claim_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1,AC2", stored=True)], truncated=True)
    result = _run(tmp_path, monkeypatch, stored)

    _stops(result, "AC2")


def test_delivers_differs_a_cut_off_answer_without_the_claim_cannot_be_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC2", stored=True, lane="job-beta")], truncated=True)
    result = _run(tmp_path, monkeypatch, stored)

    _unread(result, "cut off before this job's CLAIM")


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


def test_delivers_differs_reads_a_claim_in_the_launch_scripts_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cells a launch script writes: actor, model, a priced sentence, then delivers."""
    claim = (
        f"{T_CLAIM} | CLAIM | lane={LANE} | principal={JOB_LOGIN} | ticket=OMN-1 "
        "| actor=script:launcher | model=a-model | est ~3 lane-hours; displaces a lane; (OMN-1) "
        f"| host={HOST} | run=run-1 | parent={PARENT} | arm=rsd | delivers=AC1,AC2 | req={REQ} "
        "| via=bus:elsewhere | lane started by a script"
    )
    result = _run(tmp_path, monkeypatch, _Stored([claim]))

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


# --- a given label the contract names in delivered_by -----------------------------

ORIGIN = "https://github.com/OmniNode-ai/omnimarket.git"
OTHER = "OmniNode-ai/omnimarket#7"
OWN = "omnimarket#9"
THREE = (*TWO, "AC3: the third behaviour")


def _entries(*pairs: tuple[str, str], extra: str = "") -> str:
    """A ``delivered_by`` block of one item, the labels and changes as written."""
    return "    delivered_by:\n" + "".join(
        f'      - label: "{label}"\n        change: "{change}"\n{extra}'
        for label, change in pairs
    )


def _claimed_elsewhere(
    block: str, *, delivers: str = '["AC1"]', third: bool = False, tail: str = ""
) -> str:
    """The fixture with both criteria, delivering ``delivers``, its item carrying ``block``."""
    text = FIXTURE.read_text(encoding="utf-8").replace("@PYTEST@", PYTEST)
    text = text.replace('["AC1", "AC2"]', delivers)
    if third:
        text = text.replace(
            'behaviour"\n',
            'behaviour"\n      - id: "AC3"\n'
            '        statement: "AC3: the third behaviour"\n',
            1,
        )
    return text.replace('binds_ac: ["AC1"]\n', 'binds_ac: ["AC1"]\n' + block) + tail


def _job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contract: str,
    *,
    given: str = "AC1,AC2",
    pr: str | None = OWN,
    own: str = "",
    origin: str = ORIGIN,
) -> ModelRsdHandoverCheckResult:
    return _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim(given, stored=True, pr=pr)]),
        contract=contract,
        ticket=_Ticket(*THREE) if "AC3:" in contract else _Ticket(*TWO),
        origin=origin,
        own=own,
    )


def _passes_naming(result: ModelRsdHandoverCheckResult, *clauses: str) -> None:
    assert result.line == "; ".join(("RSD-HANDOVER READY", *clauses)) + " owed=0", (
        result
    )
    assert re.search(r"\bdelivered\b|merged", result.line) is None


def _says(label: str, *changes: str) -> str:
    return f"{label} absent from delivers; delivered_by {', '.join(changes)}"


@pytest.mark.parametrize(
    ("label", "change", "shown"),
    [
        ("AC2", OTHER, OTHER),
        ("AC-02", "omnimarket#7", OTHER),
        ("AC2", "OmniNode-ai/omnibase_infra#9", "OmniNode-ai/omnibase_infra#9"),
        ("AC2", "other-owner/omnimarket#9", "other-owner/omnimarket#9"),
    ],
    ids=[
        "other-pr",
        "other-spelling-bare-repo",
        "other-repo-same-number",
        "other-owner",
    ],
)
def test_delivers_differs_delivered_by_passes_and_the_line_names_the_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    change: str,
    shown: str,
) -> None:
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(_entries((label, change))))

    _passes_naming(result, _says("AC2", shown))


@pytest.mark.parametrize(
    "change",
    ["OmniNode-ai/omnimarket#9", "omninode-AI/OmniMarket#9", "omnimarket#9"],
    ids=["own", "own-other-capitals", "own-bare-repo"],
)
def test_delivers_differs_delivered_by_naming_this_pull_request_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(_entries(("AC2", change))))

    _stops(result, "AC2")
    assert "this change's own pull request" in result.tail


def test_delivers_differs_delivered_by_two_changes_are_both_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = _entries(("AC2", OTHER), ("AC2", "OmniNode-ai/omnimarket#8"))
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(block))

    _passes_naming(result, _says("AC2", OTHER, "OmniNode-ai/omnimarket#8"))


def test_delivers_differs_delivered_by_a_true_entry_beside_a_self_reference_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = _entries(("AC2", OWN), ("AC2", OTHER))
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(block))

    _passes_naming(result, _says("AC2", OTHER))


@pytest.mark.parametrize(
    ("block", "said"),
    [
        (_entries(("AC2", "nonsense")), "nonsense"),
        (_entries(("", OTHER)), "label"),
        (_entries(("AC3", OTHER)), ""),
        (_entries(("AC2", OTHER), extra="        note: x\n"), "note"),
    ],
    ids=["malformed-change", "empty-label", "other-label", "unexpected-field"],
)
def test_delivers_differs_delivered_by_an_entry_that_does_not_count_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, block: str, said: str
) -> None:
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(block))

    _stops(result, "AC2")
    assert said in result.tail


def test_delivers_differs_delivered_by_the_stop_gives_the_lines_to_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(""))

    _stops(result, "AC2")
    assert (
        "    delivered_by:\n      - label: AC2\n        change: <owner>/<repo>#<n>"
        in result.tail
    )


def test_delivers_differs_delivered_by_only_the_valid_change_beside_a_malformed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = _entries(("AC2", "nonsense"), ("AC2", OTHER))
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(block))

    _passes_naming(result, _says("AC2", OTHER))


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"pr": None}, "own pull request not named"),
        ({"pr": "omnimarket#9,omnimarket#10"}, "own pull request not named"),
        ({"pr": "omnibase_infra#9"}, "own pull request not named"),
        ({"origin": ""}, "origin repository not read"),
    ],
    ids=["no-pr-cell", "two-numbers", "other-repo-only", "origin-a-path"],
)
def test_delivers_differs_delivered_by_not_judged_is_said_and_never_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, Any],
    why: str,
) -> None:
    result = _job(
        tmp_path, monkeypatch, _claimed_elsewhere(_entries(("AC2", OTHER))), **kwargs
    )

    assert result.line.startswith(
        f"RSD-HANDOVER READY; AC2 absent from delivers; not judged: {why}"
    ), result
    if why.startswith("own"):
        assert "pr= cell" in result.line
        assert "--pr" in result.line


def test_delivers_differs_delivered_by_another_repo_counts_with_no_own_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = _entries(("AC2", "OmniNode-ai/omnibase_infra#9"))
    result = _job(tmp_path, monkeypatch, _claimed_elsewhere(block), pr=None)

    _passes_naming(result, _says("AC2", "OmniNode-ai/omnibase_infra#9"))


def test_delivers_differs_delivered_by_reads_this_repos_number_from_many(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _job(
        tmp_path,
        monkeypatch,
        _claimed_elsewhere(_entries(("AC2", OWN))),
        pr="omnibase_infra#5,omnimarket#9",
    )

    _stops(result, "AC2")


@pytest.mark.parametrize(
    ("change", "stops"),
    [("OmniNode-ai/omnimarket#7", False), (OWN, True)],
    ids=["claim-number-counts", "explicit-number-stops"],
)
def test_delivers_differs_delivered_by_the_callers_pr_wins_over_the_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, stops: bool
) -> None:
    result = _job(
        tmp_path,
        monkeypatch,
        _claimed_elsewhere(_entries(("AC2", change))),
        pr="omnimarket#7",
        own=OWN,
    )

    if stops:
        _stops(result, "AC2")
    else:
        _passes_naming(result, _says("AC2", OTHER))


@pytest.mark.parametrize(
    "argv", [[], ["--pr", "omnimarket#9"]], ids=["claim-pr-cell", "pr-option"]
)
def test_delivers_differs_delivered_by_a_self_reference_through_the_program(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    root = _repo(tmp_path, contract=_claimed_elsewhere(_entries(("AC2", OWN))))
    _git(root, "remote", "set-url", "origin", ORIGIN)
    monkeypatch.setenv("ONEX_LANE", LANE)
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", HOST)
    cell = None if argv else OWN
    stored = _Stored([_claim("AC1,AC2", stored=True, pr=cell)])
    monkeypatch.setattr(handler_module, "read_job_rows", stored, raising=False)
    monkeypatch.setattr(handler_module, "BusTicketReader", lambda **_: _Ticket(*TWO))

    code = main(
        ["--ticket", "OMN-1", "--worktree", str(root), "--base", "origin/dev", *argv]
    )

    assert code == 1
    assert (
        capsys.readouterr()
        .out.rstrip()
        .endswith(f"{ITEM}missing=AC2 owed=not-selected")
    )


def test_delivers_differs_delivered_by_not_judged_beside_a_missing_label_still_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = _claimed_elsewhere(_entries(("AC2", OTHER)), third=True)
    result = _job(tmp_path, monkeypatch, contract, given="AC1,AC2,AC3", pr=None)

    _stops(result, "AC3")
    assert any("AC2 absent from delivers; not judged" in n for n in result.notes)


RETIRE = """  - id: "dod-fixture-retire"
    description: "withdraws a claim"
    source: "manual"
    supersedes_ac_binding:
      - item: "dod-fixture-value"
        label: "@LABEL@"
        reason_kind: "no_longer_applicable"
        reason: "the claim moved to another change"
        retired_by: "lane=job-beta"
        retired_at: "2026-12-20T10:00:00Z"
    checks:
      - check_type: "test_passes"
        check_value: "@PYTEST@ tests/test_value.py -q"
        cwd: "."
""".replace("@PYTEST@", PYTEST)


def test_delivers_differs_delivered_by_under_a_retired_pair_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One retired and one live label on one item: only the retired one stops."""
    contract = _claimed_elsewhere(
        _entries(("AC2", OTHER), ("AC3", OTHER)),
        third=True,
        tail=RETIRE.replace("@LABEL@", "AC2"),
    ).replace('binds_ac: ["AC1"]', 'binds_ac: ["AC1", "AC2"]')
    result = _job(tmp_path, monkeypatch, contract, given="AC1,AC2,AC3")

    _stops(result, "AC2")


def test_delivers_differs_delivered_by_only_claim_cannot_be_retired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retirement of a delivered_by-only claim is refused; a truly retired pair counts no more."""
    second = RETIRE.split("supersedes_ac_binding:\n", 1)[1].split("    checks:", 1)[0]
    tail = RETIRE.replace("@LABEL@", "AC2").replace(
        "    checks:", second.replace("@LABEL@", "AC3") + "    checks:"
    )
    contract = _claimed_elsewhere(
        _entries(("AC2", OTHER), ("AC3", OTHER)), third=True, tail=tail
    ).replace('binds_ac: ["AC1"]', 'binds_ac: ["AC1", "AC3"]')
    result = _job(tmp_path, monkeypatch, contract, given="AC1,AC2,AC3")

    _stops(result, "AC3")
    assert _says("AC2", OTHER) in result.notes


def test_delivers_differs_delivered_by_beside_delivers_is_noted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = _entries(("AC2", OTHER))
    result = _job(
        tmp_path,
        monkeypatch,
        _claimed_elsewhere(block, delivers='["AC1", "AC2"]'),
    )

    assert any(
        n == f"AC2 is in delivers and has delivered_by {OTHER}; delivers counts"
        for n in result.notes
    ), result.notes
    assert "absent from delivers" not in result.line


@pytest.mark.parametrize(
    ("delivers", "given", "missing"),
    [('["AC-03a"]', "AC3a", ""), ('["AC3A"]', "AC3a", "AC3a")],
    ids=["same-spelling", "not-the-same"],
)
def test_delivers_differs_compares_in_the_closing_gates_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    delivers: str,
    given: str,
    missing: str,
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim(given, stored=True)]),
        contract=_contract(delivers=delivers),
    )

    if missing:
        _stops(result, missing)
    else:
        assert "delivers-differs" not in result.line, result
        assert _also(result) == [], result.notes


@pytest.mark.parametrize(
    "delivers",
    ["[AC1, null]", '[""]', '["AC1", "AC1"]', "[AC-03a, AC3a]", "null", '"AC1"'],
    ids=["mixed", "empty-label", "double", "canonical-double", "null", "text"],
)
def test_delivers_differs_a_malformed_list_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivers: str
) -> None:
    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC2", stored=True)]),
        contract=_contract(delivers=delivers),
    )

    assert "delivers-differs" not in result.line, result
    assert any(n.startswith("delivers not judged: ") for n in result.notes), (
        result.notes
    )


# --- a ticket with many rows (OMN-28559) -------------------------------------------------------


def _peer_rows(count: int, *, to: str = "job-beta") -> list[str]:
    """``count`` long MSG rows on the ticket, together well over one answer's byte bound."""
    text = "word " * 800
    return [
        f"{T_LATER} | MSG | from=job-gamma | to={to} | ticket=OMN-1 | req=m-{n} | {text}"
        for n in range(count)
    ]


def test_handover_uncompleted_read_of_approvals_on_a_ticket_with_many_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored([_claim("AC1", stored=True), *_peer_rows(400)])

    result = _run(tmp_path, monkeypatch, stored)

    _ready(result)
    [asked] = stored.asked
    assert (asked.ticket, asked.term) == ("OMN-1", LANE)


def test_handover_uncompleted_read_of_approvals_names_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One row that names the job and is larger than an answer cannot be read in parts either.
    huge = _peer_rows(1, to=LANE)[0] + " " + "x" * 1_000_000
    stored = _Stored([_claim("AC1", stored=True), huge])

    result = _run(tmp_path, monkeypatch, stored)

    _unread(result, "approvals not read (answer_too_large)")


def test_handover_uncompleted_read_of_approvals_keeps_a_spaced_list_of_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _Stored(
        [
            _claim("AC2", stored=True),
            _approval("AC1", to=f"job-beta, {LANE}"),
            *_peer_rows(400),
        ]
    )

    result = _run(tmp_path, monkeypatch, stored)

    _ready(result, "delivers list taken from the parent lane's last approval")


def test_handover_uncompleted_read_of_other_jobs_claims_is_said_beside_an_extra_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _NoSecondAnswer(_Stored):
        def __call__(
            self, request: ModelWorkLedgerQueryRequest, **kwargs: Any
        ) -> tuple[ModelWorkLedgerQueryResult, str]:
            if request.term is None:
                raise TimeoutError("no answer")
            return super().__call__(request, **kwargs)

    result = _run(
        tmp_path,
        monkeypatch,
        _NoSecondAnswer([_claim("AC1", stored=True)]),
        contract=_contract(delivers='["AC1", "AC7"]'),
    )

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert _also(result) == [
        "also delivers AC7, not given to this job; the CLAIMs of other jobs were not read"
    ], result.notes


def test_handover_uncompleted_read_of_other_jobs_claims_still_names_the_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The ticket's other rows are far over one answer; its CLAIMs alone are not.
    stored = _Stored(
        [
            _claim("AC1", stored=True),
            _claim("AC7", stored=True, lane="job-beta", req="peer"),
            *_peer_rows(400),
        ]
    )

    result = _run(
        tmp_path, monkeypatch, stored, contract=_contract(delivers='["AC1", "AC7"]')
    )

    assert _also(result) == [
        "also delivers AC7, not given to this job; AC7 is on the CLAIM of job-beta"
    ], result.notes


def test_handover_uncompleted_read_of_other_jobs_claims_refused_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "word " * 800
    peers = [
        _claim("AC7", stored=True, lane=f"job-{n}", req=f"peer-{n}") + " " + text
        for n in range(400)
    ]

    result = _run(
        tmp_path,
        monkeypatch,
        _Stored([_claim("AC1", stored=True), *peers]),
        contract=_contract(delivers='["AC1", "AC7"]'),
    )

    assert result.line == "RSD-HANDOVER READY owed=0", result
    assert _also(result) == [
        "also delivers AC7, not given to this job; the CLAIMs of other jobs were not read"
    ], result.notes
