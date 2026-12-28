# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An open drift item becomes one lane queue line per cause key per window (OMN-24239 AC22)."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODE = "omnimarket.nodes.node_host_drift_check_effect"
NOW = datetime(2026, 12, 22, 16, 0, tzinfo=UTC)

OVERLAY: dict[str, Any] = {
    "state_path": "drift/state.json",
    "queue": {
        "ticket": "OMN-1",
        "repo": "example-repo",
        "host": "example-host",
        "model": "sonnet",
        "lease_ttl_seconds": 600,
    },
    "bounds": {"open_after_hours": 6, "window_hours": 24, "max_lines_per_pass": 5},
    "excluded_kinds": ["heartbeat"],
    "excluded_keys": [],
}


def _item(key: str, *, hours: float = 10, kind: str = "unit") -> dict[str, Any]:
    seen = NOW - timedelta(hours=hours)
    return {
        "key": key,
        "kind": kind,
        "declared": "present",
        "observed": "absent\tsecond\nthird \\n line",
        "first_seen_at": seen.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bound_seconds": 3600,
        "verdict": "DRIFT",
    }


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    """The queue's intake reads the umbrella tickets from the process environment."""
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-9999")


class MemoryQueue:
    """The three lane queue operations the node uses."""

    def __init__(self) -> None:
        self.docs: dict[str, str] = {}
        self.lines: dict[str, str] = {}

    def document(self, item: str) -> str | None:
        return self.docs.get(item)

    def put_document(self, item: str, text: str) -> None:
        self.docs[item] = text

    def enqueue_documents(self, documents: dict[str, str]) -> int:
        new = [name for name in documents if name not in self.lines]
        for name in new:
            self.lines[name] = self.docs[name] = documents[name]
        return len(new)


class MemoryStore:
    """A settings store holding at most this node's overlay record."""

    def __init__(self, document: dict[str, Any] | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        if overlay_id != "node_host_drift_check_effect" or self._document is None:
            return None
        return {"document": self._document}


def _setup(
    tmp_path: Path, items: list[dict[str, Any]], overlay: dict[str, Any] | None
) -> MemoryStore:
    state = tmp_path / "home" / "drift" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"host": "example-host", "open": items}))
    return MemoryStore(overlay)


def _run(
    tmp_path: Path,
    store: MemoryStore,
    queue: MemoryQueue,
    capsys: pytest.CaptureFixture[str],
    *,
    now: datetime = NOW,
    extra: tuple[str, ...] = (),
) -> tuple[int, dict[str, Any]]:
    runtime = importlib.import_module(f"{NODE}.runtime_host_drift_lane_queue")
    code = runtime.main(
        ["--registry-root", str(tmp_path / "home"), *extra],
        environ={},
        queue=queue,
        settings_store=store,
        clock=lambda: now,
    )
    out = capsys.readouterr().out.strip()
    return code, json.loads(out) if out else {}


def test_open_item_becomes_one_line_the_queue_accepts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
        parse_line,
    )

    store = _setup(tmp_path, [_item("unit:a")], OVERLAY)
    queue = MemoryQueue()
    code, answer = _run(tmp_path, store, queue, capsys)

    assert code == 0
    assert len(queue.lines) == 1
    (raw,) = queue.lines.values()
    line = parse_line(raw)
    assert (line.ticket, line.repo, line.host, line.model) == (
        "OMN-1",
        "example-repo",
        "example-host",
        "sonnet",
    )
    assert "Cause key: host-drift:example-host:unit:a" in line.brief
    assert "appends-criterion: AC" in line.brief
    assert answer["queued"][0]["lane"] == line.lane


def test_second_pass_adds_no_second_line_until_the_window_ends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _setup(tmp_path, [_item("unit:a")], OVERLAY)
    queue = MemoryQueue()
    _run(tmp_path, store, queue, capsys)
    _, again = _run(tmp_path, store, queue, capsys, now=NOW + timedelta(hours=23))
    assert len(queue.lines) == 1
    assert again["skipped"][0]["reason"] == "queued-inside-window"

    _run(tmp_path, store, queue, capsys, now=NOW + timedelta(hours=25))
    assert len(queue.lines) == 2


def test_bounds_and_exclusions_come_from_the_overlay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    overlay = {**OVERLAY, "bounds": {**OVERLAY["bounds"], "max_lines_per_pass": 1}}
    store = _setup(
        tmp_path,
        [
            _item("young", hours=1),
            _item("stale-run", kind="heartbeat"),
            _item("unit:a"),
            _item("unit:b"),
        ],
        overlay,
    )
    queue = MemoryQueue()
    _, answer = _run(tmp_path, store, queue, capsys)
    assert len(queue.lines) == 1
    reasons = sorted(s["reason"] for s in answer["skipped"])
    assert reasons == ["below-open-bound", "excluded", "pass-bound-reached"]


def test_dry_run_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _setup(tmp_path, [_item("unit:a")], OVERLAY)
    queue = MemoryQueue()
    code, answer = _run(tmp_path, store, queue, capsys, extra=("--dry-run",))
    assert code == 0
    assert len(answer["queued"]) == 1
    assert not queue.lines
    assert not queue.docs


def test_a_line_the_queue_would_refuse_is_named_and_not_stored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = {**_item("unit:a"), "observed": "read the integration ledger lines"}
    store = _setup(tmp_path, [bad], OVERLAY)
    queue = MemoryQueue()
    code, answer = _run(tmp_path, store, queue, capsys)
    assert code == 1
    assert answer["refused"][0]["cause_key"] == "host-drift:example-host:unit:a"
    assert not queue.lines
    assert not queue.docs


@pytest.mark.parametrize(
    "overlay",
    [None, {k: v for k, v in OVERLAY.items() if k != "queue"}],
    ids=["no-record", "no-queue-target"],
)
def test_missing_overlay_or_target_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    overlay: dict[str, Any] | None,
) -> None:
    store = _setup(tmp_path, [_item("unit:a")], overlay)
    queue = MemoryQueue()
    code, _ = _run(tmp_path, store, queue, capsys)
    assert code == 78
    assert not queue.lines


def test_contract_declares_the_step_and_its_overlay() -> None:
    node = importlib.import_module(NODE)
    contract = yaml.safe_load(
        (Path(str(node.__file__)).parent / "contract.yaml").read_text()
    )
    step = contract["drift_lane_queue"]
    handler = step["handler"]
    assert hasattr(importlib.import_module(handler["module"]), handler["class"])
    assert step["overlay"]["node"] == "node_host_drift_check_effect"
