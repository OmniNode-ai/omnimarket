# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load leaves its verdict: a refusal row without the process variable, the stored names, the no-host reason."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue

from .test_queue_refusal_rows import BOUNDS, T0, _Lab

pytestmark = pytest.mark.unit

_LOAD = (
    "q-umb\tOMN-17427\tomnimarket\tlab\t-\tfix the readers\tsonnet\n"
    "q-kid\tOMN-27001\tomnimarket\tlab\t-\tfix a child ticket\\nRead at: 2026-12-16T03:00:00Z\tsonnet\n"
)


def _load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str, Path]:
    """A queue-load whose process environment carries no ledger variable; only the contract does."""
    taken = tmp_path / "rows.txt"
    stub = tmp_path / "append.py"
    stub.write_text(
        "import sys\n"
        f"open({str(taken)!r}, 'a').write(sys.stdin.read())\n"
        'print(\'{"status": "accepted", "message": "ok"}\')\n',
        encoding="utf-8",
    )
    document = yaml.safe_load(fill.CONTRACT.read_text())
    document["lab_fill_temporal"]["step_environment"][
        "ONEX_LEDGER_BUS_APPEND_COMMAND"
    ] = f"{sys.executable} {stub}"
    contract = tmp_path / "contract.yaml"
    contract.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setattr(fill, "CONTRACT", contract)
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(_LOAD, encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    args = parser.parse_args(
        ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)]
    )
    code = fill.run_verb(args, store=InMemoryFloorStateStore(), environ={})
    return code, "", taken


def test_load_writes_refusal_row_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, taken = _load(tmp_path, monkeypatch)
    captured = capsys.readouterr()
    assert "LEDGER-ROW-LOST" not in captured.err
    assert code == 65
    rows = taken.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert "lane=q-umb | state=queue-refused" in rows[0]


def test_load_answer_names_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _load(tmp_path, monkeypatch)
    answer = json.loads(capsys.readouterr().out)
    assert answer["stored_names"] == ["q-kid"]
    assert answer["refused_names"] == ["q-umb"]
    assert (answer["read"], answer["stored"]) == (1, 1)


def test_never_started_reason_carries_no_host() -> None:
    lab = _Lab()
    lab.launch(lab.plan("run-1", room=1), lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=901)
    lab.launch(lab.plan("run-2", room=1), lambda _line: (0, "PLACED"))
    lab.now = T0 + timedelta(seconds=1900)
    told: list[tuple[str, str, str]] = []
    verdict = "no host passed admission (capability:terraform)"
    plan = lane_queue.plan_tick(
        lab.queue,
        placer="run-3",
        room=0,
        claimed=set(),
        now=lab.now,
        bounds=BOUNDS,
        on_refused=lambda lane, ticket, reason: told.append((lane, ticket, reason)),
        no_host={"q-a": verdict},
    )
    assert plan.gave_up == ("q-a",)
    assert told == [("q-a", "OMN-1", f"never-started after 2 sends: {verdict}")]
    assert (lab.queue.row("q-a") or {})["reason"].endswith(verdict)
