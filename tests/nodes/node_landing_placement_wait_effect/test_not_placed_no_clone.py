# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A worker that could not be run is not_placed with its cause, not an empty result."""

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_landing_placement_wait_effect import (
    NodeLandingPlacementWaitEffect,
)
from omnimarket.nodes.node_landing_placement_wait_effect.handlers import (
    handler_landing_placement_wait as pw,
)
from omnimarket.nodes.node_landing_placement_wait_effect.models import (
    ModelLandingPlacementWaitRequest,
    ModelLandingPlacementWaitResult,
)

pytestmark = pytest.mark.unit
START = "2030-01-01T00:00:00Z"
DEADLINE = "2030-01-01T00:45:00Z"
ENDED = "2030-01-01T00:01:00Z"
READINGS = "host-a load=0.1,ADMISSION-REFUSED(disk 0.1G free < 10G); host-b load=0.2"
NO_CLONE = "landing_worker_run: cannot run remotely (clone=None, head_ref='topic')"


def classify(
    path: Path, log: str, host: str | None, rc: int = 70
) -> ModelLandingPlacementWaitResult:
    (path / "lease.json").write_text(
        json.dumps({"argv": ["python3", "landing_worker_run.py"]})
    )
    if host:
        (path / "placement.json").write_text(json.dumps({"host": host}))
    return NodeLandingPlacementWaitEffect().handle(
        ModelLandingPlacementWaitRequest(
            worker_dir=path,
            lease={"dispatched_at": START, "deadline_at": DEADLINE},
            engine_rc=rc,
            now=ENDED,
            log_text=log,
        )
    )


@pytest.mark.parametrize("rc", [70, 86])
def test_no_clone_is_not_placed_though_a_host_was_picked(
    tmp_path: Path, rc: int
) -> None:
    got = classify(tmp_path, f"{READINGS}\n{NO_CLONE}\n\n", "host-b", rc)
    assert (got.kind, got.cause, got.detail) == ("not_placed", "no-clone", NO_CLONE)


def test_placement_refused_not_placed_is_not_empty(tmp_path: Path) -> None:
    got = classify(tmp_path, READINGS, None, 255)
    assert (got.kind, got.cause) == ("not_placed", "placement-refused")
    assert got.detail == READINGS


@pytest.mark.parametrize(
    "log",
    [
        READINGS,
        f"{NO_CLONE}\nthe engine went on after quoting it",
        "landing_worker_run: cannot run remotely (clone=/srv/repo, head_ref='')",
        "",
    ],
)
def test_a_placed_worker_is_not_reclassified(tmp_path: Path, log: str) -> None:
    got = classify(tmp_path, log, "host-b")
    assert (got.kind, got.cause) == ("", "")


def gate(cause: str) -> dict[str, str]:
    return {"kind": "not_placed", "cause": cause, "at": START}


def test_no_clone_gate_holds_until_the_repository_is_cloned(tmp_path: Path) -> None:
    entries = {"absent#1": gate("no-clone"), "other#2": gate("no-clone")}
    days_later = "2030-01-03T00:00:00Z"
    assert pw.settle_gate_records(entries, tmp_path, days_later) == entries
    assert pw.settle_gate_records(
        entries, tmp_path, days_later, cloned_repos={"other"}
    ) == {"absent#1": entries["absent#1"]}


def test_placement_refused_gate_ages_out(tmp_path: Path) -> None:
    entries = {"repo#1": gate("placement-refused")}
    assert pw.settle_gate_records(entries, tmp_path, "2030-01-01T01:59:59Z") == entries
    assert pw.settle_gate_records(entries, tmp_path, "2030-01-01T02:00:00Z") == {}
