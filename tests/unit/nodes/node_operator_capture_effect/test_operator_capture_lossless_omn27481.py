# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operator capture is lossless; captures.jsonl is a projection of ledger rows (OMN-27481, RC.3).

Every prompt gets a raw ledger row (``kind=raw``, numbered ``part=n/m`` rows over the row cap),
chat included; the reader verb joins the parts back verbatim; ``captures.jsonl`` is derived from
ledger rows alone; a prompt that cannot append goes to a dead letter after the configured tries.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.models.operator_capture import (
    ModelCaptureProcessRequest,
    ModelCapturesReadRequest,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_captures_read import (
    HandlerCapturesRead,
)
from omnimarket.nodes.node_operator_capture_effect.handlers import capture_store
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_process import (
    HandlerCaptureProcess,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 18, 0, 0, tzinfo=UTC)
RULE = (
    'From now on every lane writes its TERMINAL row | before it stops, "always" = yes.'
)
LONG = ("Context line about the lab and the plan. " * 220)[:8900] + "\n" + RULE
ROW_CAP = 2000


class FakeLedger:
    def __init__(self, fail: bool = False) -> None:
        self.rows: list[str] = []
        self.fail = fail

    def __call__(self, payload: str) -> tuple[bool, str]:
        lines = payload.splitlines()
        if self.fail and not any("| FRICTION |" in line for line in lines):
            return False, "ledger append exit 65: refused"
        self.rows.extend(lines)
        return True, "ok"


def _no_model(*_: object) -> object:
    from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
        DelegateAnswer,
    )

    return DelegateAnswer(None, None, "no model in this test")


def _ingest(root: Path, text: str, prompt_id: str, session: str = "s1") -> None:
    assert (
        capture_store.ingest(
            root,
            session_id=session,
            text=text,
            source="bus:claude",
            received_at=NOW,
            origin_event="content-captured",
            prompt_id=prompt_id,
        )
        is not None
    )


def _run(root: Path, ledger: FakeLedger, **extra: object) -> object:
    handler = HandlerCaptureProcess(delegate=_no_model, append=ledger, now=NOW)
    return handler.handle(
        ModelCaptureProcessRequest(store_dir=root, delegate=False, **extra)
    )


def _raw(ledger: FakeLedger) -> list[str]:
    return [r for r in ledger.rows if "| kind=raw |" in r]


def test_long_prompt_round_trips_verbatim(tmp_path: Path) -> None:
    root, ledger = tmp_path / "store", FakeLedger()
    _ingest(root, LONG, "11111111-1111-4111-8111-111111111111")
    _run(root, ledger)
    raw = _raw(ledger)
    assert len(raw) > 1
    assert all(len(r) <= ROW_CAP for r in raw)
    heads = [r for r in raw if re.search(r"\| part=1/\d+ \|", r)]
    assert len(heads) == 1
    assert all("\n" not in r for r in ledger.rows)
    read = HandlerCapturesRead().handle(
        ModelCapturesReadRequest(rows=tuple(ledger.rows), since=NOW.replace(hour=0))
    )
    (capture,) = read.captures
    assert capture.text == LONG
    assert capture.text.endswith(RULE)
    assert capture.complete is True


def test_a_missing_part_is_reported_never_hidden(tmp_path: Path) -> None:
    root, ledger = tmp_path / "store", FakeLedger()
    _ingest(root, LONG, "11111111-1111-4111-8111-111111111111")
    _run(root, ledger)
    kept = [r for r in ledger.rows if "part=2/" not in r]
    read = HandlerCapturesRead().handle(
        ModelCapturesReadRequest(rows=tuple(kept), since=NOW.replace(hour=0))
    )
    assert read.captures[0].complete is False


def test_chat_prompt_has_a_raw_row(tmp_path: Path) -> None:
    root, ledger = tmp_path / "store", FakeLedger()
    _ingest(root, "ok thanks, sounds good", "22222222-2222-4222-8222-222222222222")
    result = _run(root, ledger)
    assert result.pending == 0  # type: ignore[attr-defined]
    (row,) = _raw(ledger)
    assert "prompt_id=22222222-2222-4222-8222-222222222222" in row
    assert "part=1/1" in row


def test_captures_are_a_projection_of_ledger_rows(tmp_path: Path) -> None:
    root, ledger = tmp_path / "store", FakeLedger()
    _ingest(root, LONG, "11111111-1111-4111-8111-111111111111")
    _ingest(
        root,
        "Can you check the cloud floor?",
        "33333333-3333-4333-8333-333333333333",
        "s2",
    )
    _run(root, ledger)
    path = root / "captures.jsonl"
    before = path.read_text().splitlines()
    assert len(before) == 2
    for prompt_id in (
        "11111111-1111-4111-8111-111111111111",
        "33333333-3333-4333-8333-333333333333",
    ):
        assert (
            sum(
                1
                for r in ledger.rows
                if f"prompt_id={prompt_id}" in r and "| part=1/" in r
            )
            == 1
        )
    path.unlink()
    capture_store.rebuild_captures(root, tuple(ledger.rows))
    assert path.read_text().splitlines() == before
    assert json.loads(before[0])["text"] in (LONG, "Can you check the cloud floor?")


@pytest.mark.parametrize("limit", [3, 1])
def test_dead_letter_after_configured_attempts(tmp_path: Path, limit: int) -> None:
    root, ledger = tmp_path / "store", FakeLedger(fail=True)
    _ingest(root, "Always run the tests first.", "44444444-4444-4444-8444-444444444444")
    for attempt in range(1, limit + 1):
        _run(root, ledger, dead_letter_after_attempts=limit)
        expected_pending = 0 if attempt == limit else 1
        assert len(capture_store.pending(root)) == expected_pending
    dead = list((root / "dead-letter").glob("*.json"))
    assert len(dead) == 1
    assert json.loads(dead[0].read_text())["attempts"] == limit
    assert any("| FRICTION |" in r for r in ledger.rows)


def test_contract_declares_the_projection_the_cap_and_the_dead_letter_default() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).parents[4]
            / "src/omnimarket/nodes/node_operator_capture_effect/contract.yaml"
        ).read_text()
    )
    assert contract["captures_projection"] == {
        "mode": "derived",
        "source": "ledger_rows",
    }
    assert contract["quote_cap"] == "row_limit"
    assert contract["dead_letter_after_attempts"] == 3
