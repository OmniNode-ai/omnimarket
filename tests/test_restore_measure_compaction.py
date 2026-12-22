# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Quote recall of one compaction's restored context (OMN-27492)."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
NODE = ROOT / "src/omnimarket/nodes/node_compaction_loss_compute"
COMMAND_TOPIC = "onex.cmd.omnimarket.compaction-restore-requested.v1"
EVENT_TOPIC = "onex.evt.omnimarket.compaction-restore-measured.v1"
T = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

KEPT_BY_SUMMARY = "never restart the stability lane by hand"
KEPT_BY_RESTORE = "the goal is a prioritized list by wave"
LOST_ONE = "do not add a new state file anywhere"
LOST_TWO = "ship the measurement beside the baseline number"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _row(quote: str, days: float = 1, row_type: str = "RULING") -> dict[str, Any]:
    stamped = T - timedelta(days=days)
    return {
        "row_type": row_type,
        "stamped_at": stamped,
        "text": f'{stamped.isoformat()} | {row_type} | "{quote}" | kind=decision',
    }


def _record(text: str) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}}


def _payload(**overrides: Any) -> dict[str, Any]:
    window = " ".join(
        f'"{q}"' for q in (KEPT_BY_SUMMARY, KEPT_BY_RESTORE, LOST_ONE, LOST_TWO)
    )
    payload: dict[str, Any] = {
        "session_id": "sess-1",
        "compaction_id": "c-1",
        "compacted_at": T,
        "overlay": _contract()["config"]["compaction_restore"],
        "ledger_read_through": T,
        "ledger_rows": [
            _row(KEPT_BY_SUMMARY),
            _row(KEPT_BY_RESTORE, row_type="CORRECTION"),
            _row(LOST_ONE, row_type="OPERATOR-CONSENT"),
            _row(LOST_TWO),
        ],
        "precompact_records": [_record(window)],
        "compact_records": [_record(f"Summary. {KEPT_BY_SUMMARY.upper()}.")],
        "restored": {
            "session_id": "sess-1",
            "restored_at": T + timedelta(seconds=5),
            "injected_text": f"Standing rules: {KEPT_BY_RESTORE}",
        },
    }
    payload.update(overrides)
    return payload


def _measure(**overrides: Any) -> Any:
    route = next(
        r
        for r in _contract()["handler_routing"]["handlers"]
        if r["operation"] == "measure_compaction_restore"
    )
    handler_module = importlib.import_module(route["handler"]["module"])
    module_name, _, model_name = route["input_model"].rpartition(".")
    model = getattr(importlib.import_module(module_name), model_name)
    handler = getattr(handler_module, route["handler"]["name"])()
    return handler.handle(model.model_validate(_payload(**overrides)))


def test_restore_measure_known_quote_set_scores_expected_share() -> None:
    result = _measure()
    assert result.status == "measured"
    assert (result.candidates_total, result.candidates_found) == (4, 2)
    assert result.share == pytest.approx(0.5)
    assert result.native_share == pytest.approx(0.25)
    assert result.baseline_share == pytest.approx(0.447)


def test_restore_measure_candidate_window_keeps_25_days_and_drops_31() -> None:
    inside = _measure(ledger_rows=[_row(LOST_ONE, days=25)])
    assert inside.candidates_total == 1
    outside = _measure(ledger_rows=[_row(LOST_ONE, days=31)])
    assert outside.candidates_total == 0
    assert outside.reading == "no candidates"


def test_restore_measure_only_ruled_rows_quoted_before_t_are_candidates() -> None:
    rows = [
        _row(LOST_ONE, row_type="STATUS"),
        _row(LOST_TWO, days=-1),
        _row("too short", days=1),
        _row("a quote that the window never held at all", days=1),
    ]
    assert _measure(ledger_rows=rows).candidates_total == 0


def test_restore_measure_previous_restore_text_is_part_of_the_window() -> None:
    result = _measure(
        precompact_records=[_record("nothing quoted here")],
        previous_restore_injected_text=f"restored: {LOST_ONE}",
    )
    assert result.candidates_total == 1
    assert result.share == 0.0


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"restored": None}, "restore event missing"),
        ({"precompact_records": None}, "precompact item missing"),
        ({"compact_records": None}, "compact item missing"),
        ({"ledger_read_through": T - timedelta(seconds=1)}, "ledger projection"),
        ({"ledger_read_through": None}, "ledger projection"),
    ],
)
def test_restore_measure_missing_input_reads_incomplete(
    override: dict[str, Any], reason: str
) -> None:
    result = _measure(**override)
    assert result.status == "incomplete"
    assert result.reading.startswith("INCOMPLETE: ")
    assert reason in result.reading
    assert result.share is None
    assert result.native_share is None


def test_restore_measure_empty_window_reads_no_candidates() -> None:
    result = _measure(precompact_records=[])
    assert result.status == "no_candidates"
    assert result.reading == "no candidates"
    assert result.share is None


def test_restore_measure_event_is_published_on_its_own_topic() -> None:
    contract = _contract()
    assert COMMAND_TOPIC in contract["event_bus"]["subscribe_topics"]
    assert EVENT_TOPIC in contract["event_bus"]["publish_topics"]
    mapped = {e["event_type"]: e["topic"] for e in contract["published_events"]}
    result_name = type(_measure()).__name__.removeprefix("Model")
    assert mapped[result_name] == EVENT_TOPIC
