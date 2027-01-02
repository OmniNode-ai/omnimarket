# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The snapshot step records a controller tick once, however many passes read it (OMN-23757).

The cutover instance's own facts tick moves every pass while the controller finishes one tick every few
minutes, so the node's tick alone lets each pass record the same controller tick again.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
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
    CONTROLLER_TICK,
    NODE_TICK,
    T,
    node_facts_bare,
    write_controller_state,
)
from tests.nodes.node_pr_landing_snapshot_effect.snapshot_inputs import overlay

pytestmark = pytest.mark.unit

NOW = T + timedelta(seconds=60)


def _overlay(directory: Path) -> ModelSnapshotOverlay:
    return ModelSnapshotOverlay.model_validate(
        {
            **overlay().model_dump(),
            "backend": "redpanda",
            "bootstrap_servers": "broker.invalid:9092",
            "facts_path": str(directory / "watcher-facts.json"),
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


def _pass(
    directory: Path,
    node_tick: int,
    publisher: InMemoryLandingSnapshotPublisher,
    *,
    now: datetime = NOW,
) -> tuple[int, dict[str, object]]:
    """One pass of the unit, with the watcher's facts moved on to ``node_tick``."""
    (directory / "watcher-facts.json").write_text(
        node_facts_bare().model_copy(update={"tick": node_tick}).model_dump_json(),
        encoding="utf-8",
    )
    (directory / "state.json").write_text(
        json.dumps({"last_tick": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "prs": {}}),
        encoding="utf-8",
    )
    return run_once(_overlay(directory), now=lambda: now, publisher=publisher)


def _records(directory: Path) -> list[dict[str, object]]:
    text = (directory / "records.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_five_passes_over_one_controller_tick_give_one_record(tmp_path: Path) -> None:
    write_controller_state(tmp_path)
    publisher = InMemoryLandingSnapshotPublisher()
    lines = [_pass(tmp_path, NODE_TICK + i, publisher) for i in range(5)]

    assert [code for code, _ in lines] == [0] * 5
    assert [line["status"] for _, line in lines] == [
        "recorded",
        *["already_recorded"] * 4,
    ]
    assert len(_records(tmp_path)) == 1
    assert len(publisher.published) == 1


def test_the_next_controller_tick_is_recorded(tmp_path: Path) -> None:
    write_controller_state(tmp_path)
    publisher = InMemoryLandingSnapshotPublisher()
    _pass(tmp_path, NODE_TICK, publisher)
    facts_path = tmp_path / "last-facts.json"
    moved = json.loads(facts_path.read_text(encoding="utf-8"))
    moved["tick"] = CONTROLLER_TICK + 1
    facts_path.write_text(json.dumps(moved), encoding="utf-8")
    with (tmp_path / "ticks.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"ts": "2026-11-11T02:00:30Z", "tick": CONTROLLER_TICK + 1})
            + "\n"
        )

    code, line = _pass(tmp_path, NODE_TICK + 1, publisher)

    assert (code, line["status"]) == (0, "recorded"), line
    assert len(_records(tmp_path)) == 2


def test_a_reset_tick_counter_does_not_hide_a_new_controller_tick(
    tmp_path: Path,
) -> None:
    write_controller_state(tmp_path)
    publisher = InMemoryLandingSnapshotPublisher()
    _pass(tmp_path, NODE_TICK, publisher)
    facts_path = tmp_path / "last-facts.json"
    moved = json.loads(facts_path.read_text(encoding="utf-8"))
    moved["observed_at"] = (T + timedelta(seconds=30)).isoformat()
    facts_path.write_text(json.dumps(moved), encoding="utf-8")

    code, line = _pass(tmp_path, NODE_TICK + 1, publisher)

    assert (code, line["status"]) == (0, "recorded"), line
    assert len(_records(tmp_path)) == 2


def test_a_recorded_controller_tick_gone_stale_still_fails_the_pass(
    tmp_path: Path,
) -> None:
    """The dedupe never turns a stopped controller into a quiet success."""
    write_controller_state(tmp_path)
    publisher = InMemoryLandingSnapshotPublisher()
    _pass(tmp_path, NODE_TICK, publisher)

    code, line = _pass(
        tmp_path, NODE_TICK + 1, publisher, now=T + timedelta(seconds=1000)
    )

    assert code == 1
    assert line["failure_reason"] == "controller_state_stale"
