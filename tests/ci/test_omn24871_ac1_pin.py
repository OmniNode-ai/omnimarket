"""The contract of OMN-24871 pins AC1 and names the change that delivers it."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24871.yaml"
DELIVERING_CHANGE = "post-merge install lane of omnimarket#6332"


def test_ac1_is_pinned_and_its_delivering_change_is_named() -> None:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    item = next(i for i in loaded["dod_evidence"] if i["id"].endswith("ac1-pinned"))
    assert item["binds_ac"] == ["AC1"]
    assert DELIVERING_CHANGE in item["description"]
    labels = {a["id"] for r in loaded["requirements"] for a in r["acceptance"]}
    assert "AC1" in labels


def test_the_pin_rides_with_the_flag_fix() -> None:
    """At the merge base the result model still carries the old field name."""
    from omnimarket.models.model_repo_write_io import ModelRepoWriteRunnerGroup

    fields = ModelRepoWriteRunnerGroup.model_fields
    assert "restricted_to_workflows" in fields
    assert "restricted_to_selected_workflows" not in fields
