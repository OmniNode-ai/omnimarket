# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26962: a queue brief states when its state claims were read, and the launch text says how old they are."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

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
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue

pytestmark = pytest.mark.unit

READ = "2026-12-16T03:00:00Z"


def _line(brief: str) -> str:
    return "\t".join(
        (
            "q-age",
            "OMN-9",
            "omnimarket",
            "lab",
            "-",
            (brief + "\nkind: analysis").replace("\n", "\\n"),
            "",
        )
    )


def _run(argv: list[str], store: InMemoryFloorStateStore) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(
        parser.parse_args(argv),
        store=store,
        placement_check=lambda _line: (),
        environ={},
    )


def _load(tmp_path: Path, brief: str, store: InMemoryFloorStateStore) -> int:
    source = tmp_path / "queue.tsv"
    source.write_text(_line(brief) + "\n", encoding="utf-8")
    return _run(
        ["queue-load", "--file", str(source), "--registry-root", str(tmp_path)], store
    )


def test_a_brief_with_a_read_at_line_is_stored_with_its_load_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    assert _load(tmp_path, f"fix it\nRead at: {READ}", store) == 0
    assert json.loads(capsys.readouterr().out)["stored"] == 1
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    stored = queue.document(fill.LOADED_AT_PREFIX + "q-age")
    assert stored is not None
    assert stored.endswith("Z")


def test_a_brief_with_no_read_at_line_is_refused_naming_the_fix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    assert _load(tmp_path, "fix it", store) == fill.EXIT_LINE_REFUSED == 65
    err = capsys.readouterr().err
    assert "q-age" in err
    assert "Read at: <ISO UTC>" in err
    assert _run(["queue-read", "--registry-root", str(tmp_path)], store) == 0
    assert json.loads(capsys.readouterr().out) == {"counts": {}}


def test_the_launch_text_carries_the_age_of_the_read() -> None:
    line = lane_queue.parse_line(_line(f"fix it\nRead at: {READ}"))
    placed = datetime(2026, 12, 16, 5, 3, tzinfo=UTC)
    assert lane_queue.task_text(line, placed=placed).splitlines()[-1] == (
        f"queue-age: read {READ}, placed 2026-12-16T05:03:00Z, 123 minutes; "
        "state claims are as of the read, re-measure each before acting"
    )
