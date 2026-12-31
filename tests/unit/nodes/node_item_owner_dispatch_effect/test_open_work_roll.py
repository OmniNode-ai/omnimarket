# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Open-work roll (OMN-25981): due rows with a healthy owner roll, the rest print as unowned items."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_item_owner_dispatch_effect.runtime_open_work_roll import main
from omnimarket.nodes.node_open_work_roll_compute import (
    HandlerOpenWorkRoll,
    ModelOpenWorkRollRequest,
    ModelOpenWorkRollResult,
)
from omnimarket.nodes.node_open_work_roll_compute.models import (
    EnumPrState,
    ModelLaneSighting,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-16T02:00:00Z"
DUE = "2026-12-16T01:40Z"

TABLE = f"""# Open work

## Open

| Item | Owner | Next check | Notes |
|---|---|---|---|
| live work | lane-live-0100 | {DUE} | building [checked 01:00Z old read] |
| ended work | lane-ended-0100 | {DUE} | stopped |
| unread work | landing-controller | {DUE} | owns omnimarket#9001 |
| merged work | landing-controller | {DUE} | owns omnimarket#9002 |
| dateless work | lane-live-0100 | when ready | waiting |
| closed work | lane-live-0100 | DONE {DUE} | finished |
| future work | lane-live-0100 | 2026-12-16T04:00Z | later |

## Closed

| Item | Owner | Next check | Notes |
|---|---|---|---|
| old work | lane-old-0100 | 2026-12-01T00:00Z | DONE |
"""

LEDGER = (
    "2026-12-16T01:00:00Z | CLAIM | lane=lane-live-0100 | ticket=OMN-1 | started",
    "2026-12-16T01:50:00Z | STATUS | lane=lane-live-0100 | working",
    "2026-12-16T01:00:00Z | CLAIM | lane=lane-ended-0100 | ticket=OMN-2 | started",
    "2026-12-16T01:30:00Z | TERMINAL | lane=lane-ended-0100 | ticket=OMN-2 | outcome=done",
)


def _run(
    table: str = TABLE,
    *,
    ledger: tuple[str, ...] = LEDGER,
    receipts: tuple[ModelLaneSighting, ...] = (),
    prs: dict[str, EnumPrState] | None = None,
    now: str = NOW,
) -> ModelOpenWorkRollResult:
    return HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=table,
            ledger_rows=ledger,
            lane_sightings=receipts,
            pr_states=prs
            if prs is not None
            else {"omnimarket#9002": EnumPrState.MERGED},
            now=now,
        )
    )


def _row(text: str, item: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"| {item} "))


def test_open_work_roll_live_lane_rolled_stamp_replaced_unowned_reading() -> None:
    result = _run()
    row = _row(result.table_text, "live work")
    assert "2026-12-16T03:00Z" in row
    assert DUE not in row
    assert row.count("[checked") == 1
    assert "01:00Z old read" not in row
    assert row.rstrip().endswith("] |")
    for item in ("ended work", "unread work", "merged work", "dateless work"):
        assert _row(result.table_text, item) == _row(TABLE, item)
    assert result.rolled == ("live work",)


def test_open_work_roll_ended_lane_is_unowned_reading() -> None:
    result = _run()
    assert [
        (u.row_ref, u.owner) for u in result.unowned if u.row_ref == "ended work"
    ] == [("ended work", "lane-ended-0100")]


def test_open_work_roll_unread_owner_unchanged_unowned_reading() -> None:
    result = _run()
    assert [u.row_ref for u in result.unread] == ["unread work"]
    assert result.unread[0].reason
    assert _row(result.table_text, "unread work") == _row(TABLE, "unread work")
    assert any(line.startswith("UNREAD") for line in result.lines)


def test_open_work_roll_merged_pr_is_unowned_reading() -> None:
    result = _run()
    assert "merged work" in [u.row_ref for u in result.unowned]


def test_open_work_roll_no_date_and_closed_marker_unowned_reading() -> None:
    result = _run()
    assert result.no_date == ("dateless work", "closed work")
    listed = {u.row_ref for u in result.unowned} | {u.row_ref for u in result.unread}
    assert "future work" not in listed | set(result.rolled) | set(result.no_date)
    assert _row(result.table_text, "future work") == _row(TABLE, "future work")


def test_open_work_roll_unreadable_ledger_never_rolls_unowned_reading() -> None:
    result = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=TABLE, ledger_unread_reason="ledger read timed out", now=NOW
        )
    )
    assert result.rolled == ()
    assert "live work" in [u.row_ref for u in result.unread]


def test_open_work_roll_count_line_one_owner_per_item() -> None:
    result = _run()
    assert result.count_line == "rolled=1 printed=4 unread=1"
    assert result.lines[-1] == result.count_line
    again = _run(result.table_text, now="2026-12-16T02:10:00Z")
    assert again.rolled == ()
    assert again.table_text == result.table_text


def test_open_work_roll_park_and_running_receipt_one_owner_per_item() -> None:
    table = TABLE.replace(
        "| ended work | lane-ended-0100 |", "| ended work | operator-park 2026-12-20 |"
    ).replace("| stopped |", "| parked |")
    receipts = (ModelLaneSighting(lane="lane-live-0100", at="2026-12-16T01:55:00Z"),)
    result = _run(table, ledger=LEDGER[:1], receipts=receipts)
    assert "live work" in result.rolled
    assert "ended work" in result.rolled
    assert "2026-12-20T00:00Z" in _row(result.table_text, "ended work")


def test_node_open_work_roll_compute_contract_publishes_completed_topic() -> None:
    """node_open_work_roll_compute declares its one terminal topic in contract.yaml."""
    from pathlib import Path

    import yaml

    import omnimarket.nodes.node_open_work_roll_compute as node_pkg

    contract = yaml.safe_load(
        (Path(node_pkg.__file__).parent / "contract.yaml").read_text()
    )
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.open-work-roll-completed.v1"
    ]
    assert (
        contract["terminal_event"] == "onex.evt.omnimarket.open-work-roll-completed.v1"
    )


REAL_DUE = "2026-12-16T01:40Z"


def test_open_work_roll_real_shaped_rows_unowned_reading():
    table_text = (
        "## Open\n\n"
        "| Item | Owner | Next check | Notes |\n"
        "| --- | --- | --- | --- |\n"
        "| pr work | landing-controller (omnimarket#7909 OPEN, red on CI; omnimarket#7910 OPEN) | "
        + REAL_DUE
        + " | waiting on CI |\n"
        "| merged pr work | landing-controller (omnimarket#9002 merged late) | "
        + REAL_DUE
        + " | needs follow-up |\n"
        "| ticketless | NONE: needs a ticket (nobody owns it) | "
        + REAL_DUE
        + " | no ticket yet |\n"
        "| queued lane | q-lane-1750c (queued since 15:40Z) | "
        + REAL_DUE
        + " | lane active |\n"
        "| closed words | q-lane-1750c (live) | "
        + REAL_DUE
        + " | this is done and closed by the lane |\n"
        "| next done | q-lane-1750c (live) | DONE 2026-12-15T10:00Z | past due |\n"
        "| undated | q-lane-1750c (live) | when ready | no date set |\n"
    )

    ledger_rows = [
        "2026-12-16T01:00:00Z | CLAIM | lane=q-lane-1750c | ticket=OMN-1 | started",
        "2026-12-16T01:50:00Z | STATUS | lane=q-lane-1750c | ticket=OMN-1 | alive",
    ]

    pr_states = {
        "omnimarket#7909": EnumPrState.OPEN,
        "omnimarket#7910": EnumPrState.OPEN,
        "omnimarket#9002": EnumPrState.MERGED,
    }

    request = ModelOpenWorkRollRequest(
        table_text=table_text,
        ledger_rows=ledger_rows,
        pr_states=pr_states,
        now="2026-12-16T02:00:00Z",
    )

    result = HandlerOpenWorkRoll().handle(request)

    assert result.rolled == ("pr work", "queued lane", "closed words")
    assert {u.row_ref for u in result.unowned} == {"merged pr work", "ticketless"}
    assert {u.owner for u in result.unowned} == {"landing-controller", "NONE"}
    assert result.no_date == ("next done", "undated")
    assert result.unread == ()
    assert result.count_line == "rolled=3 printed=4 unread=0"


def _cli_files(tmp_path: Path) -> tuple[Path, Path, Path]:
    table = tmp_path / "tracker.md"
    table.write_text(
        "## Open\n\n| Item | Owner | Next check | Notes |\n| --- | --- | --- | --- |\n"
        "| live | q-lane-1750c (queued) | 2026-12-16T01:40Z | free text says done |\n"
        "| gone | landing-controller (omnimarket#9002 OPEN) | 2026-12-16T01:40Z | x |\n",
        encoding="utf-8",
    )
    ledger = tmp_path / "ledger.md"
    ledger.write_text(
        "2026-12-16T01:00:00Z | CLAIM | lane=q-lane-1750c | ticket=OMN-1 | started\n"
        "2026-12-16T01:50:00Z | STATUS | lane=q-lane-1750c | alive\n",
        encoding="utf-8",
    )
    prs = tmp_path / "prs.json"
    prs.write_text(json.dumps({"omnimarket#9002": "merged"}), encoding="utf-8")
    return table, ledger, prs


def test_open_work_roll_cli_writes_only_when_a_row_rolled_unowned_reading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table, ledger, prs = _cli_files(tmp_path)
    argv = [
        "--table-file", str(table), "--ledger-file", str(ledger),
        "--pr-states-file", str(prs), "--now", NOW,
    ]  # fmt: skip
    before = table.read_text(encoding="utf-8")
    assert main(argv, handler=HandlerOpenWorkRoll()) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "UNOWNED gone owner=landing-controller: omnimarket#9002 is merged",
        "rolled=1 printed=1 unread=0",
    ]
    assert table.read_text(encoding="utf-8") == before
    assert main([*argv, "--write"], handler=HandlerOpenWorkRoll()) == 0
    assert "2026-12-16T03:00Z" in table.read_text(encoding="utf-8")
    capsys.readouterr()
    only_unowned = tmp_path / "second.md"
    only_unowned.write_text(
        before.split("| live")[0] + "| gone |" + before.split("| gone |")[1],
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--table-file",
                str(only_unowned),
                "--pr-states-file",
                str(prs),
                "--now",
                NOW,
                "--write",
            ],
            handler=HandlerOpenWorkRoll(),
        )
        == 0
    )
    assert only_unowned.read_text(encoding="utf-8").count("2026-12-16T03:00Z") == 0


def _multi_source_table(owner: str) -> str:
    return (
        "## Open\n\n| Item | Owner | Next check | Notes |\n| --- | --- | --- | --- |\n"
        f"| the work | {owner} (queued) | {REAL_DUE} | waiting |\n"
    )


def test_open_work_roll_archive_terminal_partial_is_unowned_reading() -> None:
    live = ("2026-12-16T01:00:00Z | CLAIM | lane=q-other-0100c | ticket=OMN-1 | x",)
    archive = (
        "2026-12-15T03:00:00Z | CLAIM | lane=q-arch-0840c | ticket=OMN-2 | started",
        "2026-12-15T05:11:00Z | TERMINAL | lane=q-arch-0840c | ticket=OMN-2 | outcome=partial | done",
    )
    table = _multi_source_table("q-arch-0840c")
    result = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=table, ledger_rows=(*archive, *live), now=NOW
        )
    )
    assert result.rolled == ()
    assert [u.row_ref for u in result.unowned] == ["the work"]
    assert "outcome=partial" in result.unowned[0].reason
    assert result.table_text == table
    assert any(
        line.startswith("UNOWNED") and "partial" in line for line in result.lines
    )


def test_open_work_roll_refused_queue_line_is_unowned_reading() -> None:
    table = _multi_source_table("q-gpgwhang-0505c")
    result = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=table,
            ledger_rows=(),
            queue_reasons={"q-gpgwhang-0505c": "refused: nohup with no timeout"},
            now=NOW,
        )
    )
    assert result.rolled == ()
    assert [u.owner for u in result.unowned] == ["q-gpgwhang-0505c"]
    assert result.unowned[0].reason == "refused: nohup with no timeout"
    assert result.table_text == table


def test_open_work_roll_name_in_no_input_is_unread_unowned_reading() -> None:
    table = _multi_source_table("q-nowhere-1111c")
    result = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=table,
            ledger_rows=(
                "2026-12-16T01:00:00Z | CLAIM | lane=q-x-1c | ticket=OMN-1 | x",
            ),
            queue_reasons={"q-y-1c": "refused: x"},
            sources=("live.md", "archive.md", "queue.json"),
            now=NOW,
        )
    )
    assert result.rolled == ()
    assert result.unowned == ()
    assert [u.row_ref for u in result.unread] == ["the work"]
    for name in ("live.md", "archive.md", "queue.json"):
        assert name in result.unread[0].reason
    assert result.table_text == table
    assert any(line.startswith("UNREAD") for line in result.lines)


def test_open_work_roll_cli_two_ledgers_and_queue_file_unowned_reading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "tracker.md"
    table.write_text(
        "## Open\n\n| Item | Owner | Next check | Notes |\n| --- | --- | --- | --- |\n"
        f"| a | q-arch-0840c (x) | {REAL_DUE} | n |\n"
        f"| b | q-gpgwhang-0505c (x) | {REAL_DUE} | n |\n"
        f"| c | q-nowhere-1111c (x) | {REAL_DUE} | n |\n",
        encoding="utf-8",
    )
    live = tmp_path / "live.md"
    live.write_text(
        "2026-12-16T01:00:00Z | CLAIM | lane=q-other-1c | ticket=OMN-1 | s\n",
        encoding="utf-8",
    )
    archive = tmp_path / "archive.md"
    archive.write_text(
        "2026-12-15T03:00:00Z | CLAIM | lane=q-arch-0840c | ticket=OMN-2 | s\n"
        "2026-12-15T05:11:00Z | TERMINAL | lane=q-arch-0840c | ticket=OMN-2 | outcome=partial | d\n",
        encoding="utf-8",
    )
    queue = tmp_path / "queue.json"
    queue.write_text(
        json.dumps(
            {
                "counts": {"refused": 1},
                "reasons": {"q-gpgwhang-0505c": "refused: nohup with no timeout"},
            }
        ),
        encoding="utf-8",
    )
    argv = ["--table-file", str(table), "--ledger-file", str(live),
            "--ledger-file", str(archive), "--queue-file", str(queue),
            "--now", NOW]  # fmt: skip
    assert main(argv, handler=HandlerOpenWorkRoll()) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("UNOWNED a owner=q-arch-0840c")
    assert "partial" in out[0]
    assert out[1] == "UNOWNED b owner=q-gpgwhang-0505c: refused: nohup with no timeout"
    assert out[2].startswith("UNREAD c:")
    for name in ("live.md", "archive.md", "queue.json"):
        assert name in out[2]
    assert out[3] == "rolled=0 printed=2 unread=1"


def _noted(
    note: str,
    *,
    next_cell: str = REAL_DUE,
    header: str = "Notes",
    item: str = "the work",
) -> ModelOpenWorkRollResult:
    """One row of an ended lane: unowned unless its note closes it (OMN-28340)."""
    table = (
        f"## Open\n\n| Item | Owner | Next check | {header} |\n"
        "| --- | --- | --- | --- |\n"
        f"| {item} | lane-ended-0100 | {next_cell} | {note} |\n"
    )
    result = _run(table)
    assert result.table_text == table or result.rolled
    return result


@pytest.mark.parametrize(
    "note",
    [
        "DONE: omnimarket#9002 merged",
        "DONE, merged as 82ad83db3",
        "DONE, read at 2026-12-16T01:35Z",
        "DONE, report of q-latevalue24400-1953",
        "waited on the runner. DONE: omnimarket#9002 merged",
        "waited on the runner; DONE: omnimarket#9002 merged",
        "**DONE** omnimarket#9002 merged",
    ],
)
def test_open_work_roll_done_note_with_evidence_counts_as_done(note: str) -> None:
    result = _noted(note)
    assert result.done == ("the work",)
    assert result.unowned == ()
    assert result.unread == ()
    assert result.rolled == ()
    assert "DONE the work" in result.lines
    assert result.count_line == "rolled=0 printed=0 unread=0 done=1"


@pytest.mark.parametrize(
    "note",
    [
        "DONE",
        "DONE, all good now",
        "DONE, see 1234567",
        "DONE, the fence was defaced",
        "done: omnimarket#9002 merged",
        "not DONE: omnimarket#9002 is open",
        "PARTLY DONE: omnimarket#9002 merged",
        "DONEISH omnimarket#9002",
        "omnimarket#9002 merged. DONE",
        "DONE [checked 01:00Z pull requests omnimarket#9002 open]",
    ],
)
def test_open_work_roll_done_note_without_evidence_stays_open(note: str) -> None:
    result = _noted(note)
    assert result.done == ()
    assert [u.row_ref for u in result.unowned] == ["the work"]
    assert result.count_line == "rolled=0 printed=1 unread=0"


@pytest.mark.parametrize("next_cell", ["2026-12-16T04:00Z", "when ready", "DONE"])
def test_open_work_roll_done_note_holds_whatever_the_next_check(
    next_cell: str,
) -> None:
    result = _noted("DONE: omnimarket#9002 merged", next_cell=next_cell)
    assert result.done == ("the work",)
    assert result.no_date == ()


def test_open_work_roll_done_note_is_read_from_the_note_column_only() -> None:
    mark = "DONE: omnimarket#9002 merged"
    in_item = _noted("waiting", item=mark)
    assert in_item.done == ()
    assert [u.row_ref for u in in_item.unowned] == [mark]
    other = _noted(mark, header="Detail")
    assert other.done == ()
    assert [u.row_ref for u in other.unowned] == ["the work"]
    named = _noted(mark, header="State / note")
    assert named.done == ("the work",)


def test_open_work_roll_short_row_has_no_note() -> None:
    table = (
        "## Open\n\n| Item | Owner | Next check | Notes |\n| --- | --- | --- | --- |\n"
        f"| the work | lane-ended-0100 | {REAL_DUE} |\n"
    )
    result = _run(table)
    assert [u.row_ref for u in result.unowned] == ["the work"]
