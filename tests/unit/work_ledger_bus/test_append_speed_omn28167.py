# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167: an append starts no process for its row events and searches no text for its request.

On 2026-12-25 the serve took 1.7 to 4.5 s for each append while 5,400 commands waited.
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import UUID

import pytest

from omnimarket.models.work_ledger_append import ModelBusAppend
from omnimarket.nodes.node_work_ledger_append_effect.adapters.request_index import (
    RequestIndex,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_journal import (
    JournalAcceptedSink,
    RowEventJournalConfigError,
)

pytestmark = pytest.mark.unit

REQUEST = UUID("00000000-0000-4000-8000-000000000009")
ROW = f"2026-12-25T06:58:36Z | STATUS | lane=probe | req={REQUEST} | queued"

APPENDER = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beside_the_appender

def main(argv):
    values = dict(zip(argv[::2], argv[1::2]))
    if values["--event-type"] in beside_the_appender.REFUSED:
        return 1
    with open(Path(values["--journal-dir"]) / "events", "a") as out:
        out.write(f"{os.getpid()} {values['--event-type']} {values['--correlation-id']}\\n")
    return 0
"""


def _sink(tmp_path: Path, refused: str = "()") -> JournalAcceptedSink:
    (tmp_path / "beside_the_appender.py").write_text(f"REFUSED = {refused}\n")
    appender = tmp_path / "appender.py"
    appender.write_text(APPENDER)
    return JournalAcceptedSink(appender, tmp_path)


@pytest.fixture(autouse=True)
def _own_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "beside_the_appender", raising=False)


def _landed() -> ModelBusAppend:
    return ModelBusAppend(request_id=REQUEST, rows=ROW + "\n", ledger_seqs=(7,))


def test_row_events_are_journalled_in_this_process(tmp_path: Path) -> None:
    import os

    first = sys.path[0]
    sink = _sink(tmp_path)
    sink.accepted(_landed())
    lines = [
        line.split() for line in (tmp_path / "events").read_text().strip().splitlines()
    ]
    assert [line[1] for line in lines] == [
        "work.ledger.status",
        "work.ledger.row_accepted",
    ]
    assert {line[0] for line in lines} == {str(os.getpid())}
    assert sys.path[0] == first, "the appender's directory must not hide our modules"


def test_an_event_the_appender_refuses_is_logged_and_the_next_one_still_goes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _sink(tmp_path, refused="('work.ledger.status',)").accepted(_landed())
    assert "not journalled: appender exit 1" in caplog.text
    assert "row_accepted" in (tmp_path / "events").read_text()


def test_an_appender_that_does_not_load_stops_the_sink_at_start(tmp_path: Path) -> None:
    broken = tmp_path / "appender.py"
    broken.write_text("import no_such_module_anywhere\n")
    with pytest.raises(RowEventJournalConfigError, match="does not load"):
        JournalAcceptedSink(broken, tmp_path)


def test_the_request_index_finds_every_row_of_a_request_and_forgets_past_its_span() -> (
    None
):
    index = RequestIndex(span=10)
    index.extend([(1, ["a"]), (2, ["b"]), (3, ["b", "b"]), (4, [])])
    assert index.head == 4
    assert index.sequences("b") == [2, 3]
    assert index.sequences("none") == []
    index.extend([(12, ["c"])])
    assert index.sequences("a") == []
    assert index.sequences("b") == [3]
    assert index.sequences("c") == [12]
