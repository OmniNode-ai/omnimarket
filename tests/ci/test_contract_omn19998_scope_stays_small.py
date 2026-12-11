"""The alarm digest change keeps its evidence in its own contract and pins both live criteria."""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
OWN = CONTRACTS / "OMN-26973.yaml"
UMBRELLA = CONTRACTS / "OMN-19998.yaml"
LIVE = {"AC1", "AC2"}


def _items() -> list[dict]:
    return yaml.safe_load(OWN.read_text())["dod_evidence"]


def test_the_contract_carries_both_live_criteria() -> None:
    labels = {
        ac["id"]
        for req in yaml.safe_load(OWN.read_text())["requirements"]
        for ac in req["acceptance"]
    }
    assert labels == LIVE


def test_every_live_criterion_is_bound_by_a_hosted_item() -> None:
    bound = {
        ac
        for item in _items()
        if item.get("execution_scope") != "local_done_gate"
        for ac in item.get("binds_ac", [])
    }
    assert bound == LIVE


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    assert [
        i["id"]
        for i in _items()
        if i.get("execution_scope") == "local_done_gate" and i.get("binds_ac")
    ] == []


def test_the_umbrella_contract_carries_no_alarm_digest_item() -> None:
    text = UMBRELLA.read_text()
    assert "omn26973" not in text
    assert "dod-omn19998-alarm-channel-slack-timestamp" not in text
