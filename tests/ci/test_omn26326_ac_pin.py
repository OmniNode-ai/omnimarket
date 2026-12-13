"""The contract of the job-log filler change pins the ticket criteria it does not deliver."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26326.yaml"
# The live criteria of OMN-26326: the scm write consumer and job-log read runtime.
LIVE = {"AC1", "AC2", "AC3", "AC4", "AC5"}


def _items() -> list[dict]:
    return yaml.safe_load(CONTRACT.read_text())["dod_evidence"]


def _pin_item() -> dict:
    return next(i for i in _items() if i["id"] == "dod-omn26326-ac-pin")


def test_pin_item_binds_every_live_criterion() -> None:
    assert set(_pin_item()["binds_ac"]) == LIVE


def test_pin_item_says_this_change_delivers_none_of_them() -> None:
    description = _pin_item()["description"]
    assert "delivers none" in description
    assert "scm write consumer" in description


def test_pin_item_runs_this_test_file() -> None:
    checks = _pin_item()["checks"]
    assert any("test_omn26326_ac_pin.py" in c["check_value"] for c in checks)


def test_the_coverage_item_is_kept_unbound() -> None:
    """The filler coverage proof delivers no criterion, so it claims none."""
    coverage = next(
        i for i in _items() if i["id"] == "dod-omn26326-joblog-fill-coverage"
    )
    assert not coverage.get("binds_ac")


def test_the_filler_coverage_tests_ship_with_the_pin() -> None:
    """Fails at the merge base, where the coverage tests do not exist yet."""
    root = CONTRACT.parents[1]
    assert (
        root / "tests/nodes/node_job_log_filler_effect/test_job_log_filler_coverage.py"
    ).is_file()


def test_the_filler_ships_the_batch_probe_surface() -> None:
    """The pin binds product behaviour of this change, so it fails at the merge base.

    ``ProtocolBatchProbe`` and the overlay ``coverage_floor`` field are what the filler
    change adds; the merge base has neither, so the bound check cannot always pass.
    """
    from omnimarket.nodes.node_job_log_filler_effect.models.model_job_log_filler import (
        ModelJobLogFillerOverlay,
    )
    from omnimarket.nodes.node_job_log_filler_effect.protocols.protocol_job_log_reader import (
        ProtocolBatchProbe,
    )

    assert hasattr(ProtocolBatchProbe, "probe_many")
    assert "coverage_floor" in ModelJobLogFillerOverlay.model_fields
