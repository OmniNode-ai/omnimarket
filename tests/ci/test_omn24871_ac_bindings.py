"""The contract of OMN-24871 pins the live criterion AC1, which the install delivers."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24871.yaml"
# The live criterion of the ticket, by the change-control hash of its text.
LIVE = {
    "AC1": "91be408e7ebe297add4a8e028a3c603c735b21f574002ae56a7527a0bca996c0",
}


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def test_the_added_criterion_is_pinned_at_its_live_hash() -> None:
    provenance = _contract()["context"]["ac_binding_provenance"]
    pins = {
        (rec["label"], rec["criterion_hash"])
        for records in provenance.values()
        for rec in records
    }
    for label, digest in LIVE.items():
        assert (label, digest) in pins


def test_the_pin_item_binds_the_criterion_it_pins() -> None:
    item = next(
        i for i in _contract()["dod_evidence"] if i["id"].endswith("ac1-pinned")
    )
    assert item["binds_ac"] == ["AC1"]
    assert item["checks"]


def test_a_stale_hash_is_found() -> None:
    provenance = {"x": [{"label": "AC1", "criterion_hash": "0" * 64}]}
    pins = {
        (rec["label"], rec["criterion_hash"])
        for records in provenance.values()
        for rec in records
    }
    assert ("AC1", LIVE["AC1"]) not in pins


def test_the_runner_group_result_names_the_flag_github_returns() -> None:
    """The pinned criterion rides on this change: the model must carry the renamed flag."""
    from omnimarket.models.model_repo_write_io import ModelRepoWriteRunnerGroup

    fields = ModelRepoWriteRunnerGroup.model_fields
    assert "restricted_to_workflows" in fields
    assert "restricted_to_selected_workflows" not in fields
