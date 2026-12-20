# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reading's route is checked against the ledger, not only against the schema (OMN-23588).

A source whose cell filter no row of its lane can meet reads ``stale-source:<id>:no-row-in-<n>s`` every hour, and a read
command naming an executable the host lacks reads UNKNOWN on a file error every hour. Both are named before the run:
``route-mis-wired:<source>:cell-<name>`` and ``read-command-binary-absent:<path>`` (exit 3).
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.route_check import (
    mis_wired_sources,
    read_command_binary_absent,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.schedule import (
    ReadingScheduler,
    load_schedule,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.runtime_reading_writer import main
from tests.nodes.node_reading_writer_effect.reading_support import (
    RUN_AT,
    overlay_document,
    parity_row,
    stamp,
)

pytestmark = pytest.mark.unit

LANE = "landing-L1"


def _overlay(lane: str | None = LANE) -> ModelReadingOverlay:
    document = overlay_document()
    source = document["pieces"][2]["sources"][0]
    source["lane"] = lane
    return ModelReadingOverlay.model_validate(document)


def _row(at_text: str, *cells: str) -> str:
    return f"{at_text} | STATUS | lane={LANE} | " + " | ".join(cells) + " | text"


def test_a_lane_row_that_lacks_the_filtered_cell_names_the_route_mis_wired() -> None:
    # the lane has a newest row, but it carries src=delegation and no outcome cell
    ledger = InMemoryLedger(
        [_row(stamp(RUN_AT - timedelta(minutes=10)), "src=delegation", "req=r1")]
    )
    found = mis_wired_sources(_overlay(), ledger, RUN_AT)
    assert found == ("route-mis-wired:terminals:cell-outcome",)


def test_a_lane_row_that_the_filter_selects_names_nothing() -> None:
    ledger = InMemoryLedger(
        [
            _row(
                stamp(RUN_AT - timedelta(minutes=10)),
                "src=delegation",
                "outcome=completed",
                "req=r1",
            )
        ]
    )
    assert mis_wired_sources(_overlay(), ledger, RUN_AT) == ()


def test_a_lane_with_no_row_at_all_is_stale_not_mis_wired() -> None:
    assert mis_wired_sources(_overlay(), InMemoryLedger([]), RUN_AT) == ()


def test_a_source_with_no_cell_filter_is_never_mis_wired() -> None:
    # piece 6's source filters on lane alone: a row of the lane always selects
    ledger = InMemoryLedger([parity_row(RUN_AT - timedelta(minutes=10))])
    assert mis_wired_sources(_overlay(), ledger, RUN_AT) == ()


def test_an_unreadable_ledger_names_nothing() -> None:
    ledger = InMemoryLedger([])
    ledger.read_error = "read-command-exit-2"
    assert mis_wired_sources(_overlay(), ledger, RUN_AT) == ()


def test_a_read_command_naming_a_missing_path_is_named(tmp_path: Path) -> None:
    missing = tmp_path / "nowhere" / "bin" / "tool"
    document = overlay_document()
    document["ledger_read"] = {
        "route": "command",
        "command_env": "READING_TEST_READ",
        "timeout_seconds": 30,
        "row_limit": 1000,
    }
    overlay = ModelReadingOverlay.model_validate(document)
    environ = {"READING_TEST_READ": f"{missing} ledger query --stdin"}
    assert read_command_binary_absent(overlay, environ) == str(missing)
    environ = {"READING_TEST_READ": "/bin/true ledger query --stdin"}
    assert read_command_binary_absent(overlay, environ) is None
    assert read_command_binary_absent(_overlay(), {}) is None  # a file route


def _scheduler(overlay: ModelReadingOverlay, tmp_path: Path) -> ReadingScheduler:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(command), 0, "", "")

    return ReadingScheduler(
        schedule=load_schedule(),
        overlay=overlay,
        home=tmp_path / "home",
        run=run,
    )


def test_schedule_check_names_a_mis_wired_source_and_exits_one(tmp_path: Path) -> None:
    ledger = InMemoryLedger(
        [_row(stamp(RUN_AT - timedelta(minutes=10)), "src=delegation", "req=r1")]
    )
    result = _scheduler(_overlay(), tmp_path).check(source=ledger, now=RUN_AT)
    assert result.exit_code == 1
    assert "route-mis-wired:terminals:cell-outcome" in result.stderr


def test_schedule_check_without_a_ledger_reads_as_before(tmp_path: Path) -> None:
    result = _scheduler(_overlay(), tmp_path).check()
    assert result.exit_code == 0
    assert result.stdout.startswith("OK schedule hosts")


def test_schedule_check_exits_three_when_the_read_command_binary_is_absent(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "nowhere" / "bin" / "tool"
    document = overlay_document()
    document["ledger_read"] = {
        "route": "command",
        "command_env": "READING_TEST_READ",
        "timeout_seconds": 30,
        "row_limit": 1000,
    }
    document["unit_environment"]["READING_TEST_READ"] = f"{missing} ledger query"
    result = _scheduler(ModelReadingOverlay.model_validate(document), tmp_path).check()
    assert result.exit_code == 3
    assert f"read-command-binary-absent:{missing}" in result.stderr


def _deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_command: str
) -> None:
    document = overlay_document()
    document["ledger_read"] = {
        "route": "command",
        "command_env": "READING_TEST_READ",
        "timeout_seconds": 30,
        "row_limit": 1000,
    }
    root = tmp_path / "settings-roots"
    (root / "node_reading_writer_effect").mkdir(parents=True)
    (root / "node_reading_writer_effect" / "overlay.yaml").write_text(
        yaml.safe_dump(document), encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    monkeypatch.setenv("READING_TEST_READ", read_command)
    monkeypatch.setenv("READING_TEST_APPEND", "/bin/true")
    monkeypatch.setenv("READING_TEST_HOST", "h-test")


def test_hourly_exits_three_naming_the_path_when_the_read_command_is_absent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "nowhere" / "bin" / "tool"
    _deployment(tmp_path, monkeypatch, f"{missing} ledger query --stdin")
    code = main(["hourly", "--window-start", stamp(RUN_AT - timedelta(minutes=10))])
    captured = capsys.readouterr()
    assert code == 3, captured.out
    assert f"read-command-binary-absent:{missing}" in captured.err
    assert "READING piece=" not in captured.out
