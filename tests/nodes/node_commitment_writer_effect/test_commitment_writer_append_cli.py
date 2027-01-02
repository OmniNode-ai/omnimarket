# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The writer command appends its row through the append handler, once per request id (OMN-28857)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_commitment_writer_effect import runtime_commitment_writer
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
EXAMPLE = NODES / "node_commitment_ledger_compute/overlay.example.yaml"
ROUTES = NODES / "node_commitment_writer_effect/overlay.example.yaml"
REQUEST_ID = "11111111-1111-4111-8111-111111111111"


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    ask_file = tmp_path / "ask.txt"
    ask_file.write_text("Draft by half past four", encoding="utf-8")
    return [
        "--lane",
        "planner-1",
        "--owner",
        "builder-1",
        "--check",
        "test -f done",
        "--ask-file",
        str(ask_file),
        *extra,
    ]


def _overlays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_COMMITMENT_OVERLAY", str(EXAMPLE))
    monkeypatch.setenv("ONEX_COMMITMENT_WRITER_OVERLAY", str(ROUTES))


def test_append_puts_the_due_row_on_the_ledger_once_per_request_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(monkeypatch)
    ledger = InMemoryLedger()
    monkeypatch.setattr(runtime_commitment_writer, "build_appender", lambda *_: ledger)
    argv = _argv(
        tmp_path,
        "--append",
        "--due",
        "2027-01-02T04:30:00Z",
        "--request-id",
        REQUEST_ID,
    )
    assert runtime_commitment_writer.main(argv) == 0
    (line,) = ledger.lines
    assert capsys.readouterr().out == line + "\n"
    assert " | due=2027-01-02T04:30:00Z | " in line
    assert line.endswith(f" | req={REQUEST_ID}")
    assert runtime_commitment_writer.main(argv) == 0
    again = capsys.readouterr()
    assert again.out == ""
    assert "already appended" in again.err
    assert len(ledger.lines) == 1


def test_a_row_the_ledger_did_not_take_exits_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(monkeypatch)
    ledger = InMemoryLedger()
    ledger.append_status = "refused"
    monkeypatch.setattr(runtime_commitment_writer, "build_appender", lambda *_: ledger)
    assert runtime_commitment_writer.main(_argv(tmp_path, "--append")) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not appended" in captured.err


def test_append_with_an_unset_route_names_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlays(monkeypatch)
    monkeypatch.delenv("ONEX_LEDGER_APPEND_COMMAND", raising=False)
    assert runtime_commitment_writer.main(_argv(tmp_path, "--append")) == 3
    assert "ONEX_LEDGER_APPEND_COMMAND" in capsys.readouterr().err


def test_without_append_the_row_is_printed_and_no_route_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_COMMITMENT_OVERLAY", str(EXAMPLE))
    monkeypatch.delenv("ONEX_COMMITMENT_WRITER_OVERLAY", raising=False)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    assert runtime_commitment_writer.main(_argv(tmp_path)) == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert "| kind=commitment |" in line
    assert " | req=" not in line
