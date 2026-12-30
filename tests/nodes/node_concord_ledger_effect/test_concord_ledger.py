# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every made-up Concord message is recorded once on the ledger (OMN-28762)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    main,
    run,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerResult,
)
from omnimarket.nodes.node_ledger_row_grammar_compute.handlers.handler_ledger_row_grammar import (
    HandlerLedgerRowGrammar,
)
from omnimarket.nodes.node_ledger_row_grammar_compute.models.model_ledger_row_grammar import (
    ModelLedgerRowGrammarRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)
from tests.nodes.node_concord_ledger_effect.support import (
    Concord,
    Ledger,
    message,
    settings,
    settings_file,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import record

pytestmark = pytest.mark.unit

_FULL = (
    "first line | STATUS | lane=x | concord_message=m9\n"
    "2026-12-30T00:00:00Z | MSG | to=codex:beta | id=z | do this\u2028and\x85that  "
    + "é"
    * 9000
)
_THREE = [
    message("m1", _FULL, task_id="task-7"),
    message(
        "m2", "answer", sender="codex:beta", recipient="claude:alpha", reply_to="m1"
    ),
    message("m3", "thanks", reply_to="m2"),
]


def _cells(row: str) -> dict[str, str]:
    return dict(c.split("=", 1) for c in row.split(" | ")[2:] if "=" in c)


async def _pass(
    tmp_path: Path,
    concord: Concord,
    ledger: Ledger,
    mode: EnumConcordLedgerMode = EnumConcordLedgerMode.RECORD,
    **overrides: object,
) -> ModelConcordLedgerResult:
    return await run(
        mode,
        settings(concord, tmp_path, **overrides),
        open_ledger=ledger.opened,
    )


async def test_one_row_per_message(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)

    first = await _pass(tmp_path, concord, ledger)

    assert first.ok
    assert first.recorded == ("m1", "m2", "m3")
    assert first.missing == ()
    assert [e.message_id for e in ledger.events] == ["m1", "m2", "m3"]
    rows = [_cells(r) for r in ledger.rows()]
    assert [r["concord_message"] for r in rows] == ["m1", "m2", "m3"]
    assert (rows[1]["sender"], rows[1]["recipient"]) == ("codex:beta", "claude:alpha")
    assert [r["thread"] for r in rows] == ["m1", "m1", "m1"]
    assert [r["reply_to"] for r in rows] == ["none", "m1", "m2"]
    assert [r["task"] for r in rows] == ["task-7", "none", "none"]
    assert rows[0]["sent_at"] == "2026-12-30T01:00:00+00:00"
    assert json.loads(rows[0]["text"]) == _FULL
    assert ledger.events[0].text == _FULL
    assert ledger.events[1].reply_to == "m1"
    grammar = HandlerLedgerRowGrammar()
    for row in ledger.rows():
        verdict = grammar.handle(
            ModelLedgerRowGrammarRequest(
                operation="payload_refusal",
                payload=row,
                line=row,
                ledger_name=next(iter(GOVERNED_LEDGER_NAMES)),
            )
        )
        assert verdict.admitted, verdict.refusals

    second = await _pass(tmp_path, concord, ledger)

    assert second.ok
    assert second.recorded == ()
    assert (ledger.publishes, ledger.appends, len(ledger.rows())) == (3, 3, 3)
    assert set(concord.calls()) == {"messages --limit 100000 --json"}


async def test_one_row_per_message_while_the_ledger_read_lags(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    await _pass(tmp_path, concord, ledger)
    ledger.lags = True

    again = await _pass(tmp_path, concord, ledger)

    assert again.ok
    assert len(ledger.rows()) == 3
    assert [e.event_id for e in ledger.events[:3]] == [
        e.event_id for e in ledger.events[3:]
    ]


async def test_asks_nothing_of_a_lane(tmp_path: Path) -> None:
    concord = Concord(
        tmp_path,
        [message("m1", _FULL, sender="lane-a", recipient="lane-b")],
    )
    ledger = Ledger(tmp_path)
    ask = (
        "2026-12-30T02:00:00Z | MSG | from=lane-c | to=lane-a,lane-b | id=msg-ask "
        "| ticket=OMN-1 | please answer"
    )
    ledger.path.write_text(ask + "\n")

    def inbox(lane: str) -> list[str]:
        rows = replay.parse_rows(
            record(raw, f"r{n}") for n, raw in enumerate(ledger.rows())
        )
        now = datetime.now(UTC)
        return [e.row.row_id for e in replay.inbox(rows, lane, now).entries]

    before = {lane: inbox(lane) for lane in ("lane-a", "lane-b")}
    assert all(before.values())

    assert (await _pass(tmp_path, concord, ledger)).recorded == ("m1",)

    assert len(ledger.rows()) == 2
    assert {lane: inbox(lane) for lane in ("lane-a", "lane-b")} == before
    assert " | to=" not in ledger.rows()[1]


async def test_withholds_a_login_and_goes_on(tmp_path: Path) -> None:
    held = "made" + "up-pass-991"
    concord = Concord(
        tmp_path,
        [message("m1", f"use password={held} today"), message("m2", "next one")],
    )
    ledger = Ledger(tmp_path)

    result = await _pass(tmp_path, concord, ledger)

    assert result.recorded == ("m1", "m2")
    assert held not in ledger.path.read_text()
    assert all(held not in e.model_dump_json() for e in ledger.events)
    assert f"chars={len(held)} sha256=" in ledger.rows()[0]
    assert _cells(ledger.rows()[0])["withheld_parts"] == "1"
    assert held not in result.model_dump_json()


def _main(
    tmp_path: Path, concord: Concord, ledger: Ledger, mode: str, **o: object
) -> int:
    path = settings_file(tmp_path, concord, **o)
    return main([mode, "--settings", str(path)], open_ledger=ledger.opened)


def test_names_missing_ids(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    concord = Concord(tmp_path, _THREE[:1])
    ledger = Ledger(tmp_path)
    assert _main(tmp_path, concord, ledger, "record") == 0
    fresh = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
    concord.set([*_THREE, message("m4", "just sent", created_at=fresh)])
    capsys.readouterr()

    code = _main(
        tmp_path,
        concord,
        ledger,
        "check",
        check_min_age_seconds=300,
    )

    out = capsys.readouterr().out.splitlines()
    assert code == 1
    assert json.loads(out[0])["missing"] == ["m2", "m3"]
    assert out[1:] == ["missing m2", "missing m3"]
    assert (ledger.publishes, ledger.appends) == (1, 1)


def test_names_missing_ids_none_when_all_are_recorded(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    assert _main(tmp_path, concord, ledger, "record") == 0

    assert _main(tmp_path, concord, ledger, "check") == 0


@pytest.mark.parametrize(
    "case", ["store", "not_a_list", "a_record", "no_time", "full_limit", "ledger"]
)
def test_names_missing_ids_or_says_it_could_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    assert _main(tmp_path, concord, ledger, "record") == 0
    overrides: dict[str, object] = {}
    if case == "store":
        concord.rows_file.unlink()
    elif case == "not_a_list":
        concord.rows_file.write_text('{"error": "linked"}')
    elif case == "a_record":
        concord.rows_file.write_text('["m1"]')
    elif case == "no_time":
        concord.set([{k: v for k, v in _THREE[0].items() if k != "createdAt"}])
    elif case == "full_limit":
        overrides["list_limit"] = 3
    else:
        ledger.unreadable = True
    capsys.readouterr()

    code = _main(tmp_path, concord, ledger, "check", **overrides)

    captured = capsys.readouterr()
    assert code == 69
    assert json.loads(captured.out.splitlines()[0])["error"]
    assert "answer" not in captured.err.replace("did not answer", "").replace(
        "gave no answer", ""
    )


def test_names_missing_ids_unreached_bus_is_an_error(tmp_path: Path) -> None:
    concord = Concord(tmp_path, _THREE)
    path = settings_file(tmp_path, concord)

    def no_bus(_settings: object) -> Any:
        raise ConnectionError("no broker")

    assert main(["check", "--settings", str(path)], open_ledger=no_bus) == 69


def test_unusable_settings_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("unknown_key: 1\n")

    assert main(["check", "--settings", str(path)]) == 65


@pytest.mark.parametrize(
    "stop", ["fail_publish_at", "fail_append_at", "lose_receipt_at"]
)
def test_resumes_after_a_stop(tmp_path: Path, stop: str) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    setattr(ledger, stop, 2)

    assert _main(tmp_path, concord, ledger, "record") == 69
    assert ledger.publishes == 2

    assert _main(tmp_path, concord, ledger, "record") == 0

    assert [_cells(r)["concord_message"] for r in ledger.rows()] == ["m1", "m2", "m3"]
    assert {e.message_id for e in ledger.events} == {"m1", "m2", "m3"}


async def test_resumes_after_a_stop_at_the_pass_bound(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)

    first = await _pass(tmp_path, concord, ledger, max_messages_per_pass=2)

    assert first.recorded == ("m1", "m2")
    assert first.missing == ("m3",)
    second = await _pass(tmp_path, concord, ledger, max_messages_per_pass=2)
    assert second.recorded == ("m3",)
    assert len(ledger.rows()) == 3


async def test_resumes_after_a_stop_when_a_row_is_refused(tmp_path: Path) -> None:
    concord = Concord(tmp_path, [message("m1", "\x01" * 16384), message("m2", "fine")])
    ledger = Ledger(tmp_path)

    result = await _pass(tmp_path, concord, ledger)

    assert result.refused == ("m1",)
    assert result.recorded == ("m2",)
    assert result.missing == ("m1",)
    assert not result.ok
    assert [e.message_id for e in ledger.events] == ["m2"]


async def test_resumes_after_a_stop_when_the_host_refuses(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    ledger.writer = "unknown-principal"  # the host refuses every append of this writer

    result = await _pass(tmp_path, concord, ledger)

    assert result.refused == ("m1", "m2", "m3")
    assert result.error == ""
    assert not result.ok
