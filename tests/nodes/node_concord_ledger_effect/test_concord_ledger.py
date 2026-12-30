# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every made-up Concord message is recorded once on the ledger (OMN-28762)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.runtime.runtime_local import RuntimeLocal

from omnimarket.handlers.bus_binding import outbox
from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_concord_inbox import (
    ConcordUnavailableError,
)
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    ConcordListingCli,
    HandlerConcordLedger,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerRequest,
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
    NOW,
    REQUEST_ID,
    Concord,
    Ledger,
    message,
    overrides,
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
    **more: object,
) -> ModelConcordLedgerResult:
    return await HandlerConcordLedger(ledger_opener=ledger.opened).handle(
        ModelConcordLedgerRequest(mode=mode, settings=overrides(concord, **more))
    )


async def test_one_row_per_message(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)

    first = await _pass(tmp_path, concord, ledger)

    assert first.status == "ok"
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
    assert ledger.events[0].task_id == "task-7"
    assert ledger.events[1].sender == "codex:beta"
    assert ledger.events[1].recipient == "claude:alpha"
    assert ledger.events[2].thread == "m1"
    assert ledger.events[2].sent_at == NOW - timedelta(hours=2)
    assert len({e.event_id for e in ledger.events}) == 3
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

    assert second.status == "ok"
    assert second.recorded == ()
    assert (ledger.publishes, ledger.appends, len(ledger.rows())) == (3, 3, 3)
    assert set(concord.calls()) == {"messages --limit 100000 --json"}


async def test_one_row_per_message_while_the_ledger_read_lags(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    await _pass(tmp_path, concord, ledger)
    ledger.lags = True

    again = await _pass(tmp_path, concord, ledger)

    assert again.status == "ok"
    assert again.recorded == again.missing == ()
    assert len(ledger.rows()) == 3
    assert [e.message_id for e in ledger.events] == ["m1", "m2", "m3"]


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


async def test_withholds_a_login_given_to_a_command_or_said_in_prose(
    tmp_path: Path,
) -> None:
    held = "Zq" + "7mk"
    texts = [
        f"sshpass -p {held} ssh target",
        f"mysql -u root -p{held} shop",
        f"the password is {held}",
        f"set pw={held}",
    ]
    concord = Concord(tmp_path, [message(f"m{n}", t) for n, t in enumerate(texts)])
    ledger = Ledger(tmp_path)

    result = await _pass(tmp_path, concord, ledger)

    assert result.recorded == ("m0", "m1", "m2", "m3")
    assert held not in ledger.path.read_text()
    assert all(held not in e.model_dump_json() for e in ledger.events)
    assert [e.withheld_parts for e in ledger.events] == [1, 1, 1, 1]


async def _record(
    tmp_path: Path, concord: Concord, ledger: Ledger
) -> ModelConcordLedgerResult:
    return await _pass(tmp_path, concord, ledger)


async def _check(
    tmp_path: Path, concord: Concord, ledger: Ledger, **more: object
) -> ModelConcordLedgerResult:
    return await _pass(tmp_path, concord, ledger, EnumConcordLedgerMode.CHECK, **more)


async def test_names_missing_ids(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    concord = Concord(tmp_path, _THREE[:1])
    ledger = Ledger(tmp_path)
    assert (await _record(tmp_path, concord, ledger)).status == "ok"
    fresh = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
    concord.set([*_THREE, message("m4", "just sent", created_at=fresh)])
    caplog.clear()

    result = await _check(tmp_path, concord, ledger, check_min_age_seconds=300)

    assert (result.status, result.error) == ("failed", "")
    assert result.missing == ("m2", "m3")
    assert [r.getMessage() for r in caplog.records] == ["missing m2", "missing m3"]
    assert (ledger.publishes, ledger.appends) == (1, 1)


async def test_names_missing_ids_none_when_all_are_recorded(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    await _record(tmp_path, concord, ledger)

    assert (await _check(tmp_path, concord, ledger)).status == "ok"


@pytest.mark.parametrize(
    "case", ["store", "not_a_list", "a_record", "no_time", "full_limit", "ledger"]
)
async def test_names_missing_ids_or_says_it_could_not_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    await _record(tmp_path, concord, ledger)
    more: dict[str, object] = {}
    if case == "store":
        concord.rows_file.unlink()
    elif case == "not_a_list":
        concord.rows_file.write_text('{"error": "linked"}')
    elif case == "a_record":
        concord.rows_file.write_text('["m1"]')
    elif case == "no_time":
        concord.set([{k: v for k, v in _THREE[0].items() if k != "createdAt"}])
    elif case == "full_limit":
        more["list_limit"] = 3
    else:
        ledger.unreadable = True
    caplog.clear()

    result = await _check(tmp_path, concord, ledger, **more)

    assert result.status == "failed"
    assert result.error
    assert result.error in caplog.text
    assert _THREE[1]["content"] not in caplog.text.replace(
        "did not answer", ""
    ).replace("gave no answer", "")


async def test_names_missing_ids_unreached_bus_is_an_error(tmp_path: Path) -> None:
    concord = Concord(tmp_path, _THREE)

    def no_bus(_settings: object) -> Any:
        raise ConnectionError("no broker")

    result = await HandlerConcordLedger(ledger_opener=no_bus).handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.CHECK, settings=overrides(concord)
        )
    )

    assert (result.status, result.error) == (
        "failed",
        "the bus was not reached: ConnectionError",
    )


async def test_unusable_settings_are_refused() -> None:
    result = await HandlerConcordLedger().handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.CHECK, settings={"unknown_key": 1}
        )
    )

    assert result.status == "failed"
    assert result.error == "unusable settings: ValidationError"


async def test_the_node_command_exits_non_zero_on_a_failed_pass(tmp_path: Path) -> None:
    contract = files("omnimarket.nodes.node_concord_ledger_effect") / "contract.yaml"
    request = tmp_path / "request.json"
    request.write_text('{"mode": "check", "settings": {"unknown_key": 1}}')
    runtime = RuntimeLocal(
        workflow_path=Path(str(contract)),
        input_path=request,
        state_root=tmp_path / "state",
        timeout=60,
    )

    await runtime.run_async()

    assert isinstance(runtime.handler_result, ModelConcordLedgerResult)
    assert runtime.handler_result.error == "unusable settings: ValidationError"
    assert runtime.exit_code != 0


def _listing(script: str, timeout: float = 30) -> ConcordListingCli:
    return ConcordListingCli(
        (sys.executable, "-c", script),
        agent_id="concord-ledger",
        agent_kind="hermes",
        timeout=timeout,
    )


def test_the_listing_runs_as_the_configured_agent_in_the_callers_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONCORD_AGENT_ID", "someone:else")
    monkeypatch.setenv("MADE_UP_WORKSPACE", "inherited")
    script = (
        "import json, os, sys\n"
        "print(json.dumps([{'agent': os.environ['CONCORD_AGENT_ID'],"
        " 'kind': os.environ['CONCORD_AGENT_KIND'],"
        " 'mark': os.environ['MADE_UP_WORKSPACE'], 'args': sys.argv[1:]}]))"
    )

    assert _listing(script).message_list(7) == (
        {
            "agent": "concord-ledger",
            "kind": "hermes",
            "mark": "inherited",
            "args": ["messages", "--limit", "7", "--json"],
        },
    )


@pytest.mark.parametrize(
    ("script", "timeout", "named"),
    [
        ("import time; time.sleep(30)", 0.5, "TimeoutExpired"),
        ("import sys; sys.exit('no workspace here')", 30, "no workspace here"),
        ("print('not json')", 30, "message list"),
        ("print('{}')", 30, "message list"),
        ("print('[1]')", 30, "message list"),
    ],
)
def test_the_listing_names_a_command_that_gives_no_list(
    script: str, timeout: float, named: str
) -> None:
    with pytest.raises(ConcordUnavailableError, match=named):
        _listing(script, timeout).message_list(7)


@pytest.mark.parametrize(
    "stop", ["fail_publish_at", "fail_append_at", "lose_receipt_at"]
)
async def test_resumes_after_a_stop(tmp_path: Path, stop: str) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    setattr(ledger, stop, 2)

    stopped = await _record(tmp_path, concord, ledger)
    assert (stopped.status, bool(stopped.error)) == ("failed", True)
    assert stopped.missing == ("m2", "m3")
    assert [e.message_id for e in ledger.events] == ["m1"]

    resumed = await _record(tmp_path, concord, ledger)
    assert (resumed.status, resumed.recorded) == ("ok", ("m2", "m3"))

    assert [_cells(r)["concord_message"] for r in ledger.rows()] == ["m1", "m2", "m3"]
    assert [e.message_id for e in ledger.events] == ["m1", "m2", "m3"]


@pytest.mark.parametrize("lag", [False, True])
async def test_resumes_after_a_stop_at_the_pass_bound(
    tmp_path: Path, lag: bool
) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)

    first = await _pass(tmp_path, concord, ledger, max_messages_per_pass=2)

    assert first.recorded == ("m1", "m2")
    assert first.missing == ("m3",)
    ledger.lags = lag
    second = await _pass(tmp_path, concord, ledger, max_messages_per_pass=2)
    assert second.recorded == ("m3",)
    assert second.missing == ()
    assert [e.message_id for e in ledger.events] == ["m1", "m2", "m3"]
    assert len(ledger.rows()) == 3


async def test_resumes_after_a_stop_when_a_row_is_refused(tmp_path: Path) -> None:
    concord = Concord(tmp_path, [message("m1", "\x01" * 16384), message("m2", "fine")])
    ledger = Ledger(tmp_path)

    result = await _pass(tmp_path, concord, ledger)

    assert result.refused == ("m1",)
    assert result.recorded == ("m2",)
    assert result.missing == ("m1",)
    assert result.status == "failed"
    assert [e.message_id for e in ledger.events] == ["m2"]


async def test_resumes_after_a_stop_when_the_host_refuses(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE), Ledger(tmp_path)
    ledger.writer = "unknown-principal"  # the host refuses every append of this writer

    result = await _pass(tmp_path, concord, ledger)

    assert result.refused == ("m1", "m2", "m3")
    assert result.error == ""
    assert result.status == "failed"
    assert ledger.events == []


async def test_one_row_per_message_and_a_field_cannot_forge_a_cell(
    tmp_path: Path,
) -> None:
    concord = Concord(tmp_path, [message("m1", "hi", sender="lane-a | to=lane-b")])
    ledger = Ledger(tmp_path)

    await _pass(tmp_path, concord, ledger)

    (row,) = ledger.rows()
    assert " | to=" not in row


async def test_withholds_a_login_beside_half_a_character_and_goes_on(
    tmp_path: Path,
) -> None:
    """A cut emoji in one text stops neither that message nor the next."""
    concord = Concord(
        tmp_path,
        [
            message("m1", "half \ud83d and password=" + "ab\ud83dcdefgh"),
            message("m2", "next"),
        ],
    )
    ledger = Ledger(tmp_path)

    result = await HandlerConcordLedger(ledger_opener=ledger.opened).handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.RECORD, now=NOW, settings=overrides(concord)
        )
    )

    assert (result.status, result.recorded) == ("ok", ("m1", "m2"))
    assert "half \\ud83d and password=[withheld" in ledger.events[0].text
    assert "cdefgh" not in ledger.events[0].text


async def test_one_row_per_message_listed_twice(tmp_path: Path) -> None:
    concord = Concord(tmp_path, [message("m1", "once"), message("m1", "once")])
    ledger = Ledger(tmp_path)

    result = await HandlerConcordLedger(ledger_opener=ledger.opened).handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.RECORD, now=NOW, settings=overrides(concord)
        )
    )

    assert (result.listed, result.recorded) == (1, ("m1",))
    assert (len(ledger.events), len(ledger.rows())) == (1, 1)


async def test_one_row_per_message_empty_then_late(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, []), Ledger(tmp_path)
    empty = await _record(tmp_path, concord, ledger)
    assert (empty.status, empty.listed, empty.missing) == ("ok", 0, ())
    assert (ledger.appends, ledger.publishes) == (0, 0)

    concord.set([_THREE[0]])
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m1",)
    concord.set([_THREE[0], _THREE[1], _THREE[1]])
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m2",)
    assert [e.message_id for e in ledger.events] == ["m1", "m2"]
    assert len(ledger.rows()) == 2


def _pending_record(root: Path) -> Path:
    checkpoints = list(root.glob("node_concord_ledger_effect/*/pending/*.json"))
    assert len(checkpoints) == 1
    return checkpoints[0]


async def test_resumes_after_a_stop_withholds_a_login_in_pending_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh command can finish the original event even after the listing changes."""
    root = tmp_path / "state"
    monkeypatch.setenv("ONEX_STATE_DIR", str(root))
    held = "made" + "up-pass-991"
    concord = Concord(tmp_path, [message("m1", f"password={held} words")])
    ledger = Ledger(tmp_path)
    ledger.fail_publish_at = 1

    async def run(mode: EnumConcordLedgerMode) -> ModelConcordLedgerResult:
        return await HandlerConcordLedger(ledger_opener=ledger.opened).handle(
            ModelConcordLedgerRequest(
                mode=mode, settings={"concord_command": concord.command}
            )
        )

    stopped = await run(EnumConcordLedgerMode.RECORD)
    assert stopped.missing == ("m1",)
    checkpoint = _pending_record(root)
    assert held not in checkpoint.read_text()
    assert ledger.events == []
    assert len(ledger.rows()) == 1

    concord.set([])
    assert (await run(EnumConcordLedgerMode.CHECK)).status == "ok"
    assert ledger.events == []
    assert checkpoint.is_file()
    resumed = await run(EnumConcordLedgerMode.RECORD)
    assert (resumed.status, resumed.recorded) == ("ok", ("m1",))
    assert not checkpoint.exists()
    (event,) = ledger.events
    assert event.text == json.loads(_cells(ledger.rows()[0])["text"])
    assert held not in event.text
    assert event.withheld_parts == 1
    assert len(ledger.rows()) == 1


async def test_resumes_after_a_stop_preserves_a_busy_or_unreadable_outbox(
    tmp_path: Path,
) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:1]), Ledger(tmp_path)
    ledger.fail_publish_at = 1
    assert (await _record(tmp_path, concord, ledger)).status == "failed"
    checkpoint = _pending_record(tmp_path)
    saved = checkpoint.read_bytes()

    with outbox.try_hold_drain_lock(checkpoint.parent.parent) as held:
        assert held
        busy = await _record(tmp_path, concord, ledger)
        assert busy.status == "failed"
        assert "holds the outbox" in busy.error
        assert checkpoint.read_bytes() == saved

    checkpoint.write_bytes(b"broken")
    broken = await _record(tmp_path, concord, ledger)
    assert broken.status == "failed"
    assert broken.error == "Concord outbox unavailable: ValidationError"
    assert checkpoint.read_bytes() == b"broken"
    assert ledger.events == []
    checkpoint.write_bytes(saved)
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m1",)
    assert len(ledger.events) == len(ledger.rows()) == 1


@pytest.mark.parametrize("response", ["retry", "error", "wrong_id"])
async def test_resumes_after_a_stop_replaying_an_unconfirmed_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: str
) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:2]), Ledger(tmp_path)
    calls: list[ModelWorkLedgerAppendRequest] = []
    append = ledger.append

    async def retry(
        request: ModelWorkLedgerAppendRequest,
    ) -> ModelWorkLedgerAppendReceipt:
        calls.append(request)
        receipt = await append(request)
        if len(calls) == 1:
            if response == "wrong_id":
                return receipt.model_copy(update={"request_id": REQUEST_ID})
            return receipt.model_copy(
                update={"status": EnumWorkLedgerAppendStatus(response)}
            )
        return receipt

    monkeypatch.setattr(ledger, "append", retry)
    stopped = await _record(tmp_path, concord, ledger)
    assert stopped.status == "failed"
    assert stopped.error == (
        "the ledger answered another request"
        if response == "wrong_id"
        else f"the ledger answered {response}"
    )
    assert stopped.missing == ("m1", "m2")
    assert ledger.events == []
    assert len(calls) == 1

    resumed = await _record(tmp_path, concord, ledger)
    assert resumed.recorded == ("m1", "m2")
    assert calls[0] == calls[1]
    assert [e.message_id for e in ledger.events] == ["m1", "m2"]
    assert len(ledger.rows()) == 2


async def test_resumes_after_a_stop_and_a_refused_retry(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:2]), Ledger(tmp_path)
    ledger.lose_receipt_at = 1
    assert (await _record(tmp_path, concord, ledger)).status == "failed"
    writer = ledger.writer
    ledger.writer = "unknown-principal"
    refused = await _record(tmp_path, concord, ledger)
    assert refused.status == "failed"
    assert ledger.events == []

    ledger.writer = writer
    resumed = await _record(tmp_path, concord, ledger)
    assert resumed.recorded == ("m1", "m2")
    assert [e.message_id for e in ledger.events] == ["m1", "m2"]
    assert len(ledger.rows()) == 2


async def test_resumes_after_a_stop_when_the_retried_row_is_refused(
    tmp_path: Path,
) -> None:
    """A row the ledger program keeps refusing holds back no later message."""
    rows = [message("m1", "made-up refused words"), *_THREE[1:]]
    concord, ledger = Concord(tmp_path, rows), Ledger(tmp_path)
    ledger.fail_append_at = 1
    assert (await _record(tmp_path, concord, ledger)).status == "failed"

    ledger.refuses_text = "refused words"
    for expected in (("m2", "m3"), ()):
        result = await _record(tmp_path, concord, ledger)
        assert (result.status, result.refused) == ("failed", ("m1",))
        assert (result.recorded, result.missing) == (expected, ("m1",))
        assert [e.message_id for e in ledger.events] == ["m2", "m3"]

    ledger.refuses_text = None
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m1",)
    assert [e.message_id for e in ledger.events] == ["m2", "m3", "m1"]
    assert len(ledger.rows()) == 3


async def test_resumes_after_a_stop_keeps_nothing_for_a_fresh_refusal(
    tmp_path: Path,
) -> None:
    """A row refused on its first attempt is read again from the list, not kept."""
    concord = Concord(tmp_path, [message("m1", "made-up refused words")])
    ledger = Ledger(tmp_path)
    ledger.refuses_text = "refused words"
    assert (await _record(tmp_path, concord, ledger)).refused == ("m1",)

    ledger.refuses_text = None
    concord.set([])
    result = await _record(tmp_path, concord, ledger)
    assert (result.status, result.recorded) == ("ok", ())
    assert (ledger.rows(), ledger.events) == ([], [])


@pytest.mark.parametrize("other", ["workspace_root", "bus_lane", "ledger_lane"])
async def test_resumes_after_a_stop_only_in_the_same_scope(
    tmp_path: Path, other: str
) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:1]), Ledger(tmp_path)
    ledger.fail_publish_at = 1
    assert (await _record(tmp_path, concord, ledger)).status == "failed"

    concord.set([])
    independent = await _pass(tmp_path, concord, ledger, **{other: "independent"})
    assert (independent.status, independent.recorded) == ("ok", ())
    assert ledger.events == []
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m1",)
    assert len(ledger.events) == len(ledger.rows()) == 1


async def test_resumes_after_a_stop_with_unwritable_state(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:1]), Ledger(tmp_path)
    result = await _pass(tmp_path, concord, ledger, state_root=str(concord.rows_file))
    assert result.status == "failed"
    assert result.error.startswith("Concord outbox unavailable:")
    assert (ledger.publishes, ledger.appends) == (0, 0)
    assert (await _record(tmp_path, concord, ledger)).recorded == ("m1",)


async def test_one_row_per_message_refuses_zero_pass_limit(tmp_path: Path) -> None:
    concord, ledger = Concord(tmp_path, _THREE[:1]), Ledger(tmp_path)
    result = await _pass(tmp_path, concord, ledger, max_messages_per_pass=0)
    assert result.status == "failed"
    assert result.error == "unusable settings: ValidationError"
    assert (ledger.publishes, ledger.appends) == (0, 0)
