# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The append step after the second pass of OMN-28694, on the real handler and test stores only."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    PostgresLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    ModelAppendCommandResult,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreUnavailableError,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_adapter import (
    apply_setting,
    apply_unreadable_setting,
    count_setting_reads,
    replace_history_reads,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
    terminal_row,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_append import (
    Serves,
    _database,
    _in_database,
    database,
    serves,
)

__all__ = ["database", "serves"]

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


def _stamp(minute: int) -> str:
    return f"2026-12-01T10:{minute:02d}:00Z"


def _accepted(answer: Any) -> None:
    assert answer.status == "accepted", (answer.status, answer.message)


def _status_row(lane: str, run: str) -> str:
    return (
        f"{_stamp(30)} | STATUS | lane={lane} | ticket=OMN-1 | actor=script:onex-remote-lane"
        f" | model=m1 | host=h1 | run={run} | req={{req}} | probe"
    )


def _message_row(*to: str) -> str:
    return (
        f"{_stamp(40)} | MSG | from=probe | id={_stamp(40)}-probe | to={','.join(to)}"
        " | req={req} | probe"
    )


def _send(handler: Any, *rows: str) -> Any:
    request_id = uuid4()
    return handler.handle(
        ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows="\n".join(row.replace("{req}", str(request_id)) for row in rows),
            requested_by_lane="lane",
            requesting_host="lab-host",
            requested_at=datetime.now(UTC),
        ),
        writer_principal="developer",
    )


def _memory_serve(judge: Any = None) -> tuple[Any, InMemoryBusLedgerStore]:
    handler = database_serve_handler("h1", ("developer",), "operator")
    store = InMemoryBusLedgerStore()
    handler.bind_bus(store, judge or InMemoryBusLedgerJudge(), None)
    return handler, store


class _File:
    """A file ledger in memory: the runner appends, the reader reads."""

    def __init__(self, output: str = "") -> None:
        self.text, self.output = "", output

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.text += rows if rows.endswith("\n") else rows + "\n"
        return ModelAppendCommandResult(exit_code=0, stderr=self.output)

    def read_text(self) -> str:
        return self.text


def _file_serve(output: str = "") -> tuple[Any, _File]:
    ledger = _File(output)
    handler = HandlerWorkLedgerAppendEffect(
        ledger, ledger, "h1", writer_principals=("developer",)
    )
    return handler, ledger


# --- G1: a setting that cannot be read turns nothing on ----------------------------------------


def _settings_file(monkeypatch: pytest.MonkeyPatch, root: Path, text: str) -> None:
    (root / "work_ledger_serve_mode").mkdir(parents=True)
    (root / "work_ledger_serve_mode" / "overlay.yaml").write_text(text, "utf-8")
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))


def _send_unread(handler: Any, *rows: str) -> Any:
    try:
        return _send(handler, *rows)
    except NodeOverlayError as error:
        raise AssertionError(
            f"an unread setting stopped the append: {error}"
        ) from error


class _SilentStore:
    async def read_current(self, overlay_id: str) -> None:
        raise ConnectionError("no answer")


@pytest.mark.parametrize(
    "form",
    ["bad_value", "bad_value_of_another_key", "unreadable_file", "store_silent"],
)
def test_one_open_claim_per_lane_second_an_unread_setting_starts_the_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, form: str
) -> None:
    texts = {
        "bad_value": "lane_open_claims: mark\n",
        "bad_value_of_another_key": "lane_open_claims: refuse\njudge_window_hours: -1\n",
        "unreadable_file": "lane_open_claims: [\n",
        "store_silent": "{}\n",
    }
    _settings_file(monkeypatch, tmp_path / "root", texts[form])
    if form == "store_silent":
        monkeypatch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_, **__: _SilentStore(),
        )
    handler, store = _memory_serve()
    lane = new_lane()
    for run, minute in (("rlane-a-1", 0), ("rlane-a-2", 1)):
        answer = _send_unread(handler, claim_row(lane, run, _stamp(minute)))
        _accepted(answer)
        assert "setting-unread" in answer.message, answer.message
    assert "rlane-a-2" in store.text()


def test_one_open_claim_per_lane_second_the_settings_file_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _settings_file(monkeypatch, tmp_path / "root", "lane_open_claims: refuse\n")
    handler, _ = _memory_serve()
    lane = new_lane()
    first = _send(handler, claim_row(lane, "rlane-a-1", _stamp(0)))
    _accepted(first)
    assert "setting-unread" not in first.message
    second = _send(handler, claim_row(lane, "rlane-a-2", _stamp(1)))
    assert second.status == "refused", (second.status, second.message)


def test_one_open_claim_per_lane_second_an_unread_setting_on_a_file_ledger() -> None:
    handler, ledger = _file_serve()
    apply_unreadable_setting(handler)
    answer = _send_unread(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    _accepted(answer)
    assert "setting-unread" in answer.message, answer.message
    assert "rlane-a-1" in ledger.text


# --- G2: a file ledger cannot judge, and says so -----------------------------------------------


def test_one_open_claim_per_lane_second_a_file_ledger_takes_the_claim_and_says_why() -> (
    None
):
    handler, ledger = _file_serve()
    apply_setting(handler, "refuse")
    lane = new_lane()
    for run, minute in (("rlane-a-1", 0), ("rlane-a-2", 1)):
        answer = _send(handler, claim_row(lane, run, _stamp(minute)))
        _accepted(answer)
        assert "not-judged-here" in answer.message, answer.message
    assert "rlane-a-2" in ledger.text


@pytest.mark.parametrize("setting", [None, "off"])
def test_one_open_claim_per_lane_second_the_rule_off_adds_no_note(
    setting: str | None,
) -> None:
    for handler in (_file_serve()[0], _memory_serve()[0]):
        apply_setting(handler, setting)
        answer = _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
        _accepted(answer)
        for note in ("not-judged-here", "setting-unread", "rule-off", "lane-open"):
            assert note not in answer.message, answer.message


def test_one_open_claim_per_lane_second_a_long_output_keeps_the_bypass_reason() -> None:
    handler, _ = _file_serve("x" * 5000)
    apply_setting(handler, "refuse")
    answer = _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    _accepted(answer)
    assert len(answer.message) == 2000
    assert "not-judged-here" in answer.message, answer.message[-300:]


def test_one_open_claim_per_lane_second_a_long_note_keeps_the_bypass_reason() -> None:
    handler, _ = _memory_serve()
    apply_setting(handler, "off")
    ended = [f"lane-that-has-ended-some-time-ago-{n:03d}" for n in range(60)]
    for lane in ended:
        _accepted(_send(handler, claim_row(lane, "rlane-e", _stamp(0))))
        _accepted(_send(handler, terminal_row(lane, "rlane-e", _stamp(1), _stamp(0))))
    open_lane = new_lane()
    _accepted(_send(handler, claim_row(open_lane, "rlane-o", _stamp(2))))
    apply_unreadable_setting(handler)
    answer = _send(
        handler,
        _message_row(open_lane, *ended),
        claim_row(new_lane(), "rlane-a-1", _stamp(3)),
    )
    _accepted(answer)
    assert len(answer.message) == 2000
    assert "setting-unread" in answer.message, answer.message[-300:]


# --- G3: rows outside the rule ----------------------------------------------------------------


def test_one_open_claim_per_lane_second_the_runners_other_rows_are_taken(
    serves: Any,
) -> None:
    ledger, lane = serves(), new_lane()
    _accepted(ledger.send(claim_row(lane, "rlane-a-1", _stamp(0))))
    _accepted(ledger.send(_status_row(lane, "rlane-a-1")))
    _accepted(ledger.send(_status_row(lane, "rlane-a-2")))


@pytest.mark.parametrize(
    "stored",
    [{"actor": "claude:opus:session"}, {"parent_ticket": "OMN-9", "ticket": "OMN-2"}],
    ids=["another_writer", "a_child"],
)
def test_one_open_claim_per_lane_second_a_stored_claim_that_holds_nothing(
    serves: Any, stored: dict[str, str]
) -> None:
    ledger, lane = serves(), new_lane()
    _accepted(ledger.send(claim_row(lane, "rlane-a-1", _stamp(0), **stored)))
    _accepted(ledger.send(claim_row(lane, "rlane-a-2", _stamp(1))))


def test_one_open_claim_per_lane_second_a_batch_of_two_lanes(serves: Any) -> None:
    ledger = serves()
    _accepted(
        ledger.send(
            claim_row(new_lane(), "rlane-a-1", _stamp(0)),
            claim_row(new_lane(), "rlane-b-1", _stamp(0)),
        )
    )


def test_one_open_claim_per_lane_second_the_setting_is_read_only_for_an_asked_claim() -> (
    None
):
    handler, _ = _memory_serve()
    reads = count_setting_reads(handler, "refuse")
    lane = new_lane()
    for rows in (
        _status_row(lane, "rlane-a-1"),
        terminal_row(lane, "rlane-a-1", _stamp(1)),
        _message_row("lane-never-claimed"),
        claim_row(lane, "rlane-a-1", _stamp(2), parent_ticket="OMN-9"),
        claim_row(lane, "rlane-a-1", _stamp(3), host="cloud"),
        claim_row(lane, "rlane-a-1", _stamp(4), actor="claude:opus:session"),
        claim_row(lane, None, _stamp(5)),
    ):
        _accepted(_send(handler, rows))
    assert reads == []
    _accepted(
        _send(
            handler,
            claim_row(new_lane(), "rlane-b-1", _stamp(6)),
            claim_row(new_lane(), "rlane-c-1", _stamp(6)),
        )
    )
    assert len(reads) == 1


def test_one_open_claim_per_lane_second_a_judge_refusal_comes_first() -> None:
    handler, _ = _memory_serve(InMemoryBusLedgerJudge(refuse="judged-no"))
    reads = count_setting_reads(handler, "refuse")
    answer = _send(handler, claim_row(new_lane(), "rlane-a-1", _stamp(0)))
    assert (answer.status, answer.message) == ("refused", "judged-no")
    assert reads == []


# --- batch order and a later failure ----------------------------------------------------------


def test_one_open_claim_per_lane_second_the_first_refusal_is_kept_and_reading_stops(
    serves: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, first, later = serves(), new_lane(), new_lane()
    _accepted(ledger.send(claim_row(first, "rlane-a-1", _stamp(0))))
    asked: list[str] = []

    def read(lane: str, original: Any) -> Any:
        asked.append(lane)
        if lane == later:
            raise LedgerStoreUnavailableError("read is down")
        return original()

    replace_history_reads(monkeypatch, ledger.stores[0], read)
    answer = ledger.send(
        claim_row(first, "rlane-a-2", _stamp(1)),
        claim_row(later, "rlane-b-1", _stamp(1)),
    )
    assert answer.status == "refused", (answer.status, answer.message)
    assert "run=rlane-a-1" in answer.message, answer.message
    assert later not in asked


def test_one_open_claim_per_lane_second_the_first_of_two_refusals(serves: Any) -> None:
    ledger, first, later = serves(), new_lane(), new_lane()
    _accepted(ledger.send(claim_row(first, "rlane-a-1", _stamp(0))))
    _accepted(ledger.send(claim_row(later, "rlane-b-1", _stamp(0))))
    answer = ledger.send(
        claim_row(first, "rlane-a-2", _stamp(1)),
        claim_row(later, "rlane-b-2", _stamp(1)),
    )
    assert answer.status == "refused", (answer.status, answer.message)
    assert "run=rlane-a-1" in answer.message
    assert "rlane-b-1" not in answer.message


# --- the message names the claim that is open -------------------------------------------------


@pytest.mark.parametrize("newer", ["closed", "child"])
def test_one_open_claim_per_lane_second_names_the_open_claim_of_a_shared_run(
    serves: Any, newer: str
) -> None:
    ledger, lane = serves("off"), new_lane()
    _accepted(ledger.send(claim_row(lane, "rlane-a-1", _stamp(0), host="h1")))
    extra: dict[str, str] = (
        {"parent_ticket": "OMN-9", "ticket": "OMN-2"} if newer == "child" else {}
    )
    _accepted(ledger.send(claim_row(lane, "rlane-a-1", _stamp(5), host="h9", **extra)))
    if newer == "closed":
        _accepted(ledger.send(terminal_row(lane, "rlane-a-1", _stamp(6), _stamp(5))))
    for serve in ledger.serves:
        apply_setting(serve, "refuse")
    answer = ledger.send(claim_row(lane, "rlane-a-2", _stamp(7)))
    assert answer.status == "refused", (answer.status, answer.message)
    assert f"run=rlane-a-1 host=h1 at={_stamp(0)}" in answer.message, answer.message
    assert "h9" not in answer.message, answer.message


# --- history order: rows without a sequence (test database only) -------------------------------


@pytest.fixture
def numbered_and_not(request: pytest.FixtureRequest) -> Iterator[Serves]:
    """Two serves on a test database whose rows the test places itself."""
    admin = request.getfixturevalue("database")
    name = f"olc_{uuid4().hex[:12]}"
    asyncio.run(_database(admin, name))
    try:
        yield Serves("postgres", "refuse", _in_database(admin, name))
    finally:
        asyncio.run(_database(admin, name, drop=True))


def _place(ledger: Serves, *rows: tuple[int | None, str]) -> None:
    store: PostgresLedgerStore = ledger.stores[0]
    store.place([(seq, row.replace("{req}", str(uuid4()))) for seq, row in rows])


def _ask(ledger: Serves, lane: str) -> Any:
    return ledger.send(claim_row(lane, "rlane-new", _stamp(50)))


def _refused_unread(answer: Any) -> None:
    assert answer.status == "refused", (answer.status, answer.message)
    assert "lane-open-unread" in answer.message, answer.message


def _refused_open(answer: Any) -> None:
    assert answer.status == "refused", (answer.status, answer.message)
    assert "lane-open" in answer.message, answer.message
    assert "lane-open-unread" not in answer.message, answer.message


def test_one_open_claim_per_lane_second_two_tied_claims_are_both_proven(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (None, claim_row(lane, "rlane-a-1", _stamp(0), host="h7")),
        (None, claim_row(lane, "rlane-a-2", _stamp(0), host="h8")),
    )
    answer = _ask(ledger, lane)
    _refused_open(answer)
    for run, host in (("rlane-a-1", "h7"), ("rlane-a-2", "h8")):
        assert f"run={run} host={host} at={_stamp(0)}" in answer.message


def test_one_open_claim_per_lane_second_an_unproven_claim_is_not_named(
    numbered_and_not: Serves,
) -> None:
    """A later close takes the newest of two tied claims; which one stays open is not known."""
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (None, claim_row(lane, "rlane-a-1", _stamp(0), host="h7")),
        (None, claim_row(lane, "rlane-a-2", _stamp(0), host="h8")),
        (1, terminal_row(lane, None, _stamp(1))),
    )
    answer = _ask(ledger, lane)
    _refused_open(answer)
    assert "h7" not in answer.message, answer.message
    assert "h8" not in answer.message, answer.message


@pytest.mark.parametrize("closes", [None, "stamp"], ids=["newest", "named_stamp"])
def test_one_open_claim_per_lane_second_a_tie_that_decides_is_refused_as_unread(
    numbered_and_not: Serves, closes: str | None
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (None, claim_row(lane, "rlane-a-1", _stamp(0))),
        (
            None,
            terminal_row(lane, "rlane-a-1", _stamp(0), _stamp(0) if closes else None),
        ),
    )
    _refused_unread(_ask(ledger, lane))


def test_one_open_claim_per_lane_second_a_tie_that_decides_nothing_lets_through(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    other = "claude:opus:session"
    _place(
        ledger,
        (None, claim_row(lane, "rlane-a-1", _stamp(0))),
        (None, terminal_row(lane, "rlane-a-1", _stamp(1), _stamp(0))),
        (None, claim_row(lane, "s-1", _stamp(2), actor=other, host="h2")),
        (None, claim_row(lane, "s-2", _stamp(2), actor=other, host="h3")),
    )
    _accepted(_ask(ledger, lane))


def test_one_open_claim_per_lane_second_tied_old_rows_then_a_numbered_open_claim(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (None, claim_row(lane, "rlane-a-1", _stamp(0))),
        (None, terminal_row(lane, "rlane-a-1", _stamp(0), _stamp(0))),
        (1, claim_row(lane, "rlane-a-9", _stamp(2), host="h7")),
    )
    answer = _ask(ledger, lane)
    _refused_open(answer)
    assert f"run=rlane-a-9 host=h7 at={_stamp(2)}" in answer.message, answer.message


def test_one_open_claim_per_lane_second_numbers_decide_equal_stamps(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, claim_row(lane, "rlane-a-1", _stamp(0))),
        (2, terminal_row(lane, "rlane-a-1", _stamp(0), _stamp(0))),
        (3, claim_row(lane, "rlane-a-2", _stamp(0), host="h7")),
    )
    answer = _ask(ledger, lane)
    _refused_open(answer)
    assert "run=rlane-a-2 host=h7" in answer.message, answer.message
    assert "rlane-a-1" not in answer.message, answer.message


def test_one_open_claim_per_lane_second_a_row_without_a_number_stands_first(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, claim_row(lane, "rlane-a-1", _stamp(0))),
        (None, terminal_row(lane, "rlane-a-1", _stamp(5), _stamp(0))),
    )
    answer = _ask(ledger, lane)
    _refused_open(answer)
    assert "run=rlane-a-1" in answer.message, answer.message


def test_one_open_claim_per_lane_second_the_history_read_gives_typed_facts(
    numbered_and_not: Serves,
) -> None:
    ledger, lane = numbered_and_not, new_lane()
    _place(
        ledger,
        (1, claim_row(lane, "rlane-a-1", _stamp(0))),
        (None, claim_row(lane, "rlane-a-0", _stamp(3))),
    )
    store: Any = ledger.stores[0]
    facts = store.lane_history((lane,))
    assert [f.ledger_seq for f in facts] == [1, None]
    assert [f.db_time for f in facts] == [
        datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 1, 10, 3, tzinfo=UTC),
    ]
    assert "".join(f.text + "\n" for f in facts) == ledger.serves[0]._recipient_rows(
        EnumLedgerAppendMode.BUS, (lane,)
    )


def test_one_open_claim_per_lane_second_the_memory_store_gives_typed_facts() -> None:
    handler, store = _memory_serve()
    apply_setting(handler, "off")
    lane = new_lane()
    _accepted(_send(handler, claim_row(lane, "rlane-a-1", _stamp(0))))
    _accepted(_send(handler, terminal_row(lane, "rlane-a-1", _stamp(1), _stamp(0))))
    typed: Any = store
    facts = typed.lane_history((lane,))
    assert [f.ledger_seq for f in facts] == [1, 2]
    assert "".join(f.text + "\n" for f in facts) == handler._recipient_rows(
        EnumLedgerAppendMode.BUS, (lane,)
    )


# --- the recipient reader, which shares the store's lane_history ----------------------------------


def _recipient_answers(ledger: Serves, ended: str, open_lane: str) -> None:
    refused = ledger.send(_message_row(ended))
    assert refused.status == "refused", (refused.status, refused.message)
    assert f"msg-recipients-ended -- every recipient has ended: {ended} ended" in (
        refused.message
    )
    mixed = ledger.send(_message_row(open_lane, ended))
    _accepted(mixed)
    assert mixed.message.startswith(f"ended recipients: {ended} ended"), mixed.message
    for to in (open_lane, "lane-never-claimed"):
        plain = ledger.send(_message_row(to))
        _accepted(plain)
        assert "ended" not in plain.message, plain.message


def test_one_open_claim_per_lane_second_the_recipient_reader_answers_as_before(
    serves: Any,
) -> None:
    ledger, ended, open_lane = serves("off"), new_lane(), new_lane()
    _accepted(ledger.send(claim_row(ended, "rlane-e", _stamp(0))))
    _accepted(ledger.send(terminal_row(ended, "rlane-e", _stamp(1), _stamp(0))))
    _accepted(ledger.send(claim_row(open_lane, "rlane-o", _stamp(2))))
    _recipient_answers(ledger, ended, open_lane)


def test_one_open_claim_per_lane_second_the_recipient_reader_on_unnumbered_rows(
    numbered_and_not: Serves,
) -> None:
    ledger, ended, open_lane = numbered_and_not, new_lane(), new_lane()
    _place(
        ledger,
        (None, terminal_row(ended, "rlane-e", _stamp(1), _stamp(0))),
        (None, claim_row(ended, "rlane-e", _stamp(0))),
        (None, claim_row(open_lane, "rlane-o", _stamp(2))),
    )
    _recipient_answers(ledger, ended, open_lane)
