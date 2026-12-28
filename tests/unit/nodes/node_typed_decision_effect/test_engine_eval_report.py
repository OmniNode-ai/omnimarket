# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed two-engine eval report carries all three measures for each engine.

The figures are recomputed from the committed per-item results and frozen set, so
a report that drifts from its rows, or drops a measure for either engine, fails.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from pathlib import Path

import pytest

from omnimarket.handlers.stats_wilson import wilson_interval

_EVAL = Path(__file__).resolve().parents[4] / "docs/evals/typed-decision-engines"


@pytest.mark.unit
@pytest.mark.parametrize("engine", ["jev", "local"])
def test_report_carries_accuracy_calibration_and_latency(engine: str) -> None:
    report = json.loads((_EVAL / "report.json").read_text(encoding="utf-8"))
    frozen = (_EVAL / "frozen_set.json").read_bytes()
    truth = {item["id"]: item["label"] for item in json.loads(frozen)}
    rows = [
        row
        for line in (_EVAL / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["engine"] == engine
    ]
    assert report["frozen_set_sha256"] == hashlib.sha256(frozen).hexdigest()
    assert sorted(row["id"] for row in rows) == sorted(truth)

    measured = report["engines"][engine]
    correct = sum(row["answer"] == truth[row["id"]] for row in rows)
    assert measured["accuracy"]["correct"] == correct
    assert measured["accuracy"]["wilson95"] == pytest.approx(
        wilson_interval(correct, len(rows)), abs=1e-4
    )

    bins = measured["calibration"]["bins"]
    assert sum(b["n"] for b in bins) == measured["calibration"]["n"]
    for b in bins:
        assert b["wilson95"] == pytest.approx(
            wilson_interval(b["correct"], b["n"]), abs=1e-4
        )
    gap = sum(b["n"] * abs(b["accuracy"] - b["mean_probability"]) for b in bins)
    assert measured["calibration"]["ece"] == pytest.approx(
        gap / measured["calibration"]["n"], abs=1e-3
    )

    latencies = [row["latency_ms"] for row in rows]
    within = sum(value <= 1000 for value in latencies)
    assert measured["latency_ms"]["median"] == statistics.median(latencies)
    assert measured["latency_ms"]["within_1s"]["wilson95"] == pytest.approx(
        wilson_interval(within, len(rows)), abs=1e-4
    )
