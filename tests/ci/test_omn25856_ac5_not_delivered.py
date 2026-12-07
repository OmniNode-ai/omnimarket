"""OMN-25856: AC5 is carried by one pin item that claims no delivery.

This change delivers the local Done gate phase trace (AC4). AC5 (review of
omnimarket 6335 and the h053 alarm check running from merged code) is read in
that other change and on a lab host, so the contract carries it as not
delivered by this change, naming the follow-up, and binds no test of this
change as its proof.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25856.yaml"
PIN_ID = "dod-omn25856-ac5-not-delivered"


def _pin() -> dict[str, object]:
    data = yaml.safe_load(CONTRACT.read_text())
    return next(i for i in data["dod_evidence"] if i["id"] == PIN_ID)


def test_the_pin_binds_ac5_and_says_it_delivers_nothing() -> None:
    item = _pin()
    assert item["binds_ac"] == ["AC5"]
    assert "not delivered by this change" in str(item["description"])
    assert "omnimarket#6335" in str(item["description"])


def test_the_phase_trace_item_does_not_bind_ac5() -> None:
    data = yaml.safe_load(CONTRACT.read_text())
    trace = next(
        i for i in data["dod_evidence"] if i["id"] == "dod-omn25856-gate-phase-trace"
    )
    assert "AC5" not in trace["binds_ac"]
