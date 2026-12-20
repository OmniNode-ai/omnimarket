# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20521: the bundle command records the refusals a run reached, so the next run holds them.

The handler already held a ticket whose recorded refusal reads unchanged, but the command the
workflow runs had no way to hand it the refusals, so no run ever recorded one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.runtime_dod_closeout_sweep import (
    main as runtime_main,
)

pytestmark = pytest.mark.unit

SHA = "0123456789abcdef"
REFUSAL = "AC1:binding refused (no-repo)"


def _write(path: Path, rows: list[Any]) -> Path:
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _command(tmp_path: Path) -> list[str]:
    ids = ["OMN-01", "OMN-02", "OMN-03"]
    candidates = [{"id": i, "state": "In Review", "sources": ["started"]} for i in ids]
    prs = [{"id": i, "merged": ["omnimarket#1"], "open": [], "error": ""} for i in ids]
    text = [
        {
            "id": i,
            "text_sha": SHA,
            "last_closeout_comment_at": "",
            "held_text_sha": "",
            "waiting_on": [],
        }
        for i in ids
    ]
    contracts = [{"id": i, "has_contract": True} for i in ids]
    return [
        "bundle",
        "--candidates", str(_write(tmp_path / "c.json", candidates)),
        "--pr-state", str(_write(tmp_path / "p.json", prs)),
        "--text-state", str(_write(tmp_path / "t.json", text)),
        "--contract-state", str(_write(tmp_path / "k.json", contracts)),
        "--max", "2",
        "--examined-memory", str(tmp_path / "memory.json"),
    ]  # fmt: skip


def test_refusals_given_to_the_bundle_command_hold_the_ticket_on_the_next_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = _command(tmp_path)
    refusals = _write(
        tmp_path / "r.json",
        [
            {"id": "OMN-01", "signature": REFUSAL},
            {"id": "OMN-02", "signature": REFUSAL},
        ],
    )
    assert runtime_main([*args, "--now", "2026-12-15T04:00:00.000Z"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert [c["id"] for c in first["candidates"]] == ["OMN-01", "OMN-02"]
    assert (
        runtime_main(
            [*args, "--refusals", str(refusals), "--now", "2026-12-15T04:01:00.000Z"]
        )
        == 0
    )
    capsys.readouterr()
    assert runtime_main([*args, "--now", "2026-12-15T05:00:00.000Z"]) == 0
    third = json.loads(capsys.readouterr().out)
    assert [c["id"] for c in third["candidates"]] == ["OMN-03"]
    assert {"OMN-01", "OMN-02"} <= set(third["held"])


def test_without_refusals_the_bundle_command_holds_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # CONTROL: the same two runs with no --refusals select the examined tickets again.
    args = _command(tmp_path)
    assert runtime_main([*args, "--now", "2026-12-15T04:00:00.000Z"]) == 0
    capsys.readouterr()
    assert runtime_main([*args, "--now", "2026-12-15T05:00:00.000Z"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["held"] == []
