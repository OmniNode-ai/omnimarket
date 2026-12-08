"""OMN-25856: AC5 is carried by one pin item that claims no delivery.

This change delivers the local Done gate phase trace (AC4). AC5 (review of
omnimarket 6335 and the h053 alarm check running from merged code) is read in
that other change and on a lab host, so the contract carries it as not
delivered by this change, naming the follow-up.

The pin is a hosted check, so it must also fail where the phase trace does not
exist yet: the repo-evidence control runs every bound test at the merge base and
refuses one that passes there. The pin therefore reads the phase-trace module
the later AC5 proof is read through, which the merge base lacks. A separate
local Done gate item, bound to no criterion, stays failing until the AC5 review
reading is committed, so the ticket cannot close on this pin alone.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25856.yaml"
PIN_ID = "dod-omn25856-ac5-not-delivered"
READING_ID = "dod-omn25856-ac5-review-reading"
TRACE_MODULE = "omnimarket.nodes.node_dod_verify.services.gate_phase_trace"


def _items() -> list[dict[str, object]]:
    data = yaml.safe_load(CONTRACT.read_text())
    return list(data["dod_evidence"])


def _item(item_id: str) -> dict[str, object]:
    return next(i for i in _items() if i["id"] == item_id)


def test_the_pin_binds_ac5_and_says_it_delivers_nothing() -> None:
    item = _item(PIN_ID)
    assert item["binds_ac"] == ["AC5"]
    assert "not delivered by this change" in str(item["description"])
    assert "omnimarket#6335" in str(item["description"])


def test_the_pin_reads_the_phase_trace_the_later_proof_runs_through() -> None:
    # Absent at the merge base, so the control sees this pin fail there.
    module = importlib.import_module(TRACE_MODULE)
    assert module.PHASE_BOUND_MARKER


def test_the_phase_trace_item_does_not_bind_ac5() -> None:
    trace = _item("dod-omn25856-gate-phase-trace")
    assert "AC5" not in trace["binds_ac"]


def test_a_local_done_gate_item_keeps_ac5_open_until_the_review_is_read() -> None:
    reading = _item(READING_ID)
    assert reading["execution_scope"] == "local_done_gate"
    assert not reading.get("binds_ac")
