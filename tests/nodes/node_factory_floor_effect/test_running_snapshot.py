# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One bounded running snapshot per refresh. A failed read cannot stall the board."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_factory_floor_effect.runtime_factory_floor import (
    bind_merged_running_reader,
)
from omnimarket.nodes.node_factory_floor_effect.source_loader import load_contract
from tests.nodes.node_factory_floor_effect.test_merged_running_wiring import (
    CONTRACT,
    NOW,
    _Reader,
    _record,
)

pytestmark = pytest.mark.unit


def _child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    step = tmp_path / "child.py"
    log = tmp_path / "starts"
    step.write_text(
        f"import pathlib, sys, time\nwith pathlib.Path({str(log)!r}).open('a') as f: print(sys.argv[1:], file=f)\n"
        + body
    )
    from omnimarket.nodes.node_factory_floor_effect.handlers import running_snapshot

    monkeypatch.setattr(
        running_snapshot,
        "snapshot_command",
        lambda now: [sys.executable, str(step), "--snapshot", "--now", now.isoformat()],
    )
    return log


def _payload() -> dict[str, Any]:
    count = _Reader().read(NOW)
    return {
        "count": count.model_dump(mode="json"),
        "evidence": {"evidence": [], "unread_cause": ""},
    }


def test_once_per_record_even_with_identical_clocks(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _child(world["home"], monkeypatch, f"print({json.dumps(_payload())!r})")
    reader = bind_merged_running_reader()
    for n in (1, 2):
        data = _record(world, reader)
        assert data["floor"]["merged_running"] is not None
        assert data["sources"]["running_evidence_read"]
        assert len(log.read_text().splitlines()) == n


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("sys.stderr.write('test-private-value');sys.exit(2)", "exit 2"),
        ("print('test-private-value')", "invalid"),
        ("print('{}')", "invalid"),
    ],
)
def test_failure_cannot_poison_floor(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, body: str, expected: str
) -> None:
    log = _child(world["home"], monkeypatch, body)
    data = _record(world, bind_merged_running_reader())
    assert len(log.read_text().splitlines()) == 1
    assert data["floor"]["merged_running"] is None
    assert expected in data["sources"]["merged_running_cause"]
    assert not data["sources"]["running_evidence_read"]
    assert "test-private-value" not in str(data)


def test_unread_source_keeps_reason(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    msg = _payload()
    msg["evidence"]["unread_cause"] = "unavailable"
    msg["count"]["evidence_unread"] = ["deployed: unavailable"]
    _child(world["home"], monkeypatch, f"print({json.dumps(msg)!r})")
    data = _record(world, bind_merged_running_reader())
    assert data["floor"]["merged_running"]["evidence_unread"] == [
        "deployed: unavailable"
    ]
    assert not data["sources"]["running_evidence_read"]


def test_late_or_wrong_tick_is_unread(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    msg = _payload()
    msg["count"]["generated_at"] = "2025-01-01T00:00:00Z"
    _child(world["home"], monkeypatch, f"print({json.dumps(msg)!r})")
    data = _record(world, bind_merged_running_reader())
    assert data["floor"]["merged_running"] is None
    assert "timestamp" in data["sources"]["merged_running_cause"]
    assert not data["sources"]["running_evidence_read"]


def test_hung_snapshot_does_not_prevent_publication(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_factory_floor_effect.handlers import (
        handler_factory_floor_effect as h,
    )

    original = load_contract(CONTRACT)
    assert 0 < original.runtime.running_snapshot_seconds < 45
    short = original.runtime.model_copy(update={"running_snapshot_seconds": 1})
    monkeypatch.setattr(
        h, "load_contract", lambda _: original.model_copy(update={"runtime": short})
    )
    log = _child(world["home"], monkeypatch, "time.sleep(15)")
    data = _record(world, bind_merged_running_reader())
    assert len(log.read_text().splitlines()) == 1
    assert data["floor"]["merged_running"] is None
    assert "timed out" in data["sources"]["merged_running_cause"]
    assert not data["sources"]["running_evidence_read"]
    assert data["sources"]["ledger_rows"] > 0
