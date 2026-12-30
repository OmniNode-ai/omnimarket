# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load refuses a code line that proves a label with two texts on its ticket (OMN-28357)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)


def _line(name: str, ticket: int, *said: str) -> str:
    brief = "\\n".join(
        [
            "Read at: 2026-12-14T19:00:00Z",
            f"ticket-criteria: OMN-{ticket}",
            "> AC1: c -- falsifier: f",
            "proves: AC1",
            *said,
        ]
    )
    return "\t".join([name, f"OMN-{ticket}", "omnimarket", "-", "-", brief, "sonnet"])


def _load(
    root: Path, store: InMemoryFloorStateStore, environ: dict[str, str], *lines: str
) -> int:
    source = root / "queue.tsv"
    source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    argv = ["queue-load", "--file", str(source), "--registry-root", str(root)]
    return fill.run_verb(parser.parse_args(argv), store=store, environ=environ)


def _queue(store: InMemoryFloorStateStore) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )


def _stored(store: InMemoryFloorStateStore, lane: str) -> str:
    document = _queue(store).document(lane)
    assert document is not None
    return document.split("\t")[5].replace("\\n", "\n")


def _answer(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _write_ticket_reader(
    tmp_path: Path, description: str, *, fail: bool = False
) -> tuple[str, Path]:
    script = tmp_path / "ticket_read.py"
    log = tmp_path / "ticket_read.log"
    script.write_text(
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"_LOG = Path({str(log)!r})\n"
        f"_DESCRIPTION = {description!r}\n"
        f"_FAIL = {fail!r}\n"
        "def main() -> None:\n"
        "    _LOG.parent.mkdir(parents=True, exist_ok=True)\n"
        "    with _LOG.open('a', encoding='utf-8') as handle:\n"
        "        handle.write(sys.argv[-1] + '\\n')\n"
        "    if _FAIL:\n"
        "        sys.exit(1)\n"
        "    print(json.dumps({'payload': {'result': {'ticket_status': 'Backlog', 'description_body': _DESCRIPTION}}}))\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    return f"{sys.executable} {script}", log


def test_refuses_doubled_label_names_replace_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    command, _log = _write_ticket_reader(
        tmp_path,
        "- [ ] AC1: old text\nSome other line.\nAC1: new text\n",
    )
    lane = "doubled-replace"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1),
    )
    assert code == fill.EXIT_LINE_REFUSED
    assert _queue(store).document(lane) is None
    answer = _answer(capsys)
    assert len(answer["refused"]) == 1
    reason: str = answer["refused"][0]["reason"]
    assert reason.startswith("DOUBLED-LABEL OMN-1 AC1")
    assert "onex ticket replace-criterion OMN-1 --line-file" in reason
    assert reason.splitlines()[-2:] == [
        "- [ ] AC1: old text",
        "- [ ] AC1: new text",
    ]


def test_refuses_doubled_label_says_edit_by_hand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    command, _log = _write_ticket_reader(tmp_path, "AC1: old\nAC1: new\n")
    lane = "doubled-by-hand"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1),
    )
    assert code == fill.EXIT_LINE_REFUSED
    assert _queue(store).document(lane) is None
    answer = _answer(capsys)
    assert len(answer["refused"]) == 1
    reason: str = answer["refused"][0]["reason"]
    assert reason.startswith("DOUBLED-LABEL OMN-1 AC1")
    assert "by hand" in reason


def test_names_unread_ticket(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    command, _log = _write_ticket_reader(tmp_path, "AC1: only text\n", fail=True)
    lane = "unread-1"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1),
    )
    assert code == 0
    assert "proves: AC1" in _stored(store, lane)
    answer = _answer(capsys)
    assert answer["doubled_labels_unread"] == [lane]


def test_same_text_twice_is_stored(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    command, _log = _write_ticket_reader(
        tmp_path, "- [ ] AC1: same text\n- [ ] AC1: same text\n"
    )
    lane = "same-text"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1),
    )
    assert code == 0
    assert "proves: AC1" in _stored(store, lane)


def test_doubled_unproved_label_is_stored(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    command, _log = _write_ticket_reader(
        tmp_path,
        "- [ ] AC1: only text\n- [ ] AC2: first text\nAC2: second text\n",
    )
    lane = "doubled-ac2"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1),
    )
    assert code == 0
    assert "proves: AC1" in _stored(store, lane)


def test_analysis_line_does_not_read_ticket(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    command, log = _write_ticket_reader(
        tmp_path, "- [ ] AC1: old text\nAC1: new text\n"
    )
    lane = "analysis-1"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(lane, 1, "kind: analysis"),
    )
    assert code == 0
    assert "proves: AC1" in _stored(store, lane)
    assert not log.exists()


def test_two_lines_for_one_ticket_read_ticket_once(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    command, log = _write_ticket_reader(tmp_path, "- [ ] AC1: only text\n")
    first = "two-lines-first"
    second = "two-lines-second"
    code = _load(
        tmp_path,
        store,
        {"ONEX_TICKET_READ_COMMAND": command},
        _line(first, 1),
        _line(second, 1, "A second task of the same ticket."),
    )
    assert code == 0
    assert "proves: AC1" in _stored(store, first)
    assert "proves: AC1" in _stored(store, second)
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1


def test_refuses_doubled_label_by_hand_when_the_checkbox_line_is_the_newer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Replacing the checkbox line with its own text would leave both texts, so no command is offered."""
    command, _log = _write_ticket_reader(tmp_path, "AC1: old\n- [ ] AC1: new\n")
    code = _load(
        tmp_path,
        InMemoryFloorStateStore(),
        {"ONEX_TICKET_READ_COMMAND": command},
        _line("newer-checkbox", 1),
    )
    assert code == fill.EXIT_LINE_REFUSED
    reason = _answer(capsys)["refused"][0]["reason"]
    assert "by hand" in reason
    assert "replace-criterion" not in reason


def test_the_rule_refuses_nothing_for_a_read_only_brief() -> None:
    # Imported here so the falsifiers above fail at a base without the rule for their own reasons.
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
        doubled_label_refusals,
    )

    description = "- [ ] AC1: old\nAC1: new\n"
    assert doubled_label_refusals("OMN-1", "proves: AC1", description)
    assert not doubled_label_refusals(
        "OMN-1", "kind: analysis\nproves: AC1", description
    )
