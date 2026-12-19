# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One snapshot pass reads the controller's facts file once, not once per consumer (OMN-20413).

The cutover profile points ``facts_path`` and ``controller_facts_path`` at the same
``last-facts.json``, the largest file of the decide phase (every open PR's facts). A pass asked it for
the tick (``current_tick``), for the tick's facts (``read_facts``) and again for the controller carry
(``read_current``): three full reads and three pydantic validations of one unchanged file.

The recorded tick-timing sample below is the one the ticket cites (controller tick rows
19:37Z to 20:38Z, 2026-12-15): the decide phase's measured number is ``fs_decide``, the file reads of
the phase. This test counts the reads of the facts file by one pass and fails when it reads more than once.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingSnapshotPublisher,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.runtime_snapshot import run_once
from tests.nodes.node_pr_landing_snapshot_effect.controller_inputs import (
    T,
    write_controller_state,
)
from tests.nodes.node_pr_landing_snapshot_effect.snapshot_inputs import overlay

pytestmark = pytest.mark.unit

# decide_s and fs_decide (file reads of the decide phase) of the recorded controller ticks.
RECORDED_TICKS = (
    {"decide_s": 54.0, "fs_decide": 5168},
    {"decide_s": 196.0, "fs_decide": 8840},
)


def _overlay(directory: Path) -> ModelSnapshotOverlay:
    return ModelSnapshotOverlay.model_validate(
        {
            **overlay().model_dump(),
            "backend": "redpanda",
            "bootstrap_servers": "broker.invalid:9092",
            "facts_path": str(directory / "last-facts.json"),
            "watcher_state_path": str(directory / "state.json"),
            "watcher_max_age_seconds": 900,
            "owner": "acme",
            "record_journal": str(directory / "records.jsonl"),
            "emission_journal": str(directory / "emissions.jsonl"),
            "record_max_bytes": 10_000_000,
            "controller_facts_path": str(directory / "last-facts.json"),
            "controller_ticks_path": str(directory / "ticks.jsonl"),
            "controller_decisions_path": str(directory / "decisions.jsonl"),
            "controller_sidecar_path": str(directory / "sidecar.json"),
            "controller_max_age_seconds": 900,
            "controller_tail_bytes": 65536,
            "external_blocker_kinds": ("upstream_open",),
            "external_blocker_unbounded_kinds": ("upstream_open",),
            "external_gate_hours": 1.0,
        }
    )


def test_one_pass_reads_the_shared_facts_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts_path, _, _ = write_controller_state(tmp_path)
    now = T + timedelta(seconds=60)
    (tmp_path / "state.json").write_text(
        json.dumps({"last_tick": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "prs": {}}),
        encoding="utf-8",
    )
    reads: list[str] = []
    original = Path.read_text

    def counting(
        self: Path, encoding: str | None = None, errors: str | None = None
    ) -> str:
        if self == facts_path:
            reads.append(str(self))
        return original(self, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", counting)
    code, line = run_once(
        _overlay(tmp_path),
        now=lambda: now,
        publisher=InMemoryLandingSnapshotPublisher(),
    )
    assert (code, line["status"]) == (0, "recorded"), line
    assert len(reads) == 1, (
        f"the facts file was read {len(reads)} times by one pass; recorded ticks "
        f"spent {[t['fs_decide'] for t in RECORDED_TICKS]} file reads in the decide phase"
    )


def test_a_rewritten_facts_file_is_read_again(tmp_path: Path) -> None:
    """Positive control: the single read is per file state, never a stale copy of an older tick."""
    from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_sources import (
        LandingFactsFileSource,
    )

    facts_path, _, _ = write_controller_state(tmp_path)
    source = LandingFactsFileSource(facts_path)
    first = source.current_tick()
    moved = json.loads(facts_path.read_text(encoding="utf-8"))
    moved["tick"] = first + 1
    facts_path.write_text(json.dumps(moved), encoding="utf-8")
    assert source.current_tick() == first + 1
    assert datetime(2026, 1, 1, tzinfo=UTC) < T
