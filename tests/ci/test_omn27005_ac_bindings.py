"""The contract of OMN-27005 pins each live criterion AC1 to AC3 at its hash.

The pinned omnibase_core ModelTicketContract forbids unknown top-level keys, so
the contract does not carry a ``delivers`` list; it binds every live criterion.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract

from omnimarket.occ_contract_pin import criterion_hash

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-27005.yaml"
LIVE = {
    "AC1": "AC1: hook capture events carry the full prompt and tool payload unmodified, so a planted test string in a prompt and in a tool payload arrives byte for byte in the content.captured record -- falsifier: uv run pytest tests/unit/nodes/node_event_emit_effect/test_content_redact_before_emit_omn24062.py -q --no-cov -k full_payload fails at the merge base of omnimarket#7454 and passes at its head",
    "AC2": "AC2: no redaction step and no redaction_state field exists in the capture path, so the emit registry declares no redact_capture transform for content.captured -- falsifier: uv run pytest tests/unit/nodes/node_event_emit_effect/test_content_redact_before_emit_omn24062.py -q --no-cov -k passthrough fails at the merge base of omnimarket#7454 and passes at its head",
    "AC3": "AC3: integrated: a planted test string sent through a hook on a lab host is read back byte for byte from the cloud ingest record, with no redaction_state present -- falsifier: the record read from the cloud ingest after the install differs from the planted string or carries redaction_state",
}


def _pins(contract: dict) -> dict[str, dict]:
    return {
        b["label"]: b
        for records in contract["context"]["ac_binding_provenance"].values()
        for b in records
    }


def test_the_contract_parses_under_the_pinned_core_model() -> None:
    ModelTicketContract.model_validate(yaml.safe_load(CONTRACT.read_text()))


def test_each_live_criterion_has_an_accepted_pin_at_its_hash() -> None:
    pins = _pins(yaml.safe_load(CONTRACT.read_text()))
    assert set(pins) == set(LIVE)
    for label, text in LIVE.items():
        assert pins[label]["criterion_hash"] == criterion_hash(text), label
        assert pins[label]["accepted_by"], label
        assert pins[label]["accepted_at"], label


def test_each_pin_sits_on_an_item_that_binds_its_label() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    items = {item["id"]: item for item in contract["dod_evidence"]}
    for item_id, records in contract["context"]["ac_binding_provenance"].items():
        for b in records:
            assert b["label"] in items[item_id]["binds_ac"], (item_id, b["label"])


def test_a_stale_hash_is_found() -> None:
    assert criterion_hash(LIVE["AC3"] + " edited") != criterion_hash(LIVE["AC3"])


def test_no_pin_is_accepted_by_the_lane_that_proposed_it() -> None:
    pins = _pins(yaml.safe_load(CONTRACT.read_text()))
    for label, pin in pins.items():
        assert pin["accepted_by"] != pin["proposed_by"], label


def test_every_pin_sits_on_the_item_that_runs_this_file() -> None:
    """The route tests pass at the merge base (the passthrough route merged
    earlier), so an item bound to them is refused by the must-fail control at the
    merge base. The criteria are bound to the item whose test fails there: this
    file, which needs the contract this change adds."""
    contract = yaml.safe_load(CONTRACT.read_text())
    items = {item["id"]: item for item in contract["dod_evidence"]}
    for item_id in contract["context"]["ac_binding_provenance"]:
        assert any(
            "tests/ci/test_omn27005_ac_bindings.py" in c["check_value"]
            for c in items[item_id]["checks"]
        ), item_id
    for item in contract["dod_evidence"]:
        if item["id"] not in contract["context"]["ac_binding_provenance"]:
            assert not item.get("binds_ac"), item["id"]


def test_the_registry_attributes_the_content_captured_route_to_this_ticket() -> None:
    """The emit registry's content.captured entry is passthrough and names the
    ticket that owns the ruling. At the merge base the entry still names the
    superseded ticket, so this fails there and passes at the head: the bound item
    has a product difference to control (RULING 2026-12-06T22:19:23Z)."""
    registry = (
        Path(__file__).resolve().parents[2]
        / "src/omnimarket/nodes/node_emit_daemon/registries/topics.yaml"
    )
    entry = yaml.safe_load(registry.read_text(encoding="utf-8"))["events"][
        "content.captured"
    ]
    [route] = entry["fan_out"]
    assert route["transform"] == "passthrough"
    assert "OMN-27005" in route["description"]
    assert "OMN-24302" not in route["description"]
